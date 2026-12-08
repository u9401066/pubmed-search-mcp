"""SQLite tenant event log (``<tenant data dir>/events.sqlite``).

Implements :class:`pubmed_search.application.event_log.EventLog` with the
journal pattern of the other tenant stores: WAL, one transaction per call,
``BEGIN IMMEDIATE`` for writes so several processes can append safely. The
sequence is SQLite's ``AUTOINCREMENT`` rowid, which never reuses a number.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from pubmed_search.application.event_log import DEFAULT_READ_LIMIT, EventLogError
from pubmed_search.domain.value_objects.domain_events import DomainEvent, RecordedEvent

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

_SCHEMA_VERSION = 1

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS events (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        recorded_at TEXT NOT NULL,
        type TEXT NOT NULL,
        subject TEXT NOT NULL,
        producer TEXT NOT NULL,
        data TEXT NOT NULL,
        dedupe_key TEXT UNIQUE
    )""",
    "CREATE INDEX IF NOT EXISTS events_subject ON events (subject, sequence)",
    "CREATE INDEX IF NOT EXISTS events_type ON events (type, sequence)",
)


#: One static query; ``json_each`` expands the optional type and subject filters.
_READ_QUERY = (
    "SELECT sequence, recorded_at, type, subject, producer, data FROM events "
    "WHERE sequence > ? "
    "AND (? IS NULL OR type IN (SELECT value FROM json_each(?))) "
    "AND (? IS NULL OR subject IN (SELECT value FROM json_each(?))) "
    "ORDER BY sequence LIMIT ?"
)


class SQLiteEventLog:
    """A tenant's domain events in ``<root>/events.sqlite``."""

    def __init__(self, root: Path | str) -> None:
        self._path = Path(root) / "events.sqlite"

    @property
    def path(self) -> Path:
        """Return the database file path."""
        return self._path

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self._path, timeout=30, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        return db

    @staticmethod
    def _ensure_schema(db: sqlite3.Connection) -> None:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == _SCHEMA_VERSION:
            return
        if version != 0:
            msg = f"Unsupported event log schema version {version}"
            raise sqlite3.DatabaseError(msg)
        for statement in _SCHEMA:
            db.execute(statement)
        db.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")

    def append(self, events: Sequence[DomainEvent]) -> list[RecordedEvent]:
        """Record *events* in order; an already-recorded ``dedupe_key`` is skipped."""
        if not events:
            return []
        recorded_at = datetime.now(tz=timezone.utc).isoformat()
        recorded: list[RecordedEvent] = []
        try:
            with closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    self._ensure_schema(db)
                    for event in events:
                        cursor = db.execute(
                            "INSERT OR IGNORE INTO events (recorded_at, type, subject, producer, data, dedupe_key) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (
                                recorded_at,
                                event.type,
                                event.subject,
                                event.producer,
                                json.dumps(event.data, ensure_ascii=False, sort_keys=True),
                                event.dedupe_key,
                            ),
                        )
                        if cursor.rowcount and cursor.lastrowid is not None:
                            recorded.append(RecordedEvent(int(cursor.lastrowid), recorded_at, event))
                except BaseException:
                    db.execute("ROLLBACK")
                    raise
                db.execute("COMMIT")
        except (OSError, sqlite3.Error) as exc:
            raise EventLogError(f"Could not append to {self._path.name}: {type(exc).__name__}") from exc
        return recorded

    def read(
        self,
        *,
        after: int = 0,
        types: Collection[str] | None = None,
        subjects: Collection[str] | None = None,
        limit: int = DEFAULT_READ_LIMIT,
    ) -> list[RecordedEvent]:
        """Return events after sequence *after*, oldest first, optionally filtered."""
        if not self._path.exists() or limit <= 0:
            return []
        type_filter = None if types is None else json.dumps(list(types))
        subject_filter = None if subjects is None else json.dumps(list(subjects))
        if type_filter == "[]" or subject_filter == "[]":
            return []
        params = (int(after), type_filter, type_filter, subject_filter, subject_filter, int(limit))
        try:
            with closing(sqlite3.connect(self._path, timeout=30)) as db:
                if db.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA_VERSION:
                    return []
                rows = db.execute(_READ_QUERY, params).fetchall()
        except (OSError, sqlite3.Error) as exc:
            raise EventLogError(f"Could not read {self._path.name}: {type(exc).__name__}") from exc
        return [
            RecordedEvent(
                sequence=int(sequence),
                recorded_at=str(recorded_at),
                event=DomainEvent(type=str(kind), subject=str(subject), producer=str(producer), data=json.loads(data)),
            )
            for sequence, recorded_at, kind, subject, producer, data in rows
        ]


__all__ = ["SQLiteEventLog"]
