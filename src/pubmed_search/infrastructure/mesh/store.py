"""SQLite storage for one local MeSH production year.

Design:
    ``record`` holds one row per descriptor or supplementary concept with a
    content hash; ``term`` holds every preferred and entry term with its
    ``term_key`` (the normalization exact matching uses), so a phrase lookup
    is one indexed key probe followed by the same ``match_term`` check the
    network adapter applies. Builds are incremental: an update copies the
    previous file of the same production year and rewrites only records whose
    hash changed, so the diff (added/changed/removed UIs) is auditable.

Maintenance:
    Readers open files read-only and never see a partially written file:
    builders write a temporary file and the installation publishes it under
    a new name. Bump ``SCHEMA_VERSION`` on any table change; a reader rejects
    an unknown version and the installation then rebuilds. A version listed in
    ``_READABLE`` is still read, with the values it lacks unknown, until the
    next update; it is never the base of an incremental build, so no store
    has a column that is filled in part.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from pubmed_search.domain.services.mesh_phrase_matching import RecordType, term_key

from .records import SOURCE_RECORD_TYPES, SourceKind, VocabularyRecord, iter_records

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

SCHEMA_VERSION = 3
#: The values that came with each version after the first, and what stands in for the column of an earlier store.
_ADDED = {
    2: {"year_introduced": "NULL", "previous_indexing": "'[]'"},
    3: {"mapped_to": "'[]'", "pharmacological_actions": "'[]'"},
}
_READABLE = frozenset(map(str, range(1, SCHEMA_VERSION + 1)))
_BATCH = 2_000
_MAX_KEYS_PER_QUERY = 500

_SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE record(
    ui TEXT PRIMARY KEY,
    record_type TEXT NOT NULL,
    preferred TEXT NOT NULL,
    tree_numbers TEXT NOT NULL,
    qualifiers TEXT NOT NULL,
    last_updated TEXT,
    content_hash TEXT NOT NULL,
    year_introduced TEXT,
    previous_indexing TEXT NOT NULL,
    mapped_to TEXT NOT NULL,
    pharmacological_actions TEXT NOT NULL
);
CREATE TABLE term(
    ui TEXT NOT NULL,
    position INTEGER NOT NULL,
    text TEXT NOT NULL,
    key TEXT NOT NULL,
    PRIMARY KEY (ui, position)
) WITHOUT ROWID;
CREATE INDEX term_key ON term(key);
"""


class MeshStoreError(RuntimeError):
    """A local MeSH file is missing, of another schema, or unreadable."""


@dataclass
class BuildReport:
    """What one build or incremental update changed, per source kind."""

    production_year: int
    sources: list[str] = field(default_factory=list)
    added: int = 0
    changed: int = 0
    removed: int = 0
    unchanged: int = 0
    records: int = 0
    terms: int = 0
    incremental: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "production_year": self.production_year,
            "sources": list(self.sources),
            "added": self.added,
            "changed": self.changed,
            "removed": self.removed,
            "unchanged": self.unchanged,
            "records": self.records,
            "terms": self.terms,
            "incremental": self.incremental,
        }


def _record_row(record: VocabularyRecord, digest: str) -> tuple[str | None, ...]:
    return (
        record.ui,
        record.record_type,
        record.preferred,
        json.dumps(list(record.tree_numbers), ensure_ascii=False),
        json.dumps(list(record.allowed_qualifiers), ensure_ascii=False),
        record.last_updated,
        digest,
        record.year_introduced,
        json.dumps(list(record.previous_indexing), ensure_ascii=False),
        json.dumps(list(record.mapped_to), ensure_ascii=False),
        json.dumps(list(record.pharmacological_actions), ensure_ascii=False),
    )


def _term_rows(record: VocabularyRecord) -> list[tuple[str, int, str, str]]:
    rows = []
    for position, text in enumerate(record.terms):
        key = term_key(text)
        if key:
            rows.append((record.ui, position, text, key))
    return rows


def build_store(
    target: Path,
    *,
    production_year: int,
    sources: Mapping[SourceKind, Path],
    base: Path | None = None,
    source_metadata: Mapping[str, Any] | None = None,
) -> BuildReport:
    """Write a complete store to ``target`` from NLM source files.

    With ``base`` (a store of the same production year) only the source kinds
    given are re-read; their records are upserted by content hash and records
    absent from the new file are removed. Other kinds keep the base rows.
    ``target`` must not exist; the caller publishes it atomically.
    """
    if target.exists():
        raise FileExistsError(target)
    report = BuildReport(production_year=production_year, incremental=base is not None)
    if base is not None:
        base_meta = read_meta(base)
        if base_meta.get("production_year") != str(production_year):
            raise MeshStoreError("Incremental base belongs to another production year")
        if not has_current_schema(base_meta):
            raise MeshStoreError("Incremental base has an earlier schema version")
        shutil.copyfile(base, target)
    db = sqlite3.connect(target)
    try:
        if base is None:
            db.executescript(_SCHEMA)
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        for kind, path in sources.items():
            report.sources.append(kind)
            _apply_source(db, kind, path, report)
        report.records = int(db.execute("SELECT COUNT(*) FROM record").fetchone()[0])
        report.terms = int(db.execute("SELECT COUNT(*) FROM term").fetchone()[0])
        counts = dict(db.execute("SELECT record_type, COUNT(*) FROM record GROUP BY record_type").fetchall())
        previous_sources = json.loads(_meta_value(db, "sources") or "{}") if base is not None else {}
        meta = {
            "schema_version": str(SCHEMA_VERSION),
            "production_year": str(production_year),
            "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "record_counts": json.dumps(counts, sort_keys=True),
            "sources": json.dumps({**previous_sources, **dict(source_metadata or {})}, sort_keys=True),
            "last_build": json.dumps(report.to_dict(), sort_keys=True),
        }
        db.executemany("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", meta.items())
        db.commit()
        _require_integrity(db)
    except BaseException:
        db.close()
        target.unlink(missing_ok=True)
        raise
    db.close()
    return report


def _require_integrity(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise MeshStoreError("Built MeSH store failed SQLite integrity_check")


def _meta_value(db: sqlite3.Connection, key: str) -> str | None:
    row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return str(row[0]) if row else None


def _apply_source(db: sqlite3.Connection, kind: SourceKind, path: Path, report: BuildReport) -> None:
    record_types = SOURCE_RECORD_TYPES[kind]
    placeholders = ",".join("?" for _ in record_types)
    existing: dict[str, str] = dict(
        db.execute(f"SELECT ui, content_hash FROM record WHERE record_type IN ({placeholders})", record_types)  # noqa: S608  # nosec B608 - bound placeholders only
    )
    seen: set[str] = set()
    upserts: list[VocabularyRecord] = []
    digests: list[str] = []

    def flush() -> None:
        if not upserts:
            return
        uis = [(record.ui,) for record in upserts]
        db.executemany("DELETE FROM term WHERE ui = ?", uis)
        db.executemany(
            "INSERT OR REPLACE INTO record VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [_record_row(record, digest) for record, digest in zip(upserts, digests, strict=True)],
        )
        db.executemany("INSERT INTO term VALUES(?, ?, ?, ?)", [row for record in upserts for row in _term_rows(record)])
        upserts.clear()
        digests.clear()

    for record in iter_records(path, kind):
        if record.ui in seen:
            raise MeshStoreError(f"Duplicate MeSH record {record.ui} in {path.name}")
        seen.add(record.ui)
        digest = record.content_hash()
        previous = existing.get(record.ui)
        if previous == digest:
            report.unchanged += 1
            continue
        if previous is None:
            report.added += 1
        else:
            report.changed += 1
        upserts.append(record)
        digests.append(digest)
        if len(upserts) >= _BATCH:
            flush()
    flush()
    if not seen:
        raise MeshStoreError(f"MeSH source {path.name} contained no records")
    removed = [(ui,) for ui in existing.keys() - seen]
    db.executemany("DELETE FROM term WHERE ui = ?", removed)
    db.executemany("DELETE FROM record WHERE ui = ?", removed)
    report.removed += len(removed)


def has_current_schema(meta: Mapping[str, str]) -> bool:
    """Whether a store holds every value this version writes; an earlier one is read without some."""
    return meta.get("schema_version") == str(SCHEMA_VERSION)


def lacking_values(meta: Mapping[str, str]) -> tuple[str, ...]:
    """What a store of an earlier schema has for no record, by the names of :class:`VocabularyRecord`."""
    own = int(meta.get("schema_version") or SCHEMA_VERSION)
    return tuple(name for version, names in _ADDED.items() if version > own for name in names)


def read_meta(path: Path) -> dict[str, str]:
    """Metadata of a store file; raises :class:`MeshStoreError` when unusable."""
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise MeshStoreError(f"Cannot open MeSH store: {type(exc).__name__}") from None
    try:
        rows = db.execute("SELECT key, value FROM meta").fetchall()
    except sqlite3.Error as exc:
        raise MeshStoreError(f"Unreadable MeSH store: {type(exc).__name__}") from None
    finally:
        db.close()
    meta = {str(key): str(value) for key, value in rows}
    if meta.get("schema_version") not in _READABLE:
        raise MeshStoreError("MeSH store has another schema version")
    return meta


class MeshStoreReader:
    """Thread-safe read-only lookups against one store file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.meta = read_meta(path)
        self.lacks = lacking_values(self.meta)
        self._db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        self._lock = threading.Lock()
        self._tree: tuple[dict[str, str], dict[str, list[str]]] | None = None

    @property
    def production_year(self) -> int:
        return int(self.meta["production_year"])

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def records_for_keys(self, keys: Iterable[str]) -> dict[str, list[VocabularyRecord]]:
        """Records holding any term whose ``term_key`` equals one of ``keys``."""
        wanted = list(dict.fromkeys(key for key in keys if key))
        uis_by_key: dict[str, list[str]] = {key: [] for key in wanted}
        with self._lock:
            for offset in range(0, len(wanted), _MAX_KEYS_PER_QUERY):
                batch = wanted[offset : offset + _MAX_KEYS_PER_QUERY]
                placeholders = ",".join("?" for _ in batch)
                for key, ui in self._db.execute(
                    f"SELECT DISTINCT key, ui FROM term WHERE key IN ({placeholders})",  # noqa: S608  # nosec B608 - bound placeholders only
                    batch,
                ):
                    uis_by_key[key].append(ui)
            records = self._load({ui for uis in uis_by_key.values() for ui in uis})
        return {key: [records[ui] for ui in sorted(uis) if ui in records] for key, uis in uis_by_key.items()}

    def tree(self) -> tuple[dict[str, str], dict[str, list[str]]]:
        """Heading by tree number, and the tree numbers directly below each one."""
        with self._lock:
            if self._tree is None:
                headings: dict[str, str] = {}
                below: dict[str, list[str]] = {}
                for preferred, trees in self._db.execute(
                    "SELECT preferred, tree_numbers FROM record WHERE tree_numbers != '[]'"
                ):
                    for number in json.loads(trees):
                        headings[number] = preferred
                        below.setdefault(number.rpartition(".")[0], []).append(number)
                self._tree = headings, below
            return self._tree

    def records_with(self, fragments: Sequence[str], *, whole: bool = False) -> list[VocabularyRecord]:
        """Records with a term that contains every one of *fragments*, whatever the case and order.

        With *whole* a fragment has to stand between characters that are neither letters a-z nor digits.
        """
        if not fragments:
            return []
        condition = "' ' || lower(text) || ' ' GLOB ?" if whole else "instr(lower(text), ?)"
        clause = " AND ".join(condition for _ in fragments)
        wanted = [f"*[^a-z0-9]{fragment.lower()}[^a-z0-9]*" if whole else fragment.lower() for fragment in fragments]
        with self._lock:
            uis = self._db.execute(
                f"SELECT DISTINCT ui FROM term WHERE {clause}",  # noqa: S608  # nosec B608 - bound placeholders only
                wanted,
            ).fetchall()
            return list(self._load({ui for (ui,) in uis}).values())

    def record(self, ui: str) -> VocabularyRecord | None:
        with self._lock:
            return self._load({ui}).get(ui)

    def _load(self, uis: set[str]) -> dict[str, VocabularyRecord]:
        found: dict[str, VocabularyRecord] = {}
        added = ", ".join(
            stand_in if name in self.lacks else name for names in _ADDED.values() for name, stand_in in names.items()
        )
        ordered = sorted(uis)
        for offset in range(0, len(ordered), _MAX_KEYS_PER_QUERY):
            batch = ordered[offset : offset + _MAX_KEYS_PER_QUERY]
            placeholders = ",".join("?" for _ in batch)
            terms: dict[str, list[str]] = {}
            for ui, text in self._db.execute(
                f"SELECT ui, text FROM term WHERE ui IN ({placeholders}) ORDER BY ui, position",  # noqa: S608  # nosec B608 - bound placeholders only
                batch,
            ):
                terms.setdefault(ui, []).append(text)
            for ui, record_type, preferred, trees, qualifiers, last_updated, introduced, *lists in self._db.execute(
                "SELECT ui, record_type, preferred, tree_numbers, qualifiers, last_updated, "  # noqa: S608  # nosec B608 - constant columns, bound placeholders
                f"{added} FROM record WHERE ui IN ({placeholders})",
                batch,
            ):
                previous, mapped_to, actions = (tuple(json.loads(value)) for value in lists)
                entry_terms = tuple(text for text in terms.get(ui, []) if text != preferred)
                found[ui] = VocabularyRecord(
                    ui=ui,
                    record_type=_record_type(record_type),
                    preferred=preferred,
                    entry_terms=entry_terms,
                    tree_numbers=tuple(json.loads(trees)),
                    allowed_qualifiers=tuple(json.loads(qualifiers)),
                    last_updated=last_updated,
                    year_introduced=introduced,
                    previous_indexing=previous,
                    mapped_to=mapped_to,
                    pharmacological_actions=actions,
                )
        return found


def _record_type(value: str) -> RecordType:
    if value == "descriptor":
        return "descriptor"
    if value == "publication_type":
        return "publication_type"
    if value == "supplementary_concept":
        return "supplementary_concept"
    raise MeshStoreError("Unknown MeSH record type in store")


__all__ = [
    "SCHEMA_VERSION",
    "BuildReport",
    "MeshStoreError",
    "MeshStoreReader",
    "build_store",
    "has_current_schema",
    "lacking_values",
    "read_meta",
]
