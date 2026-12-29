"""How long a reader waits for an article nobody hands out, and what may never be lost to that limit."""

from __future__ import annotations

import asyncio
import json
import selectors
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, TypeVar
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from pubmed_search.application.fulltext import FulltextRequest, FulltextService
from pubmed_search.application.fulltext.coverage import PDF_READER_MISSING
from pubmed_search.application.fulltext.explain import why_no_text
from pubmed_search.application.fulltext.racing import FulltextDeadline, HedgedAttempt, run_hedged
from pubmed_search.infrastructure.sources import fulltext_download
from pubmed_search.infrastructure.sources.base_client import APIRequestError
from pubmed_search.infrastructure.sources.fulltext_download import FulltextDownloader
from pubmed_search.infrastructure.sources.fulltext_fetch import FulltextFetchPhase
from pubmed_search.infrastructure.sources.fulltext_models import (
    DownloadResult,
    FulltextResult,
    PDFLink,
    PDFLinkDiscoveryResult,
    PDFSource,
    Transfer,
)
from pubmed_search.infrastructure.sources.institutional_fulltext import InstitutionalFulltextResult
from pubmed_search.presentation.mcp_server.tools import europe_pmc
from pubmed_search.presentation.mcp_server.tools.article_source import DOISource
from pubmed_search.shared.source_contracts import SourceAdapterCall, SourceAdapterResult

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Coroutine, Iterator

T = TypeVar("T")
NEVER = 10_000.0
BODY = {"title": "A trial", "sections": [{"title": "Results", "content": "Delirium fell."}]}
RESTRICTED = {"title": "A trial", "sections": [], "access_restricted": True}


class VirtualClockLoop(asyncio.SelectorEventLoop):
    """Runs timers in order without sleeping; only for code that waits on nothing outside the loop."""

    def __init__(self) -> None:
        self.now = 1000.0
        loop = self

        class Selector(selectors.DefaultSelector):  # type: ignore[misc, valid-type]
            def select(self, timeout: float | None = None) -> list[Any]:
                if timeout is None:
                    raise AssertionError("The test waits for something that never happens")
                loop.now += timeout
                return super().select(0)

        super().__init__(Selector())

    def time(self) -> float:
        return self.now


def run_virtual(main: Coroutine[Any, Any, T], loop: VirtualClockLoop) -> tuple[T, float]:
    """The result of *main* and the seconds it would have taken."""
    started = loop.now
    try:
        result = loop.run_until_complete(main)
        return result, loop.now - started
    finally:
        loop.close()


@pytest.fixture
def loop() -> Iterator[VirtualClockLoop]:
    virtual = VirtualClockLoop()
    yield virtual
    virtual.close()


async def _after(seconds: float, answer: Any) -> Any:
    await asyncio.sleep(seconds)
    if isinstance(answer, Exception):
        raise answer
    return answer


class _World:
    """Sources that answer after a given time; every request is noted with its start."""

    def __init__(self, loop: VirtualClockLoop, **sources: tuple[float, Any]) -> None:
        self.loop = loop
        self.sources = sources
        self.asked: list[str] = []

    async def ask(self, name: str, *_: Any, **__: Any) -> Any:
        self.asked.append(name)
        return await _after(*self.sources.get(name, (NEVER, None)))

    def bind(self, name: str) -> Callable[..., Awaitable[Any]]:
        async def call(*_: Any, **__: Any) -> Any:
            return await self.ask(name)

        return call

    def service(self) -> FulltextService:
        europe_pmc = SimpleNamespace(
            get_fulltext_xml=self.bind("europe_pmc"),
            parse_fulltext_xml=lambda parsed: parsed,
            search=self.bind("record"),
            get_article=self.bind("metadata"),
        )
        ncbi = SimpleNamespace(
            get_article_xml=self.bind("ncbi_pmc"),
            parse_article_xml=lambda parsed: parsed,
            resolve_article_ids=self.bind("ncbi_metadata"),
            find_article_ids=self.bind("ncbi_metadata"),
        )
        downloader = MagicMock(close=AsyncMock(), get_fulltext=self.download)
        return FulltextService(
            europe_pmc_client_factory=lambda: europe_pmc,
            ncbi_pmc_client_factory=lambda: ncbi,
            unpaywall_client_factory=lambda: SimpleNamespace(get_oa_status=self.bind("unpaywall")),
            core_client_factory=lambda: SimpleNamespace(search=self.bind("core")),
            institutional_client_factory=lambda: SimpleNamespace(get_fulltext_by_doi=self.bind("institutional")),
            article_page_fetcher=self.bind("page"),
            downloader_factory=lambda: downloader,
            figure_client_factory=lambda: SimpleNamespace(get_article_figures=self.bind("figures")),
            clock=self.loop.time,
        )

    async def download(self, *, total_timeout: float, **_: Any) -> FulltextResult:
        """Like the real downloader: ends on its own when its time is up."""
        self.asked.append("download")
        seconds, answer = self.sources.get("download", (NEVER, None))
        await asyncio.sleep(min(seconds, total_timeout))
        return answer or FulltextResult(link_discovery=PDFLinkDiscoveryResult(), error="No PDF links found")

    def read(self, **identifier: Any) -> tuple[Any, float]:
        request = FulltextRequest(**identifier, explicit_article_read=True)
        return run_virtual(self.service().retrieve(request), self.loop)


def _record(open_access: bool) -> dict[str, Any]:
    return {"pmc_id": "PMC1", "pmid": "1", "doi": "10.1234/x", "is_open_access": open_access}


#: Europe PMC's record of PMID 43194910 on 25 December 2026, which PubMed then listed with PMC13869613.
WITHOUT_PMCID = {"pmc_id": "", "pmid": "43194910", "doi": "10.1002/x", "is_open_access": False, "in_pmc": False}


@pytest.mark.parametrize("identifier", [{"pmid": "43194910"}, {"doi": "10.1002/x"}])
def test_a_record_without_a_pmcid_does_not_settle_that_pmc_has_no_copy(
    loop: VirtualClockLoop, identifier: dict[str, str]
) -> None:
    world = _World(
        loop,
        metadata=(0.3, WITHOUT_PMCID),
        record=(0.3, {"results": [WITHOUT_PMCID]}),
        ncbi_metadata=(0.4, {"pmc_id": "PMC13869613", "doi": "10.1002/x", "pmid": "43194910"}),
        europe_pmc=(20.0, APIRequestError("HTTP 500")),
        ncbi_pmc=(0.5, BODY),
        unpaywall=(0.1, None),
    )
    result, seconds = world.read(**identifier)

    assert result.has_retrieved_text and result.fulltext_source_name == "NCBI PMC (E-utilities)"
    assert (result.pmcid, result.pmid, result.doi) == ("PMC13869613", "43194910", "10.1002/x")
    assert seconds < 3


def test_a_record_with_a_pmcid_costs_no_question_to_ncbi(loop: VirtualClockLoop) -> None:
    world = _World(loop, metadata=(0.3, _record(open_access=True)), europe_pmc=(0.5, BODY), unpaywall=(0.1, None))
    result, _ = world.read(pmid="1")
    assert result.has_retrieved_text
    assert "ncbi_metadata" not in world.asked


def test_pmc_has_no_copy_only_when_pubmed_names_none(loop: VirtualClockLoop) -> None:
    empty = dict.fromkeys(("unpaywall", "institutional", "core"), (0.1, None))
    world = _World(
        loop, metadata=(0.3, WITHOUT_PMCID), ncbi_metadata=(0.4, {"doi": "10.1002/x"}), download=(0.5, None), **empty
    )
    result, _ = world.read(pmid="43194910")
    assert any(reason.startswith("no copy at") and "pmc" in reason for reason in why_no_text(result))


def test_an_embargo_is_named_and_pmc_is_not_offered(loop: VirtualClockLoop) -> None:
    empty = dict.fromkeys(("unpaywall", "institutional", "core"), (0.1, None))
    held = {"pmc_id": "PMC13882910", "doi": "10.1002/x", "embargo_until": "2027-09-30"}
    world = _World(loop, metadata=(0.3, WITHOUT_PMCID), ncbi_metadata=(0.4, held), download=(0.5, None), **empty)
    result, _ = world.read(pmid="43194910")

    assert "in PMC from 2027-09-30 (embargo)" in why_no_text(result)
    assert not any(reason.startswith("no copy at") and "pmc" in reason for reason in why_no_text(result))
    assert not any("PMC13882910" in str(link["url"]) for link in result.pdf_links)


def test_a_licence_notice_is_no_text_and_leads_to_the_preprint_server(loop: VirtualClockLoop) -> None:
    empty = dict.fromkeys(("unpaywall", "institutional", "core"), (0.1, None))
    notice = {"sections": [], "abstract": "We found it.", "licence_notice": True}
    world = _World(
        loop,
        metadata=(0.3, _record(open_access=True)),
        europe_pmc=(0.5, notice),
        ncbi_pmc=(0.5, {"sections": [], "access_restricted": True}),
        page=(0.5, None),
        download=(0.5, None),
        **empty,
    )
    result, _ = world.read(pmid="1")

    assert not result.has_retrieved_text
    reasons = why_no_text(result)
    assert reasons[0].startswith("the licence of the preprint does not allow a copy in PMC")
    assert not any("publisher does not allow" in reason for reason in reasons)
    assert "https://doi.org/10.1234/x" in [link["url"] for link in result.pdf_links]


@pytest.mark.parametrize("ncbi", [(0.4, APIRequestError("HTTP 503")), (NEVER, None)])
def test_an_unanswered_question_for_the_pmcid_is_named_and_leaves_time_for_the_others(
    loop: VirtualClockLoop, ncbi: tuple[float, Any]
) -> None:
    empty = dict.fromkeys(("unpaywall", "institutional", "core"), (0.1, None))
    world = _World(loop, metadata=(0.3, WITHOUT_PMCID), ncbi_metadata=ncbi, download=(0.5, None), **empty)
    result, seconds = world.read(pmid="43194910")

    assert "download" in world.asked and seconds < 12
    reasons = why_no_text(result)
    assert reasons[0].startswith("not known whether PMC has it")
    assert not any("pmc" in reason for reason in reasons if reason.startswith("no copy at"))
    assert not any("ncbi_metadata" in reason for reason in reasons), "said once, in words"


def test_pubmed_s_answer_is_enough_when_europe_pmc_is_silent(loop: VirtualClockLoop) -> None:
    world = _World(loop, ncbi_metadata=(0.4, {"doi": "10.1002/x"}), core=(0.1, None), download=(0.5, None))
    world.sources |= {"unpaywall": (0.1, None), "institutional": (0.1, None)}
    result, seconds = world.read(pmid="43194910")
    assert result.doi == "10.1002/x" and seconds < 12


def test_when_nobody_answers_the_refusal_comes_after_fifteen_seconds(loop: VirtualClockLoop) -> None:
    world = _World(loop, metadata=(0.5, _record(open_access=False)))
    result, seconds = world.read(pmid="1")

    assert not result.has_retrieved_text
    assert seconds < 16
    assert {"unpaywall", "institutional", "core", "download"} <= set(world.asked), "one silent host held up the rest"
    late = next(reason for reason in why_no_text(result) if "not waited for" in reason)
    assert late.startswith("no answer within 15 s")
    assert "core" in late and "unpaywall" in late
    # What may be otherwise in a minute is said first, and only there.
    assert why_no_text(result)[0].startswith("temporary failure, ask again: ")
    assert "ncbi_pmc did not answer in time" in why_no_text(result)[0] and "ncbi_pmc" not in late
    assert result.coverage_status != "complete"


@pytest.mark.parametrize("open_access", [False, True])
def test_the_figures_of_an_article_without_text_get_no_time_of_their_own(
    loop: VirtualClockLoop, open_access: bool
) -> None:
    """They come from the sources that were just asked for the text; one such article held up a list for 47 s."""
    world = _World(
        loop,
        record=(0.4, {"results": [_record(open_access)]}),
        ncbi_pmc=(0.4, RESTRICTED),
        page=(0.4, APIRequestError("HTTP 403")),
        download=(1.0, None),
        **({"europe_pmc": (20.0, APIRequestError("HTTP 500"))} if open_access else {}),
    )
    result, seconds = world.read(pmcid="PMC1", include_figures=True)

    assert not result.has_retrieved_text
    assert seconds < (22 if open_access else 16)
    unfinished = [*result.sources_skipped, *result.source_errors]
    assert "pmc_figures" in {entry.source for entry in unfinished}, "an unfinished lookup is no zero"


def test_the_figures_of_a_text_that_was_read_are_waited_for(loop: VirtualClockLoop) -> None:
    found = SimpleNamespace(error=None, figures=[], total_figures=0, to_dict=dict)
    world = _World(loop, europe_pmc=(0.5, BODY), figures=(25.0, found))
    result, seconds = world.read(pmcid="PMC1", include_figures=True)
    assert result.has_retrieved_text and seconds > 25
    assert not any(issue.source == "pmc_figures" for issue in result.source_errors)


def test_the_record_of_europe_pmc_settles_what_its_full_text_service_takes_long_to_refuse(
    loop: VirtualClockLoop,
) -> None:
    world = _World(
        loop,
        europe_pmc=(23.0, APIRequestError("HTTP 500")),
        record=(0.4, {"results": [_record(open_access=False)]}),
        ncbi_pmc=(0.4, RESTRICTED),
        page=(0.4, APIRequestError("HTTP 403")),
        download=(1.0, None),
    )
    result, seconds = world.read(pmcid="PMC1")

    assert seconds < 5
    reasons = why_no_text(result)
    assert "the publisher does not allow text download from PMC" in reasons
    assert "not offered for download by europe_pmc" in reasons, "its website may show the article all the same"
    assert [notice.code for notice in result.source_notices if notice.source == "europe_pmc"] == ["not_open_access"]


def test_a_failed_or_unknown_record_is_never_taken_for_no_copy(loop: VirtualClockLoop) -> None:
    world = _World(
        loop,
        europe_pmc=(NEVER, None),
        record=(0.4, APIRequestError("HTTP 503")),
        ncbi_pmc=(0.4, RESTRICTED),
        page=(0.4, APIRequestError("HTTP 403")),
        download=(1.0, None),
    )
    result, seconds = world.read(pmcid="PMC1")

    assert seconds < 16
    reasons = why_no_text(result)
    assert not any(reason.startswith(("no copy at", "not offered")) and "europe_pmc" in reason for reason in reasons)
    assert any("not waited for" in reason and "europe_pmc" in reason for reason in reasons)


@pytest.mark.parametrize("identifier", [{"pmcid": "PMC1"}, {"pmid": "1"}])
def test_an_open_article_is_waited_for_beyond_the_limit(loop: VirtualClockLoop, identifier: dict[str, str]) -> None:
    """Europe PMC was seen to take 36 seconds for a text that it does have."""
    world = _World(
        loop,
        metadata=(0.5, _record(open_access=True)),
        europe_pmc=(36.0, BODY),
        record=(0.4, {"results": [_record(open_access=True)]}),
        ncbi_pmc=(0.4, RESTRICTED),
        page=(0.4, APIRequestError("HTTP 403")),
        download=(1.0, None),
    )
    result, _ = world.read(**identifier)
    assert result.has_retrieved_text
    assert result.fulltext_source_name == "Europe PMC"


def test_a_mirror_without_a_record_may_still_answer_within_the_limit(loop: VirtualClockLoop) -> None:
    world = _World(
        loop,
        europe_pmc=(11.0, BODY),
        record=(0.4, {"results": []}),
        ncbi_pmc=(0.4, RESTRICTED),
        page=(0.4, APIRequestError("HTTP 403")),
        download=(1.0, None),
    )
    result, seconds = world.read(pmcid="PMC1")
    assert result.has_retrieved_text and seconds < 13


def test_an_article_that_can_be_read_costs_no_further_requests(loop: VirtualClockLoop) -> None:
    world = _World(
        loop,
        europe_pmc=(0.5, None),
        ncbi_pmc=(0.4, RESTRICTED),
        page=(1.0, '{"title": "A trial", "sections": [{"title": "Results", "content": "Delirium fell."}]}'),
    )
    result, seconds = world.read(pmcid="PMC1")
    assert result.has_retrieved_text and seconds < 2.5
    assert world.asked == ["ncbi_pmc", "europe_pmc", "page"]


def test_the_first_text_ends_the_wait_for_slower_sources(loop: VirtualClockLoop) -> None:
    world = _World(
        loop,
        unpaywall=(0.2, None),
        institutional=(NEVER, None),
        core=(0.4, {"results": [{"title": "A trial", "full_text": "Repository text"}]}),
        record=(0.5, {"results": []}),
        ncbi_metadata=(0.5, None),
    )
    result, seconds = world.read(doi="10.1234/x")
    assert result.fulltext_content and "Repository text" in result.fulltext_content
    assert seconds < 4
    assert [notice.code for notice in result.source_notices if notice.source == "institutional"] == ["superseded"]


PAGE = '{"title": "A trial", "sections": [{"title": "Results", "content": "Delirium fell."}]}'
ABSTRACT_PAGE = SimpleNamespace(success=True, text="An abstract", title="A trial", source_used="direct", final_url=None)


@pytest.mark.parametrize(
    ("page", "source", "limit"),
    [
        ((4.0, PAGE), "PMC article page", 7),
        ((9.0, APIRequestError("HTTP 403")), "Publisher page", 12),
        ((NEVER, None), "Publisher page", 16.5),
    ],
)
def test_text_without_structure_never_replaces_a_copy_that_is_still_being_read(
    loop: VirtualClockLoop, page: tuple[float, Any], source: str, limit: float
) -> None:
    """The publisher's page arrived first, and its text has no sections."""
    world = _World(
        loop,
        metadata=(0.5, _record(open_access=False)),
        europe_pmc=(23.0, APIRequestError("HTTP 500")),
        ncbi_pmc=(0.4, RESTRICTED),
        unpaywall=(0.1, None),
        page=page,
        institutional=(0.3, ABSTRACT_PAGE),
    )
    result, seconds = world.read(pmid="1")
    assert source in result.fulltext_source_name
    assert ("Delirium fell." in result.fulltext_content) is ("PMC" in source)
    assert seconds < limit


@pytest.mark.parametrize("readable", [False, True])
def test_a_page_with_only_the_abstract_is_no_article_and_the_pdfs_are_still_tried(
    loop: VirtualClockLoop, readable: bool
) -> None:
    """The abstract page of the publisher was counted as read and searched for words of the article."""
    pdf = FulltextResult(link_discovery=PDFLinkDiscoveryResult())
    if readable:
        pdf.text_content = "The article. " * 100
    else:
        pdf.failed_links = [("https://a.example/a.pdf", PDF_READER_MISSING)]
    page = InstitutionalFulltextResult(success=False, error="direct:abstract_page", page_shows="abstract")
    empty = dict.fromkeys(("ncbi_metadata", "unpaywall", "core"), (0.1, None))
    world = _World(loop, record=(0.1, {"results": []}), institutional=(0.3, page), download=(2.0, pdf), **empty)
    result, _ = world.read(doi="10.1234/x")

    assert result.has_retrieved_text is readable
    assert "https://doi.org/10.1234/x" in [link["url"] for link in result.pdf_links]
    if readable:
        assert result.fulltext_provenance == "derived"
        return
    assert {notice.code for notice in result.source_notices} == {"abstract_page_only", "no_pdf_reader"}
    reasons = " | ".join(why_no_text(result))
    assert "only an abstract or a preview: https://doi.org/10.1234/x" in reasons
    assert "pypdfium2, which reads PDFs, is missing" in reasons


async def test_the_tool_names_the_links_it_did_not_wait_for(monkeypatch: pytest.MonkeyPatch) -> None:
    link = _link("silent.example")
    found = FulltextResult(
        link_discovery=PDFLinkDiscoveryResult(links=(link,), attempted_sources=("core",), completed_sources=("core",)),
        error="Fulltext retrieval exceeded total timeout",
        failed_links=[(link.url, "not reached in time"), ("https://no.example/a.pdf", "HTTP 403")],
    )
    downloader = MagicMock(close=AsyncMock(), get_fulltext=AsyncMock(return_value=found))
    service = FulltextService(
        europe_pmc_client_factory=lambda: SimpleNamespace(search=AsyncMock(return_value={"results": []})),
        unpaywall_client_factory=lambda: SimpleNamespace(get_oa_status=AsyncMock(return_value=None)),
        core_client_factory=lambda: SimpleNamespace(search=AsyncMock(return_value=None)),
        downloader_factory=lambda: downloader,
    )
    monkeypatch.setattr(europe_pmc, "build_fulltext_service", lambda *_, **__: service)
    monkeypatch.setattr(europe_pmc, "untrusted_proxy_in_use", lambda: False)
    tools: dict[str, Any] = {}
    mcp = MagicMock()
    mcp.tool.return_value = lambda tool: tools.setdefault(tool.__name__, tool)
    europe_pmc.register_europe_pmc_tools(mcp)
    source = DOISource(kind="doi", value="10.1234/x")

    reply = json.loads(await tools["get_fulltext"](source=source, output_format="json"))
    assert reply["unanswered_hosts"] == ["silent.example"]
    assert reply["waited_seconds"] == 15
    assert "pdf_retrieval_fallback" not in reply["sources_completed"]
    (error,) = reply["source_errors"]
    assert (error["source"], error["code"]) == ("pdf_retrieval_fallback", "deadline_exceeded")
    assert "15s" in error["message"] and "silent.example" in error["message"]

    text = await tools["get_fulltext"](source=source)
    assert "within 15 s" in text and "silent.example" in text
    assert "completed without usable fulltext" not in text

    reasons = why_no_text(await service.retrieve(FulltextRequest(doi="10.1234/x")))
    assert "no answer within 15 s, not waited for: silent.example" in reasons


# --- links and files -----------------------------------------------------------------------------


def _link(host: str, source: PDFSource = PDFSource.CORE, path: str = "a.pdf") -> PDFLink:
    return PDFLink(url=f"https://{host}/{path}", source=source, access_type="open_access", is_direct_pdf=True)


def _unlisted(path: str) -> PDFLink:
    """A publisher's link that nobody calls open."""
    return PDFLink(url=f"https://silent.example/{path}", source=PDFSource.CROSSREF, access_type="unknown")


class _Library:
    """A downloader whose link sources and hosts answer after a given time."""

    def __init__(
        self,
        loop: VirtualClockLoop,
        monkeypatch: pytest.MonkeyPatch,
        links: dict[str, tuple[float, list[PDFLink]]],
        hosts: dict[str, tuple[float, bool]],
        *,
        receiving: frozenset[str] = frozenset(),
    ) -> None:
        monkeypatch.setattr(fulltext_download, "time", SimpleNamespace(monotonic=loop.time))
        self.loop = loop
        self.started: list[tuple[float, str]] = []
        self.open: dict[str, int] = {}
        self.downloader = FulltextDownloader()

        def calls(*_: Any) -> list[SourceAdapterCall[PDFLink]]:
            return [call(source, *answer) for source, answer in links.items()]

        def call(source: str, seconds: float, items: list[PDFLink]) -> SourceAdapterCall[PDFLink]:
            async def execute() -> SourceAdapterResult[PDFLink]:
                await asyncio.sleep(seconds)
                return SourceAdapterResult(
                    source=source,
                    operation="collect_links",
                    items=items,
                    total_count=len(items),
                    status="ok" if items else "empty",
                )

            return SourceAdapterCall(source=source, operation="collect_links", execute=execute)

        async def download(url: str, source: PDFSource, transfer: Any, **_: Any) -> DownloadResult:
            host = httpx.URL(url).host
            self.started.append((loop.now - 1000.0, url))
            self.open[host] = self.open.get(host, 0) + 1
            assert self.open[host] == 1, "two requests at one host at a time"
            try:
                transfer.receiving = host in receiving
                seconds, good = hosts[host]
                await asyncio.sleep(seconds)
                if not good:
                    return DownloadResult(success=False, error="HTTP 403", url=url, source=source)
                return DownloadResult(success=True, content=b"%PDF-1.4", url=url, source=source)
            finally:
                self.open[host] -= 1

        monkeypatch.setattr(self.downloader, "_build_link_source_calls", calls)
        monkeypatch.setattr(self.downloader, "_browser_session_allowed", lambda _allowed: False)
        monkeypatch.setattr(self.downloader._fetch_phase, "download_with_retry", download)
        monkeypatch.setattr(self.downloader._extract_phase, "extract_pdf_text", AsyncMock(return_value="The text"))

    def read(self) -> tuple[FulltextResult, float]:
        return run_virtual(
            self.downloader.get_fulltext(doi="10.1234/x", total_timeout=13.0, transfer_timeout=58.0), self.loop
        )


def test_a_silent_host_does_not_hold_up_a_copy_elsewhere(
    loop: VirtualClockLoop, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = _Library(
        loop,
        monkeypatch,
        links={"core": (0.2, [_link("silent.example"), _link("good.example")]), "zenodo": (9.0, [])},
        hosts={"silent.example": (NEVER, False), "good.example": (0.5, True)},
    )
    result, seconds = library.read()
    assert result.text_content == "The text"
    assert seconds < 4, "neither the slow link source nor the silent host was waited for"


def test_a_file_that_is_arriving_is_not_cut_off(loop: VirtualClockLoop, monkeypatch: pytest.MonkeyPatch) -> None:
    library = _Library(
        loop,
        monkeypatch,
        links={"core": (0.2, [_link("large.example"), _link("silent.example")])},
        hosts={"large.example": (40.0, True), "silent.example": (NEVER, False)},
        receiving=frozenset({"large.example"}),
    )
    result, seconds = library.read()
    assert result.text_content == "The text" and seconds > 40


@pytest.mark.parametrize(
    ("link", "read"),
    [
        (PDFLink("https://slow.example/a.pdf", PDFSource.UNPAYWALL_REPOSITORY, "green_oa"), True),
        (PDFLink("https://slow.example/a.pdf", PDFSource.OPENALEX, "bronze"), True),
        (PDFLink("https://slow.example/a.pdf", PDFSource.CROSSREF, "unknown"), False),
        (PDFLink("https://slow.example/a", PDFSource.ZENODO, "open_access", is_direct_pdf=False), False),
        (PDFLink("https://slow.example/a.pdf", PDFSource.EUROPE_PMC, "open_access"), False),
    ],
)
def test_only_a_copy_listed_as_open_is_worth_a_slow_host(
    loop: VirtualClockLoop, monkeypatch: pytest.MonkeyPatch, link: PDFLink, read: bool
) -> None:
    """A repository was seen to take 26 to 48 seconds for a copy that Unpaywall lists."""
    library = _Library(loop, monkeypatch, links={"any": (0.2, [link])}, hosts={"slow.example": (28.0, True)})
    result, seconds = library.read()
    assert bool(result.text_content) is read
    assert seconds < (31 if read else 14)


def test_what_was_not_waited_for_is_named(loop: VirtualClockLoop, monkeypatch: pytest.MonkeyPatch) -> None:
    library = _Library(
        loop,
        monkeypatch,
        links={
            "core": (0.2, [_unlisted("a.pdf"), _unlisted("b.pdf"), _link("no.example")]),
            "zenodo": (NEVER, []),
        },
        hosts={"silent.example": (NEVER, False), "no.example": (0.1, False)},
    )
    result, seconds = library.read()
    assert result.text_content is None and seconds < 14
    reasons = {url.split("/")[2] + url[-6:]: reason for url, reason in result.failed_links}
    assert reasons["no.example/a.pdf"] == "HTTP 403"
    assert reasons["silent.example/a.pdf"] == reasons["silent.example/b.pdf"] == "not reached in time"
    discovery = result.require_link_discovery()
    assert discovery.completed_sources == ("core",)
    assert [(error.source, error.kind) for error in discovery.source_errors] == [("zenodo", "timeout")]


def test_candidates_on_one_host_are_asked_one_after_the_other(
    loop: VirtualClockLoop, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = _Library(
        loop,
        monkeypatch,
        links={"core": (0.1, [_link("slow.example"), _link("slow.example", path="b.pdf")])},
        hosts={"slow.example": (4.0, False)},
    )
    result, _ = library.read()
    assert [url[-5:] for _, url in library.started] == ["a.pdf", "b.pdf"]
    assert result.error and "All fulltext candidates failed" in result.error


@pytest.mark.parametrize(
    ("content_type", "status", "arriving"),
    [("application/pdf", 200, True), ("text/html", 200, False), ("application/pdf", 403, False)],
)
async def test_only_a_file_counts_as_arriving(content_type: str, status: int, arriving: bool) -> None:
    def answer(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers={"Content-Type": content_type}, content=b"%PDF-1.4")

    async def public(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        phase = FulltextFetchPhase(
            client_getter=AsyncMock(return_value=client),
            execution_policy_factory=MagicMock(),
            transport_kernel=None,
            max_pdf_size=1000,
            chunk_size=100,
            retryable_status_codes=set(),
            max_concurrent=1,
            request_timeout=5.0,
            address_resolver=public,
        )
        transfer = Transfer()
        await phase.download_from_url_impl("https://a.example/x.pdf", PDFSource.CORE, transfer=transfer)
    assert transfer.receiving is arriving


@pytest.mark.parametrize(("body", "read"), [((0.02,) * 8, True), ((NEVER,), False)])
async def test_a_slow_file_is_read_in_one_request_but_a_silent_host_is_given_up(
    body: tuple[float, ...], read: bool
) -> None:
    """The request timeout bounds silence, not the file: cutting it there and asking again lost the file."""
    requests = 0

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal requests
        requests += 1
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/pdf\r\nConnection: close\r\n\r\n%PDF")
        await writer.drain()
        for pause in body:
            await asyncio.sleep(pause)
            writer.write(b"-")
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    class ToServer(httpx.AsyncHTTPTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=port)
            response = await super().handle_async_request(request)
            response.extensions.pop("network_stream")  # The peer check would see the local server.
            return response

    async def public(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    downloader = FulltextDownloader(timeout=0.1)
    downloader._client = httpx.AsyncClient(transport=ToServer())
    downloader._fetch_phase._address_resolver = public
    link = PDFLink("https://slow.example/a.pdf", PDFSource.UNPAYWALL_REPOSITORY, "green_oa")
    deadline = asyncio.get_running_loop().time() + 5.0
    started = asyncio.get_running_loop().time()
    result = await downloader._download_candidate(
        link,
        article_metadata={},
        allow_browser_session=False,
        deadline=deadline,
        total_timeout=None,
        transfer=Transfer(),
    )
    assert result.success is read, result.error
    assert requests == 1
    assert asyncio.get_running_loop().time() - started < 2
    await downloader.close()
    server.close()


def test_a_race_can_be_ended_from_outside(loop: VirtualClockLoop) -> None:
    async def race() -> Any:
        ended = asyncio.Event()
        asyncio.get_running_loop().call_later(2.0, ended.set)
        attempts = [HedgedAttempt(name, lambda: _after(NEVER, None)) for name in ("first", "second", "third")]
        deadline = FulltextDeadline(60.0, clock=loop.time)
        return await run_hedged(attempts, usable=bool, hedge_after=1.5, deadline=deadline, until=ended)

    outcomes, seconds = run_virtual(race(), loop)
    assert seconds == pytest.approx(2.0)
    assert [outcome.stopped for outcome in outcomes] == ["superseded", "superseded", None]
    assert not any(outcome.skipped_by_deadline for outcome in outcomes)
