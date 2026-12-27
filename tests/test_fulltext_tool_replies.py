"""What ``get_fulltext`` answers when an agent looks for a passage, asks for several articles, or gets no text."""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from pubmed_search.application.fulltext import FulltextService
from pubmed_search.domain.entities.figure import ArticleFigure, ArticleFiguresResult
from pubmed_search.infrastructure.sources.europe_pmc import EuropePMCClient
from pubmed_search.presentation.mcp_server.tools import europe_pmc
from pubmed_search.presentation.mcp_server.tools.article_source import PMCIDSource, PMIDSource
from tests.fixtures.pmc_live_shapes import EUROPE_PMC_PDF_ONLY

_PARTS = "".join(f"<sec><title>Step {n}</title><p>{'Word word. ' * 500}</p></sec>" for n in (1, 2, 3))
_JATS = f"""<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta><title-group>
<article-title>A trial</article-title></title-group><abstract><p>Delirium fell.</p></abstract></article-meta></front>
<body><sec sec-type="methods"><title>Methods</title>{_PARTS}</sec>
<sec sec-type="results"><title>Results</title><p>Delirium fell to 8.5%. Death (any cause) was rare. Costs rose.</p>
<table-wrap><label>Table 1</label><table><tr><th>Outcome</th><th>Drug</th></tr><tr><td>Death</td><td>1%</td></tr></table>
</table-wrap><fig><label>Fig 1</label><caption><p>Survival.</p></caption><graphic xlink:href="g1"/></fig></sec></body>
<back><ref-list><ref><label>1</label><mixed-citation>Lee A. Delirium. Lancet 2020.</mixed-citation></ref></ref-list></back>
</article>"""


# As many abstracts as PMC13070663 has, each in five sections.
_COLLECTION = f"""<article article-type="meeting-report"><front/>{
    "".join(
        f'<sub-article article-type="abstract"><front-stub><title-group><article-title>The effect of treatment number {n} '
        "on symptoms</article-title></title-group></front-stub><body>"
        + "".join(
            f"<sec><title>{kind}</title><p>{'Word word. ' * 20}</p></sec>" for kind in ("Aims", "Methods", "Results")
        )
        + "</body></sub-article>"
        for n in range(808)
    )
}</article>"""


_RECORDS: dict[str, dict[str, Any]] = {
    "1": {"title": "A trial", "pmc_id": "PMC1", "comments_corrections": []},
    "8": {
        "title": "Closed",
        "abstract": "Delirium fell.",
        "comments_corrections": [{"ref_type": "ErratumIn", "pmid": "9", "ref_source": "J Test. 2021;4:7."}],
    },
    "9": {
        "title": "Department of Error.",
        "abstract": "The dose was wrongly given as 5 mg in Table 2.",
        "comments_corrections": [],
    },
}


class _EuropePMC(EuropePMCClient):
    async def get_fulltext_xml(self, pmcid: str) -> str | None:
        texts = {"PMC1": _JATS, "PMC2": _JATS, "PMC5921067": EUROPE_PMC_PDF_ONLY, "PMC13070663": _COLLECTION}
        return texts.get(pmcid)

    async def search(self, *_: Any, **__: Any) -> dict[str, Any]:
        return {"results": []}

    async def get_article(self, _source: str, article_id: str, **_: Any) -> dict[str, Any]:
        return {"pmid": article_id, "doi": f"10.1000/{article_id}"}


@pytest.fixture
def file_addresses() -> AsyncMock:
    return AsyncMock(return_value={"g1": "https://files.example/g1.jpg"})


@pytest.fixture
def get_fulltext(monkeypatch: pytest.MonkeyPatch, file_addresses: AsyncMock) -> Any:
    from pubmed_search.infrastructure.sources.fulltext_models import FulltextResult, PDFLinkDiscoveryResult

    found = FulltextResult(link_discovery=PDFLinkDiscoveryResult(links=(), attempted_sources=(), completed_sources=()))
    oa = {
        "is_oa": True,
        "oa_status": "green",
        "best_oa_location": {
            "url_for_pdf": "https://repo.example/a.pdf",
            "host_type": "repository",
            "version": "submittedVersion",
        },
    }

    def build(*_: Any, record_reader: Any = None, **__: Any) -> FulltextService:
        return FulltextService(
            europe_pmc_client_factory=_EuropePMC,
            unpaywall_client_factory=lambda: SimpleNamespace(get_oa_status=AsyncMock(return_value=oa)),
            core_client_factory=lambda: SimpleNamespace(search=AsyncMock(return_value=None)),
            downloader_factory=lambda: MagicMock(close=AsyncMock(), get_fulltext=AsyncMock(return_value=found)),
            record_reader=record_reader,
            file_addresses=file_addresses,
        )

    async def fetch_details(ids: list[str], **_: Any) -> list[dict[str, Any]]:
        return [
            _RECORDS.get(pmid, {"title": "Closed", "abstract": "Delirium fell. Costs rose."}) | {"pmid": pmid}
            for pmid in ids
        ]

    async def esearch_snapshot(query: str, **_: Any) -> dict[str, Any]:
        return {"pmids": ["1"] if '"PMC1"' in query else []}

    monkeypatch.setattr(europe_pmc, "build_fulltext_service", build)
    monkeypatch.setattr(europe_pmc, "untrusted_proxy_in_use", lambda: False)
    tools: dict[str, Any] = {}
    mcp = MagicMock()
    mcp.tool.return_value = lambda tool: tools.setdefault(tool.__name__, tool)
    europe_pmc.register_europe_pmc_tools(
        mcp, SimpleNamespace(fetch_details=fetch_details, esearch_snapshot=esearch_snapshot)
    )
    return tools["get_fulltext"]


OPEN = PMCIDSource(kind="pmcid", value="PMC1")
CLOSED = PMIDSource(kind="pmid", value="7")


async def test_only_the_matching_passages_are_returned(get_fulltext: Any) -> None:
    text = await get_fulltext(source=OPEN, find="8.5%|death (any")
    assert "`: 2" in text
    assert "- **Results**: Delirium fell to 8.5%.\n- **Results**: Death (any cause) was rare." in text.replace("\\", "")
    assert "Word word" not in text and "Costs" not in text

    reply = json.loads(await get_fulltext(source=OPEN, find="delirium", output_format="json"))
    assert reply["passages"]["count"] == reply["passages"]["returned"] == 3
    assert [row["where"] for row in reply["passages"]["rows"]] == ["Abstract", "Results", "References"]
    assert reply["content_sections"] == []

    # Plain text: a dot is a dot, a capital makes the case count, and a part narrows the search.
    assert "`: 0" in await get_fulltext(source=OPEN, find="8x5")
    assert "`: 0" in await get_fulltext(source=OPEN, find="DELIRIUM")
    rows = json.loads(await get_fulltext(source=OPEN, find="death", sections="table 1", output_format="json"))[
        "passages"
    ]
    assert rows["rows"] == [{"where": "Results > Table 1, row 2", "text": "Death | 1%", "columns": "Outcome | Drug"}]
    text = await get_fulltext(source=OPEN, find="death", sections="table 1")
    headings, row = text.splitlines()[-2:]
    assert headings.endswith("Outcome | Drug") and row == "- **Results > Table 1, row 2**: Death | 1%"


async def test_passages_in_figure_captions_are_found_when_the_figures_are_asked_for(
    get_fulltext: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    retrieve = FulltextService.retrieve

    async def with_figures(self: FulltextService, *args: Any, **options: Any) -> Any:
        result = await retrieve(self, *args, **options)
        result.figures = [
            {"figure_id": "f1", "label": "Fig 1", "caption_text": "Survival.", "image_url": "https://i/1"}
        ]
        return result

    monkeypatch.setattr(FulltextService, "retrieve", with_figures)
    asked = {"source": OPEN, "include_figures": True, "output_format": "json"}
    rows = json.loads(await get_fulltext(**asked, find="survival"))["passages"]["rows"]
    assert rows == [{"where": "Figures > Fig 1", "text": "Survival."}]
    # Of the whole text the figure list has the caption already.
    assert "Figures" not in json.dumps(json.loads(await get_fulltext(**asked))["content_sections"])


async def test_figures_without_an_address_come_with_the_reason(
    get_fulltext: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page of an author manuscript gave a browser check, and the figure list said nothing about it."""
    why = "some image addresses are missing: PMC answered with a browser check; ask again in a few minutes"
    figure = ArticleFigure(figure_id="f1", label="Fig 1", graphic_href="nihms-1-f0001")
    found = ArticleFiguresResult(pmcid="PMC1", total_figures=1, figures=[figure], notes=[why])
    build = europe_pmc.build_fulltext_service

    def with_figures(*args: Any, **options: Any) -> FulltextService:
        service = build(*args, **options)
        service._figure_client_factory = lambda: SimpleNamespace(get_article_figures=AsyncMock(return_value=found))
        return service

    monkeypatch.setattr(europe_pmc, "build_fulltext_service", with_figures)
    for source in (OPEN, [OPEN, CLOSED]):
        assert "ask again in a few minutes" in await get_fulltext(source=source, include_figures=True)
    figure.image_url = "https://i/1"
    assert "ask again in a few minutes" not in await get_fulltext(source=OPEN, include_figures=True)


async def test_passages_beyond_the_size_limit_are_counted(get_fulltext: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = europe_pmc.load_settings()
    monkeypatch.setattr(
        europe_pmc, "load_settings", lambda: settings.model_copy(update={"response_budget_chars": 12_000})
    )
    for output_format in ("markdown", "json"):
        reply = await get_fulltext(source=OPEN, find="word", output_format=output_format)
        assert len(reply) <= 12_000
        assert "`: 1500" in reply and "size limit" in reply if output_format == "markdown" else '"count": 1500' in reply


async def test_an_article_without_text_gets_a_short_reply_with_the_abstract(get_fulltext: Any) -> None:
    text = await get_fulltext(source=CLOSED)
    assert "**No full text was read:**" in text
    assert "## Abstract only\n\nDelirium fell. Costs rose." in text
    assert len(text) < 1_500

    reply = json.loads(await get_fulltext(source=CLOSED, output_format="json"))
    assert reply["abstract_only"] == "Delirium fell. Costs rose." and reply["fulltext_available"] is False
    assert reply["fulltext_plan"]

    text = await get_fulltext(source=CLOSED, find="costs")
    assert "in the abstract, the only text read" in text and "Costs rose." in text and "Delirium" not in text


async def test_several_articles_come_in_one_reply(get_fulltext: Any) -> None:
    sources = [OPEN, CLOSED, PMCIDSource(kind="pmcid", value="PMC2")]
    text = await get_fulltext(source=sources, sections="results")
    first, second, third = text.split("\n\n---\n\n# ") if text.count("\n\n---\n\n# ") == 2 else ("", "", "")
    assert "8.5%" in first and "Abstract only" in second and "8.5%" in third

    reply = json.loads(await get_fulltext(source=sources, find="costs", output_format="json"))
    assert [article["passages"]["count"] for article in reply["articles"]] == [1, 1, 1]
    assert [article["fulltext_available"] for article in reply["articles"]] == [True, False, True]


async def test_a_long_part_lists_its_own_parts_and_a_caption_its_image(get_fulltext: Any) -> None:
    text = await get_fulltext(source=OPEN, sections="methods")
    assert "Parts: Methods > Step 1 (5,499 characters); Methods > Step 2" in text.replace("\\", "")
    text = await get_fulltext(source=OPEN, sections="results,figures")
    assert "Parts:" not in text and "Image: https://files.example/g1.jpg" in text


@pytest.mark.parametrize("budget", [6_000, 45_000])
@pytest.mark.parametrize("output_format", ["json", "toon", "markdown"])
@pytest.mark.parametrize("asked", [{}, {"sections": "methods"}, {"sections": "nowhere"}, {"find": "word"}])
async def test_several_articles_stay_within_the_size_limit(
    get_fulltext: Any, monkeypatch: pytest.MonkeyPatch, budget: int, output_format: Any, asked: dict[str, str]
) -> None:
    settings = europe_pmc.load_settings()
    monkeypatch.setattr(
        europe_pmc, "load_settings", lambda: settings.model_copy(update={"response_budget_chars": budget})
    )
    text = await get_fulltext(source=[OPEN, CLOSED] * 5, output_format=output_format, **asked)

    assert len(text) <= budget
    if output_format == "json":
        articles = json.loads(text)["articles"]
        assert len(articles) == 10
        for article in articles[::2]:
            if "nowhere" in asked.values():
                assert article["fulltext_available"] is True
                assert "Methods" in article.get("sections_available", ["Methods"])
            elif "find" in asked:
                assert "read_omitted" in article or article["passages"]["count"] == 1500
            else:
                # What is left out is named with the call that returns it.
                assert article["status"] == "partial" and "PMC1" in article["read_omitted"][0]
        for article in articles[1::2]:
            assert article["fulltext_available"] is False
            assert article.get("abstract_only") or article["read_omitted"] or article["passages"]
    elif output_format == "markdown":
        assert text.count("\n\n---\n\n") == 9


async def test_a_notice_that_there_is_only_a_pdf_is_not_a_complete_text(get_fulltext: Any) -> None:
    scan = PMCIDSource(kind="pmcid", value="PMC5921067")
    reply = json.loads(await get_fulltext(source=scan, output_format="json"))
    assert reply["fulltext_available"] is False and reply["abstract_only"].startswith("To clarify whether")
    assert "pdf_only" in json.dumps(reply)
    (entry, _) = json.loads(await get_fulltext(source=[scan, OPEN], output_format="json"))["articles"]
    assert entry["why_no_text"][0] == "only a PDF, no text at europe_pmc" and entry["fulltext_available"] is False
    text = await get_fulltext(source=scan, find="PDF")
    assert "in the abstract and the reference list, the only parts read" in text and "`: 0" in text
    assert "References: 1" in text and "- **References**: [1] Yamada" in await get_fulltext(
        source=scan, find="hepatoma"
    )


@pytest.mark.parametrize("output_format", ["markdown", "json", "toon"])
@pytest.mark.parametrize("asked", [{}, {"sections": "methods"}, {"sections": "nosuch"}, {"find": "number 700"}])
async def test_a_meeting_with_hundreds_of_abstracts_fits_in_a_reply(
    get_fulltext: Any, output_format: str, asked: dict[str, str]
) -> None:
    book = PMCIDSource(kind="pmcid", value="PMC13070663")
    text = await get_fulltext(source=book, output_format=output_format, **asked)
    assert len(text) <= europe_pmc.load_settings().response_budget_chars
    if "find" in asked:
        assert "The effect of treatment number 700 on symptoms" in text.replace("\\", "")
    else:
        # The rest is counted, with a call that searches it.
        assert "find=" in text or " more" in text


async def test_figures_too_long_for_a_list_keep_their_addresses(
    get_fulltext: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    figures = [
        {"figure_id": f"f{n}", "label": f"Fig {n}", "caption_text": "Survival. " * 300, "image_url": f"https://i/{n}"}
        for n in (1, 2, 3)
    ]
    retrieve = FulltextService.retrieve

    async def with_figures(self: FulltextService, *args: Any, **options: Any) -> Any:
        result = await retrieve(self, *args, **options)
        result.figures = figures
        return result

    monkeypatch.setattr(FulltextService, "retrieve", with_figures)
    monkeypatch.setattr(
        europe_pmc,
        "load_settings",
        lambda settings=europe_pmc.load_settings(): settings.model_copy(update={"response_budget_chars": 12_000}),
    )
    asked = {"source": [OPEN, PMCIDSource(kind="pmcid", value="PMC2")], "sections": "results", "include_figures": True}
    for entry in json.loads(await get_fulltext(**asked, output_format="json"))["articles"]:
        assert [(figure["label"], figure["image_url"]) for figure in entry["figures"]] == [
            (f"Fig {n}", f"https://i/{n}") for n in (1, 2, 3)
        ]
        assert "include_figures=True" in entry["figure_captions"] and entry["content_sections"]
    text = await get_fulltext(**asked)
    assert text.count("Captions are not in this reply (size limit)") == 2 and len(text) <= 12_000


async def test_the_articles_of_a_list_share_the_time_of_one_request(
    get_fulltext: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[float] = []
    build = europe_pmc.build_fulltext_service

    def recorded(settings: Any, *args: Any, **options: Any) -> Any:
        given.append(settings.fulltext_deadline_seconds)
        return build(settings, *args, **options)

    monkeypatch.setattr(europe_pmc, "build_fulltext_service", recorded)
    monkeypatch.setattr(europe_pmc, "FulltextDeadline", lambda _: SimpleNamespace(remaining=iter((40.0, 1.0)).__next__))
    await get_fulltext(source=[OPEN, PMCIDSource(kind="pmcid", value="PMC2")])
    assert given == [40.0, europe_pmc._MIN_ARTICLE_SECONDS]


async def test_an_entry_of_a_list_says_why_there_is_no_text(get_fulltext: Any) -> None:
    (entry, _) = json.loads(await get_fulltext(source=[CLOSED, OPEN], output_format="json"))["articles"]
    # Its own page comes first, and another version is called one (as an SSRN preprint of PMID 37423228).
    assert entry["why_no_text"] and entry["links"] == ["https://doi.org/10.1000/7", "https://repo.example/a.pdf"]
    assert entry["link_versions"] == {"https://repo.example/a.pdf": "submitted version or preprint"}
    text = (await get_fulltext(source=CLOSED)).replace("\\", "")
    assert "Page of the article: https://doi.org/10.1000/7\nLinks that other sources give, not checked: [" in text
    assert "(https://repo.example/a.pdf)" in text and "submitted version or preprint)" in text
    assert "fulltext_plan" not in entry and "section_provenance" not in entry


async def test_a_corrected_article_says_so_with_the_words_of_the_notice(get_fulltext: Any) -> None:
    corrected = PMIDSource(kind="pmid", value="8")
    says = "corrected: 9 J Test. 2021;4:7. | notice 9 says: "
    text = (await get_fulltext(source=corrected)).replace("\\", "")
    assert f'{says}"The dose was wrongly given as 5 mg in Table 2."' in text
    reply = json.loads(await get_fulltext(source=corrected, output_format="json"))
    (notice,) = [row for row in reply["source_notices"] if row["code"] == "publication_status"]
    assert notice["message"].startswith(says)
    entry = json.loads(await get_fulltext(source=[corrected, OPEN], output_format="json"))["articles"]
    assert entry[0]["warnings"][0].startswith(says) and "warnings" not in entry[1]


async def test_supplements_are_looked_up_for_the_whole_article_only(
    get_fulltext: Any, file_addresses: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing of files is not cached, so a request for one section must not wait for it."""
    files = '<sec><title>Files</title><supplementary-material xlink:href="s1.pdf"/></sec></body>'
    monkeypatch.setattr(sys.modules[__name__], "_JATS", _JATS.replace("</body>", files))
    file_addresses.return_value = {"g1": None, "s1.pdf": "https://files.example/s1.pdf"}

    text = await get_fulltext(source=OPEN, sections="Methods")
    file_addresses.assert_not_awaited()
    assert "1 supplementary file not read: s1.pdf; at https://pmc.ncbi.nlm.nih.gov/articles/PMC1/" in text
    # The images are looked up for the figures anyway, and one request lists all files.
    for sections in (None, "figures"):
        assert "s1.pdf; at https://files.example/s1.pdf" in await get_fulltext(source=OPEN, sections=sections)
    assert file_addresses.await_count == 2


async def test_a_reply_says_what_is_not_in_the_text(get_fulltext: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        sys.modules[__name__],
        "_JATS",
        """<article xmlns:xlink="http://www.w3.org/1999/xlink"><body><sec><title>Methods</title><p>We used R.</p>
<table-wrap id="T1"><label>Table 1</label><table><tr><td>Deaths</td><td>8.5%</td></tr></table></table-wrap></sec>
<sec><title>Results</title><p>Deaths fell (<xref ref-type="table" rid="T1">Table 1</xref>).</p></sec>
<sec><title>Files</title><supplementary-material xlink:href="s1.pdf"/></sec></body></article>""",
    )
    text = (await get_fulltext(source=OPEN, sections="results")).replace("\\", "")
    assert 'cites Table 1, which the source has under Methods; ask for "Table 1" too' in text
    assert "1 supplementary file not read: s1.pdf" in text and "no figures in the source" in text
    reply = json.loads(await get_fulltext(source=[OPEN, CLOSED], output_format="json"))["articles"]
    assert [len(article.get("not_in_text", [])) for article in reply] == [2, 0]
