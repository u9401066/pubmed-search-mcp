"""SQLite storage for evidence ledgers: one file per tenant, one transaction per command.

Follows the screening-log and research-workspace pattern: ``BEGIN IMMEDIATE``
for every write so agents in several processes serialize on the file, and
append-only decision tables so a changed decision keeps its audit trail. The
business rules (what is open, in conflict or complete) live in
``application.evidence_ledger``; a :class:`LedgerUnit` gives that service one
consistent snapshot plus the writes of one command inside one transaction, so
two agents asking for work at the same time can never lease the same item.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator

_SCHEMA_VERSION = 2
_SCHEMA = (
    """CREATE TABLE ledgers (
        ledger_id TEXT PRIMARY KEY, question TEXT NOT NULL, reviews_per_record INTEGER NOT NULL,
        lease_seconds INTEGER NOT NULL, created_at TEXT NOT NULL, closed_at TEXT, close_status TEXT,
        close_note TEXT
    )""",
    """CREATE TABLE claims (
        ledger_id TEXT NOT NULL, claim_id TEXT NOT NULL, position INTEGER NOT NULL, text TEXT NOT NULL,
        population TEXT, intervention TEXT, comparator TEXT, outcome TEXT, created_at TEXT NOT NULL,
        PRIMARY KEY (ledger_id, claim_id)
    )""",
    """CREATE TABLE records (
        ledger_id TEXT NOT NULL, pmid TEXT NOT NULL, position INTEGER NOT NULL, found_by TEXT NOT NULL,
        metadata TEXT, added_at TEXT NOT NULL, PRIMARY KEY (ledger_id, pmid)
    )""",
    """CREATE TABLE searches (
        ledger_id TEXT NOT NULL, search_id TEXT NOT NULL, purpose TEXT NOT NULL, arm TEXT NOT NULL,
        query TEXT NOT NULL, total INTEGER, added INTEGER NOT NULL, retrieved INTEGER NOT NULL,
        searched_at TEXT NOT NULL, PRIMARY KEY (ledger_id, search_id)
    )""",
    """CREATE TABLE dispositions (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT, ledger_id TEXT NOT NULL, submission_id TEXT NOT NULL,
        pmid TEXT NOT NULL, decision TEXT NOT NULL, reason TEXT, agent TEXT NOT NULL, at TEXT NOT NULL,
        title_only INTEGER NOT NULL DEFAULT 0, UNIQUE (ledger_id, submission_id)
    )""",
    """CREATE TABLE findings (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT, ledger_id TEXT NOT NULL, submission_id TEXT NOT NULL,
        pmid TEXT NOT NULL, claim_id TEXT NOT NULL, direction TEXT NOT NULL, effect TEXT, quote TEXT,
        quote_field TEXT, verified INTEGER NOT NULL, agent TEXT NOT NULL, at TEXT NOT NULL,
        UNIQUE (ledger_id, submission_id)
    )""",
    """CREATE TABLE links (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT, ledger_id TEXT NOT NULL, report_pmid TEXT NOT NULL,
        study_pmid TEXT NOT NULL, agent TEXT NOT NULL, at TEXT NOT NULL
    )""",
    """CREATE TABLE adjudications (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT, ledger_id TEXT NOT NULL, conflict TEXT NOT NULL,
        resolution TEXT NOT NULL, note TEXT, agent TEXT NOT NULL, at TEXT NOT NULL
    )""",
    """CREATE TABLE leases (
        ledger_id TEXT NOT NULL, kind TEXT NOT NULL, item TEXT NOT NULL, agent TEXT NOT NULL,
        leased_at TEXT NOT NULL, expires_ts REAL NOT NULL, title_only INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (ledger_id, kind, item, agent)
    )""",
    "CREATE INDEX dispositions_by_ledger ON dispositions(ledger_id, pmid, sequence)",
    "CREATE INDEX findings_by_ledger ON findings(ledger_id, pmid, claim_id, sequence)",
)

#: Version 1 did not say whether a record was shown and judged by its title alone.
_MIGRATE_FROM_1 = tuple(
    f"ALTER TABLE {table} ADD COLUMN title_only INTEGER NOT NULL DEFAULT 0" for table in ("dispositions", "leases")
)


def _rows(cursor: sqlite3.Cursor) -> list[dict[str, Any]]:
    return [dict(row) for row in cursor.fetchall()]


class LedgerUnit:
    """One command's consistent view of a tenant's ledgers, and its writes."""

    def __init__(self, db: sqlite3.Connection, ledger_id: str | None) -> None:
        self._db = db
        self.ledger_id = ledger_id

    # -- reads ---------------------------------------------------------------

    def ledger(self) -> dict[str, Any] | None:
        row = self._db.execute("SELECT * FROM ledgers WHERE ledger_id=?", (self.ledger_id,)).fetchone()
        return dict(row) if row else None

    def list_ledgers(self, *, offset: int, limit: int) -> list[dict[str, Any]]:
        return _rows(
            self._db.execute(
                "SELECT l.*, (SELECT COUNT(*) FROM records r WHERE r.ledger_id=l.ledger_id) AS records "
                "FROM ledgers l ORDER BY created_at DESC, ledger_id LIMIT ? OFFSET ?",
                (limit, offset),
            )
        )

    def claims(self) -> list[dict[str, Any]]:
        return _rows(self._db.execute("SELECT * FROM claims WHERE ledger_id=? ORDER BY position", (self.ledger_id,)))

    def records(self) -> list[dict[str, Any]]:
        rows = _rows(self._db.execute("SELECT * FROM records WHERE ledger_id=? ORDER BY position", (self.ledger_id,)))
        for row in rows:
            row["found_by"] = json.loads(row["found_by"])
            row["metadata"] = json.loads(row["metadata"]) if row["metadata"] else None
        return rows

    def searches(self) -> list[dict[str, Any]]:
        return _rows(
            self._db.execute(
                "SELECT * FROM searches WHERE ledger_id=? ORDER BY searched_at, search_id", (self.ledger_id,)
            )
        )

    def dispositions(self) -> list[dict[str, Any]]:
        return _rows(
            self._db.execute("SELECT * FROM dispositions WHERE ledger_id=? ORDER BY sequence", (self.ledger_id,))
        )

    def findings(self) -> list[dict[str, Any]]:
        rows = _rows(self._db.execute("SELECT * FROM findings WHERE ledger_id=? ORDER BY sequence", (self.ledger_id,)))
        for row in rows:
            row["verified"] = bool(row["verified"])
        return rows

    def links(self) -> list[dict[str, Any]]:
        return _rows(self._db.execute("SELECT * FROM links WHERE ledger_id=? ORDER BY sequence", (self.ledger_id,)))

    def adjudications(self) -> list[dict[str, Any]]:
        return _rows(
            self._db.execute("SELECT * FROM adjudications WHERE ledger_id=? ORDER BY sequence", (self.ledger_id,))
        )

    def active_leases(self, now_ts: float) -> list[dict[str, Any]]:
        return _rows(
            self._db.execute(
                "SELECT * FROM leases WHERE ledger_id=? AND expires_ts > ? ORDER BY leased_at, rowid",
                (self.ledger_id, now_ts),
            )
        )

    def submission(self, table: str, submission_id: str) -> dict[str, Any] | None:
        if table not in {"dispositions", "findings"}:
            raise ValueError(table)
        row = self._db.execute(
            f"SELECT * FROM {table} WHERE ledger_id=? AND submission_id=?",  # noqa: S608  # nosec B608 - fixed table names
            (self.ledger_id, submission_id),
        ).fetchone()
        return dict(row) if row else None

    # -- writes --------------------------------------------------------------

    def insert_ledger(self, row: dict[str, Any]) -> None:
        self._db.execute(
            "INSERT INTO ledgers (ledger_id, question, reviews_per_record, lease_seconds, created_at) "
            "VALUES (:ledger_id, :question, :reviews_per_record, :lease_seconds, :created_at)",
            row,
        )

    def insert_claim(self, row: dict[str, Any]) -> None:
        self._db.execute(
            "INSERT INTO claims (ledger_id, claim_id, position, text, population, intervention, comparator, outcome, "
            "created_at) VALUES (:ledger_id, :claim_id, :position, :text, :population, :intervention, :comparator, "
            ":outcome, :created_at)",
            row,
        )

    def upsert_record(self, pmid: str, found_by: list[Any], at: str) -> bool:
        """Add a record, or merge how it was found; returns whether it is new."""
        existing = self._db.execute(
            "SELECT found_by FROM records WHERE ledger_id=? AND pmid=?", (self.ledger_id, pmid)
        ).fetchone()
        if existing is None:
            position = self._db.execute(
                "SELECT COALESCE(MAX(position), 0) + 1 FROM records WHERE ledger_id=?", (self.ledger_id,)
            ).fetchone()[0]
            self._db.execute(
                "INSERT INTO records (ledger_id, pmid, position, found_by, added_at) VALUES (?, ?, ?, ?, ?)",
                (self.ledger_id, pmid, position, json.dumps(found_by), at),
            )
            return True
        merged = json.loads(existing[0])
        merged += [entry for entry in found_by if entry not in merged]
        self._db.execute(
            "UPDATE records SET found_by=? WHERE ledger_id=? AND pmid=?", (json.dumps(merged), self.ledger_id, pmid)
        )
        return False

    def set_metadata(self, pmid: str, metadata: dict[str, Any]) -> None:
        self._db.execute(
            "UPDATE records SET metadata=? WHERE ledger_id=? AND pmid=?",
            (json.dumps(metadata, ensure_ascii=False), self.ledger_id, pmid),
        )

    def insert_search(self, row: dict[str, Any]) -> None:
        self._db.execute(
            "INSERT INTO searches (ledger_id, search_id, purpose, arm, query, total, added, retrieved, searched_at) "
            "VALUES (:ledger_id, :search_id, :purpose, :arm, :query, :total, :added, :retrieved, :searched_at) "
            "ON CONFLICT(ledger_id, search_id) DO UPDATE SET total=excluded.total, added=excluded.added, "
            "retrieved=excluded.retrieved, searched_at=excluded.searched_at",
            row,
        )

    def insert_disposition(self, row: dict[str, Any]) -> None:
        self._db.execute(
            "INSERT INTO dispositions (ledger_id, submission_id, pmid, decision, reason, agent, at, title_only) "
            "VALUES (:ledger_id, :submission_id, :pmid, :decision, :reason, :agent, :at, :title_only)",
            {**row, "title_only": int(bool(row.get("title_only")))},
        )

    def insert_finding(self, row: dict[str, Any]) -> None:
        self._db.execute(
            "INSERT INTO findings (ledger_id, submission_id, pmid, claim_id, direction, effect, quote, quote_field, "
            "verified, agent, at) VALUES (:ledger_id, :submission_id, :pmid, :claim_id, :direction, :effect, :quote, "
            ":quote_field, :verified, :agent, :at)",
            {**row, "verified": int(bool(row["verified"]))},
        )

    def insert_link(self, row: dict[str, Any]) -> None:
        self._db.execute(
            "INSERT INTO links (ledger_id, report_pmid, study_pmid, agent, at) "
            "VALUES (:ledger_id, :report_pmid, :study_pmid, :agent, :at)",
            row,
        )

    def insert_adjudication(self, row: dict[str, Any]) -> None:
        self._db.execute(
            "INSERT INTO adjudications (ledger_id, conflict, resolution, note, agent, at) "
            "VALUES (:ledger_id, :conflict, :resolution, :note, :agent, :at)",
            row,
        )

    def lease(self, kind: str, item: str, agent: str, leased_at: str, expires_ts: float) -> None:
        """Lease an item, or renew the lease; a new lease has shown the agent no abstract yet."""
        self._db.execute(
            "INSERT INTO leases (ledger_id, kind, item, agent, leased_at, expires_ts, title_only) "
            "VALUES (?, ?, ?, ?, ?, ?, 1) ON CONFLICT(ledger_id, kind, item, agent) DO UPDATE SET "
            "leased_at=excluded.leased_at, expires_ts=excluded.expires_ts",
            (self.ledger_id, kind, item, agent, leased_at, expires_ts),
        )

    def mark_abstract_shown(self, item: str, agent: str) -> None:
        self._db.execute(
            "UPDATE leases SET title_only=0 WHERE ledger_id=? AND kind='screen' AND item=? AND agent=?",
            (self.ledger_id, item, agent),
        )

    def leased_title_only(self, item: str, agent: str) -> bool | None:
        """Whether this agent's screening lease, expired or not, showed only the title; ``None`` without a lease."""
        row = self._db.execute(
            "SELECT title_only FROM leases WHERE ledger_id=? AND kind='screen' AND item=? AND agent=?",
            (self.ledger_id, item, agent),
        ).fetchone()
        return bool(row[0]) if row else None

    def release(self, kind: str, item: str, agent: str) -> None:
        self._db.execute(
            "DELETE FROM leases WHERE ledger_id=? AND kind=? AND item=? AND agent=?",
            (self.ledger_id, kind, item, agent),
        )

    def close(self, closed_at: str, status: str, note: str | None) -> None:
        self._db.execute(
            "UPDATE ledgers SET closed_at=?, close_status=?, close_note=? WHERE ledger_id=?",
            (closed_at, status, note, self.ledger_id),
        )
        self._db.execute("DELETE FROM leases WHERE ledger_id=?", (self.ledger_id,))


class SQLiteEvidenceLedgerStore:
    """A tenant's evidence ledgers in ``<tenant data dir>/evidence_ledgers.sqlite``."""

    def __init__(self, root: Path | str) -> None:
        self._path = Path(root) / "evidence_ledgers.sqlite"

    @property
    def path(self) -> Path:
        return self._path

    @contextmanager
    def unit(self, ledger_id: str | None, *, write: bool) -> Iterator[LedgerUnit]:
        """One transaction: ``BEGIN IMMEDIATE`` for writes, a consistent snapshot for reads."""
        if not write and not self._path.exists():
            # Reading a tenant that never wrote a ledger must not create its file.
            yield from self._empty_unit(ledger_id)
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self._path, timeout=30, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA journal_mode=WAL")
            if write:
                # The schema commits on its own, so a command refused inside the
                # first write never leaves a file without tables behind.
                self._ensure_schema(db)
            elif db.execute("PRAGMA user_version").fetchone()[0] == 0:
                # A file whose first write never committed holds no ledger yet.
                yield from self._empty_unit(ledger_id)
                return
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield LedgerUnit(db, ledger_id)
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    @staticmethod
    def _empty_unit(ledger_id: str | None) -> Iterator[LedgerUnit]:
        with closing(sqlite3.connect(":memory:")) as empty:
            empty.row_factory = sqlite3.Row
            for statement in _SCHEMA:
                empty.execute(statement)
            yield LedgerUnit(empty, ledger_id)

    @staticmethod
    def _ensure_schema(db: sqlite3.Connection) -> None:
        """Install the schema, or upgrade an older one, in its own committed transaction."""
        if db.execute("PRAGMA user_version").fetchone()[0] == _SCHEMA_VERSION:
            return
        with db:  # commits the schema, or rolls it back on any failure
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            statements = {0: _SCHEMA, 1: _MIGRATE_FROM_1}.get(version)
            if statements:
                for statement in statements:
                    db.execute(statement)
                db.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")
                version = _SCHEMA_VERSION
        if version != _SCHEMA_VERSION:
            msg = f"Unsupported evidence ledger schema version {version}"
            raise sqlite3.DatabaseError(msg)


__all__ = ["LedgerUnit", "SQLiteEvidenceLedgerStore"]
