"""Shared cache of public PubMed records, with in-flight request coalescing.

Design:
    PubMed records are public, so one cache of ``fetch_details`` rows serves
    every tenant and agent of a server: a team of agents working one record
    set, or a second question over records an earlier session read, does not
    fetch them again under NCBI's request limit. Each entry keeps
    ``fetched_at`` so a run can state what it read and when. Concurrent
    requests for the same PMID share one upstream call: the first caller
    fetches every PMID nobody else is fetching in one batch, later callers
    await that batch.

    Entries older than the TTL are refetched; ``max_age_seconds=0`` always
    reads upstream (checks that depend on retraction status use it) and
    refreshes the entry. Records PubMed does not return are not cached, so a
    missing PMID is asked again next time. Rows of another ``_ROW_FORMAT``
    count as absent, also when an older version sharing the file wrote them.

Maintenance:
    Only PMIDs and the public record payload are stored: no query text, tenant
    or agent. Counters (``hits``, ``misses``, ``coalesced``,
    ``upstream_calls``) live in the same file for the harness. SQLite work
    runs in a worker thread; the in-flight table belongs to one event loop.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from pubmed_search.shared.settings import AppSettings

logger = logging.getLogger(__name__)

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS records (pmid TEXT PRIMARY KEY, payload TEXT NOT NULL, "
    "fetched_at TEXT NOT NULL, fetched_ts REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS stats (name TEXT PRIMARY KEY, value INTEGER NOT NULL)",
)
#: Raise it when ``fetch_details`` writes other values for the same record, so cached rows are read again.
_ROW_FORMAT = 10
_FORMAT_KEY = "_row_format"
STAT_NAMES = ("hits", "misses", "coalesced", "upstream_calls")


class PublicRecordCache:
    """PMID-keyed cache of public PubMed records shared by every tenant of a server."""

    def __init__(self, path: Path | str | None, *, ttl_seconds: float) -> None:
        self._path = Path(path) if path is not None else None
        self._ttl = max(0.0, float(ttl_seconds))
        self._memory: dict[str, tuple[dict[str, Any], float]] = {}
        self._stats = dict.fromkeys(STAT_NAMES, 0)
        self._lock = threading.Lock()
        self._inflight: dict[str, asyncio.Future[dict[str, Any] | None]] = {}
        self._inflight_loop: asyncio.AbstractEventLoop | None = None
        if self._path is not None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with closing(self._connect()) as db, db:
                for statement in _SCHEMA:
                    db.execute(statement)

    @property
    def path(self) -> Path | None:
        return self._path

    def _connect(self) -> sqlite3.Connection:
        if self._path is None:
            msg = "the in-memory record cache has no database"
            raise RuntimeError(msg)
        db = sqlite3.connect(self._path, timeout=30)
        db.execute("PRAGMA journal_mode=WAL")
        return db

    # -- storage (worker thread) -------------------------------------------

    def _load(self, pmids: Sequence[str], min_ts: float) -> dict[str, dict[str, Any]]:
        if self._path is None:
            with self._lock:
                return {
                    p: copy.deepcopy(entry[0])
                    for p in pmids
                    if (entry := self._memory.get(p)) is not None and entry[1] >= min_ts
                }
        found: dict[str, dict[str, Any]] = {}
        with closing(self._connect()) as db:
            for offset in range(0, len(pmids), 500):
                chunk = list(pmids[offset : offset + 500])
                marks = ",".join("?" * len(chunk))
                query = f"SELECT pmid, payload FROM records WHERE pmid IN ({marks}) AND fetched_ts >= ?"  # noqa: S608  # nosec B608 - bound placeholders only
                for pmid, payload in db.execute(query, (*chunk, min_ts)):
                    row = json.loads(payload)
                    if row.pop(_FORMAT_KEY, None) == _ROW_FORMAT:
                        found[pmid] = row
        return found

    def _store(self, rows: Sequence[dict[str, Any]], stats: dict[str, int]) -> None:
        now = time.time()
        stamp = datetime.fromtimestamp(now, tz=timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            for name, value in stats.items():
                self._stats[name] += value
            if self._path is None:
                for row in rows:
                    self._memory[str(row["pmid"])] = (copy.deepcopy(row), now)
                return
            with closing(self._connect()) as db, db:
                db.executemany(
                    "INSERT INTO records (pmid, payload, fetched_at, fetched_ts) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(pmid) DO UPDATE SET payload=excluded.payload, fetched_at=excluded.fetched_at, "
                    "fetched_ts=excluded.fetched_ts",
                    [
                        (
                            str(row["pmid"]),
                            json.dumps({**row, _FORMAT_KEY: _ROW_FORMAT}, ensure_ascii=False, default=str),
                            stamp,
                            now,
                        )
                        for row in rows
                    ],
                )
                db.executemany(
                    "INSERT INTO stats (name, value) VALUES (?, ?) "
                    "ON CONFLICT(name) DO UPDATE SET value = value + excluded.value",
                    [(name, value) for name, value in stats.items() if value],
                )

    def stats(self) -> dict[str, int]:
        """Counters since the cache file was created (this process only without a file)."""
        if self._path is None:
            with self._lock:
                return dict(self._stats)
        with closing(self._connect()) as db:
            stored = dict(db.execute("SELECT name, value FROM stats"))
        return {name: int(stored.get(name, 0)) for name in STAT_NAMES}

    def fetched_at(self, pmids: Sequence[str]) -> dict[str, str]:
        """When each cached PMID was read from PubMed (ISO 8601, UTC)."""
        if self._path is None:
            return {
                p: datetime.fromtimestamp(self._memory[p][1], tz=timezone.utc).isoformat(timespec="seconds")
                for p in pmids
                if p in self._memory
            }
        with closing(self._connect()) as db:
            marks = ",".join("?" * len(pmids))
            query = f"SELECT pmid, fetched_at FROM records WHERE pmid IN ({marks})"  # noqa: S608  # nosec B608 - bound placeholders only
            return dict(db.execute(query, list(pmids))) if pmids else {}

    # -- reads ---------------------------------------------------------------

    def _inflight_table(self) -> dict[str, asyncio.Future[dict[str, Any] | None]]:
        loop = asyncio.get_running_loop()
        if self._inflight_loop is not loop:
            self._inflight, self._inflight_loop = {}, loop
        return self._inflight

    async def get_many(
        self,
        pmids: Sequence[str],
        fetch: Callable[[list[str]], Awaitable[list[dict[str, Any]]]],
        *,
        max_age_seconds: float | None = None,
    ) -> list[dict[str, Any]]:
        """Records for ``pmids`` in request order, fetching only what is stale or missing."""
        wanted = list(dict.fromkeys(str(pmid).strip() for pmid in pmids if str(pmid).strip()))
        if not wanted:
            return []
        max_age = self._ttl if max_age_seconds is None else max(0.0, max_age_seconds)
        cached = (
            await asyncio.to_thread(self._load, wanted, time.time() - max_age) if max_age > 0 and self._ttl > 0 else {}
        )
        inflight = self._inflight_table()
        waiting = {p: inflight[p] for p in wanted if p not in cached and p in inflight and max_age > 0}
        missing = [p for p in wanted if p not in cached and p not in waiting]
        fetched: dict[str, dict[str, Any]] = {}
        if missing:
            loop = asyncio.get_running_loop()
            futures = {p: loop.create_future() for p in missing}
            for pmid, future in futures.items():
                inflight.setdefault(pmid, future)
            try:
                rows = await fetch(missing)
                fetched = {str(row["pmid"]): row for row in rows or [] if isinstance(row, dict) and row.get("pmid")}
            except BaseException as exc:
                for future in futures.values():
                    if not future.done():
                        future.set_exception(exc)
                        future.exception()  # retrieved: waiters re-raise it themselves
                raise
            finally:
                for pmid, future in futures.items():
                    if inflight.get(pmid) is future:
                        del inflight[pmid]
                    if not future.done():
                        future.set_result(fetched.get(pmid))
        shared = {}
        for pmid, future in waiting.items():
            # shield: cancelling this caller must not cancel the fetch other callers share.
            row = await asyncio.shield(future)
            if row is not None:
                shared[pmid] = row
        stats = {
            "hits": len(cached),
            "misses": len(missing),
            "coalesced": len(waiting),
            "upstream_calls": int(bool(missing)),
        }
        if self._ttl > 0 or self._path is not None:
            await asyncio.to_thread(self._store, list(fetched.values()), stats)
        found = {**cached, **shared, **fetched}
        return [found[p] for p in wanted if p in found]

    async def put(self, rows: Sequence[dict[str, Any]]) -> None:
        """Keep records that were just read from PubMed for something else."""
        if rows and self._ttl > 0:
            await asyncio.to_thread(self._store, rows, {})


def build_record_cache(settings: AppSettings, data_dir: str | Path) -> PublicRecordCache | None:
    """The server's shared record cache, or ``None`` when ``PUBMED_RECORD_CACHE`` is off."""
    if not settings.record_cache:
        return None
    path = Path(data_dir).expanduser() / "public" / "records.sqlite"
    try:
        return PublicRecordCache(path, ttl_seconds=settings.record_cache_ttl_hours * 3600)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Shared record cache unavailable (%s); using an in-memory cache", type(exc).__name__)
        return PublicRecordCache(None, ttl_seconds=settings.record_cache_ttl_hours * 3600)


__all__ = ["STAT_NAMES", "PublicRecordCache", "build_record_cache"]
