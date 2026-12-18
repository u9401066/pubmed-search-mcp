"""
Tests for Session management and Article caching.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from pubmed_search.application.session import (
    MAX_SESSION_EVENT_LOG,
    RESEARCH_SESSION_SCHEMA_VERSION,
    SESSION_INDEX_SCHEMA_VERSION,
    ArticleCache,
    CachedArticle,
    ResearchSession,
    SearchRecord,
    SessionManager,
)


def test_seen_article_identifiers_use_only_current_completed_and_partial_runs(tmp_path) -> None:
    manager = SessionManager(data_dir=str(tmp_path))
    assert manager.seen_article_identifiers() == (frozenset(), frozenset(), 0)
    for status, pmid, doi in [
        ("completed", "101", " HTTPS://DOI.ORG/10.1/ABC "),
        ("partial", "102", " doi:10.1/abc "),
        ("failed", "103", "10.1/failed"),
        ("cancelled", "104", "10.1/cancelled"),
    ]:
        run = manager.start_search_run("topic")
        manager.complete_search_run(
            run["run_id"],
            pmids=[pmid],
            result_refs=[{"pmid": pmid + "0", "doi": doi}],
            status=status,
        )
    manager.start_search_run("in flight")
    assert manager.seen_article_identifiers() == (
        frozenset({"101", "1010", "102", "1020"}),
        frozenset({"10.1/abc"}),
        2,
    )
    current = manager.get_current_session()
    assert current is not None
    reloaded = SessionManager(data_dir=str(tmp_path))
    assert reloaded.get_session_info() is not None
    assert reloaded.get_session_info()["session_id"] == current.session_id
    assert reloaded.seen_article_identifiers() == manager.seen_article_identifiers()
    manager.create_session("other topic")
    assert manager.seen_article_identifiers() == (frozenset(), frozenset(), 0)


class TestCachedArticle:
    """Tests for CachedArticle dataclass."""

    async def test_create_cached_article(self):
        """Test creating a CachedArticle."""
        article = CachedArticle(
            pmid="12345678",
            title="Test Article",
            authors=["Smith J"],
            abstract="Test abstract",
            journal="Test Journal",
            year="2024",
        )

        assert article.pmid == "12345678"
        assert article.title == "Test Article"
        assert article.cached_at is not None

    async def test_cached_article_not_expired(self):
        """Test that fresh cache entry is not expired."""
        article = CachedArticle(pmid="123", title="Test", authors=[], abstract="", journal="", year="")
        assert not article.is_expired(max_age_days=7)

    async def test_cached_article_expired(self):
        """Test that old cache entry is expired."""
        old_time = (datetime.now() - timedelta(days=10)).isoformat()
        article = CachedArticle(
            pmid="123",
            title="Test",
            authors=[],
            abstract="",
            journal="",
            year="",
            cached_at=old_time,
        )
        assert article.is_expired(max_age_days=7)


class TestSearchRecord:
    """Tests for SearchRecord dataclass."""

    async def test_create_search_record(self):
        """Test creating a SearchRecord."""
        record = SearchRecord(
            query="diabetes treatment",
            timestamp=datetime.now().isoformat(),
            result_count=100,
            pmids=["123", "456", "789"],
        )

        assert record.query == "diabetes treatment"
        assert record.result_count == 100
        assert len(record.pmids) == 3

    async def test_search_record_with_filters(self):
        """Test SearchRecord with filters."""
        record = SearchRecord(
            query="cancer",
            timestamp=datetime.now().isoformat(),
            result_count=50,
            pmids=[],
            filters={"date_from": "2020", "publication_type": "Review"},
        )

        assert record.filters["date_from"] == "2020"
        assert record.filters["publication_type"] == "Review"


class TestResearchSession:
    """Tests for ResearchSession dataclass."""

    async def test_create_session(self):
        """Test creating a ResearchSession."""
        session = ResearchSession(session_id="test-001", topic="diabetes research")

        assert session.session_id == "test-001"
        assert session.topic == "diabetes research"
        assert session.schema_version == RESEARCH_SESSION_SCHEMA_VERSION
        assert not hasattr(session, "article_cache")
        assert session.search_history == []
        assert session.event_log == []

    async def test_session_touch(self):
        """Test updating session timestamp."""
        session = ResearchSession(session_id="test-001")
        old_time = session.updated_at

        # Small delay to ensure timestamp changes
        import time

        time.sleep(0.01)
        session.touch()

        assert session.updated_at != old_time

    @pytest.mark.parametrize("schema_version", [None, "research-session/v0", "research-session/v999"])
    def test_from_dict_rejects_missing_or_unknown_schema(self, schema_version: str | None):
        payload = ResearchSession(session_id="strict-session").to_dict()
        if schema_version is None:
            payload.pop("schema_version")
        else:
            payload["schema_version"] = schema_version

        with pytest.raises(ValueError, match=r"research session|schema version"):
            ResearchSession.from_dict(payload)

    def test_from_dict_rejects_unknown_state_fields(self):
        payload = ResearchSession(session_id="strict-session").to_dict()
        payload["article_cache"] = {"123": {"title": "retired snapshot"}}

        with pytest.raises(ValueError, match="Invalid research session payload"):
            ResearchSession.from_dict(payload)


class TestArticleCache:
    """Tests for ArticleCache class."""

    @pytest.mark.parametrize("persist", [False, True])
    @pytest.mark.parametrize("authors", [None, "Smith J", [{"name": "Smith J", "orcid": "0000-0001"}]])
    def test_provider_metadata_survives_cache_round_trip(self, tmp_path, persist, authors):
        """Canonical cache fields must accept provider metadata without losing it."""
        data = {
            "pmid": "12345",
            "title": "Trial",
            "year": 2024,
            "abstract": None,
            "journal": None,
            "doi": None,
            "pmc_id": None,
            "authors": authors,
            "identifiers": {"pmid": "12345"},
        }
        cache_dir = str(tmp_path) if persist else None
        cache = ArticleCache(cache_dir=cache_dir)
        assert cache.put_many([data]) == 1
        if persist:
            cache = ArticleCache(cache_dir=cache_dir)
        article = cache.get("12345")
        assert article is not None
        assert article.year == "2024"
        assert article.doi == article.abstract == article.journal == article.pmc_id == ""
        assert article.authors == ([] if authors is None else ["Smith J"])
        assert {key: article.as_article_dict()[key] for key in data} == data
        assert "cached_at" not in data

    def test_retired_legacy_payload_warmup_is_not_exposed(self):
        assert not hasattr(ArticleCache(), "warmup")

    async def test_memory_only_cache(self):
        """Test cache without persistence."""
        cache = ArticleCache(cache_dir=None)

        # Add article using put()
        cache.put(
            "12345",
            {
                "pmid": "12345",
                "title": "Test",
                "authors": ["Author"],
                "abstract": "Abstract",
                "journal": "Journal",
                "year": "2024",
            },
        )

        # Retrieve
        retrieved = cache.get("12345")
        assert retrieved is not None
        assert retrieved.title == "Test"

    async def test_cache_with_persistence(self, temp_dir):
        """Test cache with file persistence."""
        cache = ArticleCache(cache_dir=str(temp_dir))

        cache.put(
            "99999",
            {
                "pmid": "99999",
                "title": "Persistent Article",
                "authors": [],
                "abstract": "",
                "journal": "",
                "year": "",
            },
        )

        # Check file was created
        cache_file = temp_dir / "article_cache.json"
        assert cache_file.exists()

        # Load in new cache instance
        cache2 = ArticleCache(cache_dir=str(temp_dir))
        retrieved = cache2.get("99999")
        assert retrieved is not None
        assert retrieved.title == "Persistent Article"

    async def test_cache_rejects_retired_unwrapped_article_payload(self, temp_dir):
        """Raw article dictionaries are not silently migrated into cache entries."""
        cache_file = temp_dir / "article_cache.json"
        cache_file.write_text(
            json.dumps(
                {
                    "12345": {
                        "pmid": "12345",
                        "title": "Legacy Article",
                        "authors": ["Author"],
                        "abstract": "",
                        "journal": "Journal",
                        "journal_abbrev": "J",
                        "year": "2024",
                        "identifiers": {"pmid": "12345", "doi": "10.1000/legacy"},
                    }
                }
            ),
            encoding="utf-8",
        )

        cache = ArticleCache(cache_dir=str(temp_dir))
        assert cache.get("12345") is None

    async def test_cache_miss(self):
        """Test cache miss returns None."""
        cache = ArticleCache()
        assert cache.get("nonexistent") is None

    async def test_cache_has(self):
        """Test get() returns None for missing, value for existing."""
        cache = ArticleCache()

        # Should return None for nonexistent
        assert cache.get("12345") is None

        cache.put(
            "12345",
            {
                "pmid": "12345",
                "title": "Test",
                "authors": [],
                "abstract": "",
                "journal": "",
                "year": "",
            },
        )

        # Should return the cached article
        assert cache.get("12345") is not None


class TestSessionManager:
    """Tests for SessionManager class."""

    def test_injected_empty_cache_remains_shared(self):
        cache = ArticleCache()
        manager = SessionManager(article_cache=cache)
        manager.add_to_cache([{"pmid": "12345", "title": "Shared cache"}])
        article = cache.get("12345")
        assert article is not None
        assert article.title == "Shared cache"

    async def test_create_session_manager(self, temp_dir):
        """Test creating SessionManager."""
        manager = SessionManager(data_dir=str(temp_dir))
        assert manager is not None

    async def test_get_or_create_session(self, temp_dir):
        """Test getting or creating a session."""
        manager = SessionManager(data_dir=str(temp_dir))

        session = manager.get_or_create_session("test-topic")
        assert session is not None
        assert session.topic == "test-topic"

    async def test_session_persistence(self, temp_dir):
        """Test session is persisted."""
        manager1 = SessionManager(data_dir=str(temp_dir))
        manager1.get_or_create_session("persistent-topic")

        # SessionManager auto-saves, no explicit save needed

        # Load in new manager
        manager2 = SessionManager(data_dir=str(temp_dir))

        # Should have the session (either as current or in sessions list)
        session2 = manager2.get_current_session()
        assert session2 is not None or len(manager2._sessions) > 0

    async def test_add_to_cache(self, temp_dir, mock_article_data):
        """Test adding articles to cache."""
        manager = SessionManager(data_dir=str(temp_dir))
        manager.get_or_create_session("test")

        manager.add_to_cache([mock_article_data])

        # Check cache
        cached = manager.get_from_cache(mock_article_data["pmid"])
        assert cached is not None

    async def test_add_search_record(self, temp_dir):
        """Test adding search record."""
        manager = SessionManager(data_dir=str(temp_dir))
        manager.get_or_create_session("test")

        manager.add_search_record("diabetes", ["123", "456"])

        session = manager.get_current_session()
        assert len(session.search_history) == 1
        assert session.search_history[0]["query"] == "diabetes"
        assert session.event_log[-1]["kind"] == "search_recorded"

    def test_concurrent_search_writes_are_not_lost_and_files_remain_parseable(self, temp_dir):
        manager = SessionManager(data_dir=str(temp_dir))
        session = manager.get_or_create_session("concurrent")
        session_file = temp_dir / f"session_{session.session_id}.json"
        index_file = temp_dir / "sessions.json"

        def _record(index: int) -> None:
            manager.add_search_record(f"query-{index}", [str(index)], {"worker": index})

        with ThreadPoolExecutor(max_workers=12) as executor:
            list(executor.map(_record, range(80)))

        session_payload = json.loads(session_file.read_text(encoding="utf-8"))
        index_payload = json.loads(index_file.read_text(encoding="utf-8"))
        assert isinstance(session_payload, dict)
        assert isinstance(index_payload, dict)
        assert session_payload["schema_version"] == RESEARCH_SESSION_SCHEMA_VERSION
        assert index_payload["schema_version"] == SESSION_INDEX_SCHEMA_VERSION
        assert "article_cache" not in session_payload
        assert list(temp_dir.glob(".*.tmp")) == []

        current = manager.get_current_session()
        assert current is not None
        assert len(current.search_history) == 80
        assert {record["query"] for record in current.search_history} == {f"query-{index}" for index in range(80)}

        reloaded = SessionManager(data_dir=str(temp_dir)).get_current_session()
        assert reloaded is not None
        assert len(reloaded.search_history) == 80

    def test_session_queries_and_search_inputs_are_detached(self, temp_dir):
        manager = SessionManager(data_dir=str(temp_dir))
        manager.get_or_create_session("detached")
        pmids = ["123"]
        filters = {"nested": {"terms": ["initial"]}}

        manager.add_search_record("query", pmids, filters)
        pmids.append("caller-mutation")
        filters["nested"]["terms"].append("caller-mutation")

        first = manager.get_current_session()
        assert first is not None
        assert first.search_history[0]["pmids"] == ["123"]
        assert first.search_history[0]["filters"] == {"nested": {"terms": ["initial"]}}

        first.search_history[0]["pmids"].append("snapshot-mutation")
        second = manager.get_current_session()
        assert second is not None
        assert second.search_history[0]["pmids"] == ["123"]

    def test_targeted_session_reads_return_detached_rows(self, temp_dir):
        manager = SessionManager(data_dir=str(temp_dir))
        manager.get_or_create_session("detached")
        manager.add_search_record("query", ["123"])

        history = manager.get_search_history()
        assert history is not None
        history[0]["pmids"].append("caller-mutation")
        summary = manager.get_session_summary(history_limit=1)
        summary["reading_list"]["999"] = {}

        assert manager.get_search_history(limit=1) == [
            {**history[0], "pmids": ["123"]},
        ]
        assert manager.get_search_history(limit=0) == []
        assert manager.get_session_summary()["reading_list"] == {}
        assert summary["search_history"][0]["index"] == 0

    def test_loading_a_session_neither_copies_nor_re_redacts_persisted_runs(self, temp_dir):
        """Runs are sanitized when written; loading only validates their shape."""
        writer = SessionManager(data_dir=str(temp_dir))
        writer.get_or_create_session("load")
        run = writer.start_search_run("aspirin", request={"query": "aspirin", "limit": 5})
        writer.complete_search_run(run["run_id"], pmids=["1"], result_count=1)

        with (
            patch(
                "pubmed_search.application.session.manager._sanitize_persisted_value",
                side_effect=AssertionError("a load must not re-redact persisted runs"),
            ),
            patch(
                "pubmed_search.application.session.manager.copy.deepcopy",
                side_effect=AssertionError("a load must not deep-copy the parsed payload"),
            ),
        ):
            reader = SessionManager(data_dir=str(temp_dir))

        loaded = reader.get_search_run(run["run_id"])
        assert loaded is not None
        assert loaded["status"] == "completed"
        assert loaded["request"]["query"] == "aspirin"

    def test_persistence_failure_is_reported_to_the_caller(self, temp_dir):
        manager = SessionManager(data_dir=str(temp_dir))
        manager.get_or_create_session("persistence")

        with (
            patch(
                "pubmed_search.application.session.manager.atomic_write_json",
                side_effect=OSError("disk unavailable"),
            ),
            pytest.raises(OSError, match="disk unavailable"),
        ):
            manager.add_search_record("must-persist", ["123"])

    async def test_event_log_is_bounded(self, temp_dir):
        """Test that session event log keeps only the most recent entries."""
        manager = SessionManager(data_dir=str(temp_dir))
        manager.get_or_create_session("test")

        for index in range(MAX_SESSION_EVENT_LOG + 5):
            manager.add_search_record(f"query-{index}", [str(index)])

        session = manager.get_current_session()
        assert len(session.event_log) == MAX_SESSION_EVENT_LOG
        assert session.event_log[-1]["details"]["query"] == f"query-{MAX_SESSION_EVENT_LOG + 4}"

    async def test_find_cached_search(self, temp_dir, mock_article_data):
        """Test finding cached search results."""
        manager = SessionManager(data_dir=str(temp_dir))
        manager.get_or_create_session("test")

        # Add articles and record search
        manager.add_to_cache([mock_article_data])
        manager.add_search_record("diabetes treatment", [mock_article_data["pmid"]])

        # Should find cached results
        cached = manager.find_cached_search("diabetes treatment")
        assert cached is not None
        assert len(cached) == 1
        assert cached[0]["pmid"] == mock_article_data["pmid"]

        # Case insensitive
        cached2 = manager.find_cached_search("DIABETES TREATMENT")
        assert cached2 is not None

        # Different query should return None
        not_cached = manager.find_cached_search("cancer therapy")
        assert not_cached is None

    async def test_get_session_summary_includes_recent_events(self, temp_dir):
        """Test session summary surfaces recent debug events."""
        manager = SessionManager(data_dir=str(temp_dir))
        manager.get_or_create_session("test")
        manager.add_search_record("diabetes", ["123", "456"])

        summary = manager.get_session_summary()
        assert summary["event_entries"] >= 2
        assert summary["recent_events"]
        assert any(event["kind"] == "search_recorded" for event in summary["recent_events"])

    async def test_find_cached_search_with_limit(self, temp_dir):
        """Test cache lookup respects limit parameter."""
        manager = SessionManager(data_dir=str(temp_dir))
        manager.get_or_create_session("test")

        # Add 3 articles
        articles = [
            {
                "pmid": "111",
                "title": "Article 1",
                "authors": [],
                "abstract": "",
                "journal": "",
                "year": "2024",
            },
            {
                "pmid": "222",
                "title": "Article 2",
                "authors": [],
                "abstract": "",
                "journal": "",
                "year": "2024",
            },
            {
                "pmid": "333",
                "title": "Article 3",
                "authors": [],
                "abstract": "",
                "journal": "",
                "year": "2024",
            },
        ]
        manager.add_to_cache(articles)
        manager.add_search_record("test query", ["111", "222", "333"])

        # Request more than cached - should return None
        cached = manager.find_cached_search("test query", limit=5)
        assert cached is None

        # Request exactly what's cached - should work
        cached = manager.find_cached_search("test query", limit=3)
        assert cached is not None
        assert len(cached) == 3

        # Request less than cached - should return limited
        cached = manager.find_cached_search("test query", limit=2)
        assert cached is not None
        assert len(cached) == 2
