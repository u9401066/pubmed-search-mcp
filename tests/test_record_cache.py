"""Shared public record cache: hits, freshness, coalescing and the searcher hook."""

from __future__ import annotations

import asyncio
import io
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from pubmed_search.infrastructure.cache import record_cache as record_cache_module
from pubmed_search.infrastructure.cache.record_cache import PublicRecordCache, build_record_cache
from pubmed_search.infrastructure.ncbi import LiteratureSearcher
from pubmed_search.infrastructure.ncbi.base import Entrez
from pubmed_search.shared.settings import AppSettings

if TYPE_CHECKING:
    from pathlib import Path


class Upstream:
    def __init__(self, *, known: set[str] | None = None, gate: asyncio.Event | None = None) -> None:
        self.calls: list[list[str]] = []
        self.known = known
        self.gate = gate

    async def __call__(self, pmids: list[str]) -> list[dict[str, Any]]:
        self.calls.append(list(pmids))
        if self.gate is not None:
            await self.gate.wait()
        return [{"pmid": p, "title": f"Record {p}"} for p in pmids if self.known is None or p in self.known]


@pytest.fixture(params=["sqlite", "memory"])
def cache(request: pytest.FixtureRequest, tmp_path: Path) -> PublicRecordCache:
    path = tmp_path / "public" / "records.sqlite" if request.param == "sqlite" else None
    return PublicRecordCache(path, ttl_seconds=3600)


async def test_second_read_is_served_from_the_cache(cache: PublicRecordCache) -> None:
    upstream = Upstream()
    first = await cache.get_many(["2", "1", "2"], upstream)
    second = await cache.get_many(["1", "3"], upstream)

    assert [row["pmid"] for row in first] == ["2", "1"]
    assert [row["pmid"] for row in second] == ["1", "3"]
    assert upstream.calls == [["2", "1"], ["3"]]
    assert cache.stats() == {"hits": 1, "misses": 3, "coalesced": 0, "upstream_calls": 2}
    assert set(cache.fetched_at(["1", "2", "9"])) == {"1", "2"}


async def test_fresh_reads_and_expired_entries_go_upstream(
    cache: PublicRecordCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    upstream = Upstream()
    await cache.get_many(["1"], upstream)
    await cache.get_many(["1"], upstream, max_age_seconds=0)
    now = record_cache_module.time.time()
    monkeypatch.setattr(record_cache_module.time, "time", lambda: now + 7200)
    await cache.get_many(["1"], upstream)

    assert upstream.calls == [["1"], ["1"], ["1"]]


async def test_concurrent_requests_share_one_upstream_call_per_pmid(cache: PublicRecordCache) -> None:
    gate = asyncio.Event()
    upstream = Upstream(gate=gate)
    first = asyncio.create_task(cache.get_many(["1", "2"], upstream))
    await asyncio.sleep(0.05)
    second = asyncio.create_task(cache.get_many(["2", "3"], upstream))
    await asyncio.sleep(0.05)
    gate.set()

    assert [row["pmid"] for row in await first] == ["1", "2"]
    assert [row["pmid"] for row in await second] == ["2", "3"]
    assert upstream.calls == [["1", "2"], ["3"]]
    assert cache.stats()["coalesced"] == 1


async def test_unknown_records_are_not_cached(cache: PublicRecordCache) -> None:
    upstream = Upstream(known={"1"})
    assert [row["pmid"] for row in await cache.get_many(["1", "99"], upstream)] == ["1"]
    await cache.get_many(["1", "99"], upstream)

    assert upstream.calls == [["1", "99"], ["99"]]


async def test_an_upstream_failure_reaches_every_waiter_and_is_not_cached(cache: PublicRecordCache) -> None:
    gate = asyncio.Event()

    async def failing(pmids: list[str]) -> list[dict[str, Any]]:
        await gate.wait()
        raise TimeoutError

    first = asyncio.create_task(cache.get_many(["1"], failing))
    await asyncio.sleep(0.05)
    second = asyncio.create_task(cache.get_many(["1"], failing))
    await asyncio.sleep(0.05)
    gate.set()

    for task in (first, second):
        with pytest.raises(TimeoutError):
            await task
    upstream = Upstream()
    await cache.get_many(["1"], upstream)
    assert upstream.calls == [["1"]]


async def test_callers_cannot_change_cached_records(cache: PublicRecordCache) -> None:
    upstream = Upstream()
    (row,) = await cache.get_many(["1"], upstream)
    row["title"] = "changed by a caller"
    (again,) = await cache.get_many(["1"], upstream)

    assert again["title"] == "Record 1"


async def test_a_new_server_process_reuses_the_cache_file(tmp_path: Path) -> None:
    path = tmp_path / "records.sqlite"
    upstream = Upstream()
    await PublicRecordCache(path, ttl_seconds=3600).get_many(["1"], upstream)
    await PublicRecordCache(path, ttl_seconds=3600).get_many(["1"], upstream)

    assert upstream.calls == [["1"]]


async def test_rows_an_older_version_wrote_are_read_again(tmp_path: Path) -> None:
    path = tmp_path / "records.sqlite"
    upstream = Upstream()
    cache = PublicRecordCache(path, ttl_seconds=3600)
    await cache.get_many(["1", "2"], upstream)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""UPDATE records SET payload = '{"pmid": "1", "title": "A(2)"}' WHERE pmid = '1'""")
    rows = await cache.get_many(["1", "2"], upstream)

    assert upstream.calls == [["1", "2"], ["1"]]
    assert rows == [{"pmid": "1", "title": "Record 1"}, {"pmid": "2", "title": "Record 2"}]


def test_the_cache_can_be_switched_off(tmp_path: Path) -> None:
    on = build_record_cache(AppSettings(PUBMED_RECORD_CACHE="on"), tmp_path)
    assert on is not None and on.path == tmp_path / "public" / "records.sqlite"
    assert build_record_cache(AppSettings(PUBMED_RECORD_CACHE="off"), tmp_path) is None


async def test_fetch_details_reads_through_the_attached_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    searcher = LiteratureSearcher(email="test@example.invalid")
    upstream = Upstream()
    monkeypatch.setattr(searcher, "_fetch_details_upstream", upstream)
    searcher.use_record_cache(PublicRecordCache(tmp_path / "records.sqlite", ttl_seconds=3600))

    await searcher.fetch_details(["1"])
    await searcher.fetch_details(["1"])
    await searcher.fetch_details(["1"], max_age_seconds=0)

    assert upstream.calls == [["1"], ["1"]]


@pytest.mark.parametrize("readable", [True, False])
async def test_a_record_read_for_its_references_is_not_read_again(
    readable: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doctype = '<!DOCTYPE PubmedArticleSet SYSTEM "https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_250101.dtd">'
    record = f"""<?xml version="1.0"?>{doctype if readable else ""}<PubmedArticleSet><PubmedArticle>
        <MedlineCitation Status="MEDLINE" Owner="NLM"><PMID Version="1">1</PMID><Article PubModel="Print"><Journal>
        <JournalIssue CitedMedium="Print"><PubDate><Year>2015</Year></PubDate></JournalIssue><Title>Gut</Title></Journal>
        <ArticleTitle>Read for its references</ArticleTitle></Article></MedlineCitation><PubmedData><ReferenceList>
        <Reference><Citation>A</Citation><ArticleIdList><ArticleId IdType="pubmed">2</ArticleId></ArticleIdList>
        </Reference></ReferenceList></PubmedData></PubmedArticle></PubmedArticleSet>"""
    links = """<?xml version="1.0"?><!DOCTYPE eLinkResult PUBLIC "-//NLM//DTD elink 20101123//EN"
        "https://eutils.ncbi.nlm.nih.gov/eutils/dtd/20101123/elink.dtd"><eLinkResult><LinkSet><DbFrom>pubmed</DbFrom>
        <IdList><Id>1</Id></IdList></LinkSet></eLinkResult>"""
    monkeypatch.setattr(Entrez, "efetch", lambda **_: io.BytesIO(record.encode()))
    monkeypatch.setattr(Entrez, "elink", lambda **_: io.BytesIO(links.encode()))
    searcher = LiteratureSearcher(email="test@example.invalid")
    upstream = Upstream()
    monkeypatch.setattr(searcher, "_fetch_details_upstream", upstream)
    searcher.use_record_cache(PublicRecordCache(tmp_path / "records.sqlite", ttl_seconds=3600))

    assert (await searcher.get_reference_links(["1"]))[0] == {"1": {"2": "pubmed"}}
    (row,) = await searcher.fetch_details(["1"])

    assert (row["title"], row.get("year")) == (("Read for its references", "2015") if readable else ("Record 1", None))
    assert upstream.calls == ([] if readable else [["1"]])


async def test_cancelling_one_waiter_does_not_cancel_the_shared_fetch(cache: PublicRecordCache) -> None:
    gate = asyncio.Event()
    upstream = Upstream(gate=gate)
    fetching = asyncio.create_task(cache.get_many(["1"], upstream))
    await asyncio.sleep(0.05)
    cancelled = asyncio.create_task(cache.get_many(["1"], upstream))
    patient = asyncio.create_task(cache.get_many(["1"], upstream))
    await asyncio.sleep(0.05)
    cancelled.cancel()
    await asyncio.sleep(0)
    gate.set()

    assert [row["pmid"] for row in await patient] == ["1"]  # another tenant's timeout is not ours
    assert [row["pmid"] for row in await fetching] == ["1"]
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    assert upstream.calls == [["1"]]
