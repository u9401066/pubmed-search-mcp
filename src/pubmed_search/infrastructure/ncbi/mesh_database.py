"""NCBI's MeSH database as a :class:`~pubmed_search.application.search.mesh_lookup.MeshSource`.

Exact terms are answered by ``SearchStrategyGenerator.lookup_mesh_records``,
the lookup every MeSH consumer shares. The place of a heading in the tree, the
year it was introduced and the search for its words need the JSON form of
ESummary, which has the MeSH Unique ID of every record.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

from Bio import Entrez

from pubmed_search.application.search.mesh_lookup import MeshNeighbours, introduced_year
from pubmed_search.domain.services.mesh_phrase_matching import (
    MIN_TRUNCATED_CHARS,
    MeshRecord,
    content_words,
    word_stem,
)

from .base import (
    DEFAULT_ENTREZ_TOOL,
    execute_entrez_operation,
    raise_ncbi_infrastructure_error,
    run_entrez_callable,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from pubmed_search.domain.services.mesh_phrase_matching import RecordType

    from .strategy import SearchStrategyGenerator

#: Records of a word search that are read; the search says how many there are.
_MAX_WORD_RECORDS = 200
_SUMMARY_BATCH = 200


class NCBIMeshDatabase:
    """Look terms up in ``db=mesh``."""

    def __init__(self, generator: SearchStrategyGenerator, *, email: str, api_key: str | None = None) -> None:
        self._generator = generator
        self._email = email
        self._api_key = api_key

    async def lookup_mesh_records(self, phrases: Iterable[str]) -> dict[str, tuple[MeshRecord, ...]]:
        return await self._generator.lookup_mesh_records(phrases)

    async def neighbours(self, records: Sequence[MeshRecord]) -> dict[str, MeshNeighbours]:
        own = await self._summaries([record.uid for record in records])
        above = {uid: _parents(summary) for uid, summary in own.items()}
        below = {uid: _children(summary) for uid, summary in own.items()}
        mapped, actions = (
            {uid: [str(item) for item in summary.get(key) or ()] for uid, summary in own.items()}
            for key in ("ds_headingmappedtolist", "ds_papx")
        )
        related = await self._summaries(
            [uid for groups in (above, below, mapped, actions) for group in groups.values() for uid in group]
        )

        def names(uids: Iterable[str]) -> list[str]:
            return list(dict.fromkeys(name for uid in uids if (name := _preferred(related.get(uid)))))

        return {
            uid: MeshNeighbours(
                mesh_ui=summary.get("ds_meshui") or None,
                year_introduced=introduced_year(str(summary.get("ds_yearintroduced") or "")),
                broader=tuple(names(above[uid])),
                narrower=tuple(sorted(names(below[uid]))),
                previous_indexing=tuple(map(str, summary.get("ds_previousindexing") or ())),
                mapped_to=tuple(names(mapped[uid])),
                pharmacological_actions=tuple(names(actions[uid])),
            )
            for uid, summary in own.items()
        }

    async def records_with_words(self, phrase: str) -> tuple[list[MeshRecord], int]:
        words = content_words(phrase)
        long = [word for word in words if len(word) >= MIN_TRUNCATED_CHARS]
        clauses = [f"{word_stem(word)}*[WORD]" for word in long] or [f"{word}[WORD]" for word in words]
        if not clauses:
            return [], 0
        found = await self._read(
            Entrez.esearch, term=" AND ".join(dict.fromkeys(clauses)), retmax=_MAX_WORD_RECORDS, sort="relevance"
        )
        try:
            result = found["esearchresult"]
            count, uids = int(result.get("count", 0)), [str(uid) for uid in result.get("idlist", [])]
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise_ncbi_infrastructure_error("MeSH word search response", exc)
        summaries = await self._summaries(uids)
        records = [record for uid, summary in summaries.items() if (record := _record(uid, summary)) is not None]
        return records, count - len(uids)

    async def _summaries(self, uids: Iterable[str]) -> dict[str, dict[str, Any]]:
        wanted = [uid for uid in dict.fromkeys(uids) if uid.isdecimal()]
        found: dict[str, dict[str, Any]] = {}
        for start in range(0, len(wanted), _SUMMARY_BATCH):
            batch = wanted[start : start + _SUMMARY_BATCH]
            reply = await self._read(Entrez.esummary, id=",".join(batch))
            try:
                found.update({uid: reply["result"][uid] for uid in batch})
                unread = [uid for uid in batch if "ds_meshterms" not in found[uid]]
            except (KeyError, TypeError) as exc:
                raise_ncbi_infrastructure_error("MeSH summary response", exc)
            if unread:
                raise_ncbi_infrastructure_error("MeSH summary response", ValueError("MeSH records without a summary"))
        return found

    async def _read(self, operation: Any, **parameters: Any) -> Any:
        async def request() -> Any:
            handle = await asyncio.to_thread(
                run_entrez_callable,
                Entrez,
                operation,
                db="mesh",
                retmode="json",
                email=self._email,
                api_key=self._api_key,
                tool=DEFAULT_ENTREZ_TOOL,
                **parameters,
            )
            try:
                return json.loads(await asyncio.to_thread(handle.read))
            finally:
                handle.close()

        try:
            return await execute_entrez_operation(
                request, api_key=self._api_key, service_name="ncbi-mesh-database", timeout=45.0
            )
        except Exception as exc:
            raise_ncbi_infrastructure_error("mesh_database", exc)


def _parents(summary: dict[str, Any]) -> list[str]:
    """Above the top of a tree stands only a category, such as Diseases, which is no heading."""
    return [str(link["parent"]) for link in summary.get("ds_idxlinks", []) if "." in str(link.get("treenum"))]


def _children(summary: dict[str, Any]) -> list[str]:
    return [str(uid) for link in summary.get("ds_idxlinks", []) for uid in link.get("children", [])]


def _preferred(summary: dict[str, Any] | None) -> str | None:
    names = (summary or {}).get("ds_meshterms") or [None]
    return names[0]


def _record(uid: str, summary: dict[str, Any]) -> MeshRecord | None:
    kinds: dict[str, RecordType] = {"descriptor": "descriptor", "supplemental-record": "supplementary_concept"}
    record_type = kinds.get(str(summary.get("ds_recordtype")))
    names = [str(name) for name in summary["ds_meshterms"]]
    if record_type is None or not names:
        return None
    trees = tuple(str(link["treenum"]) for link in summary.get("ds_idxlinks", []) if link.get("treenum"))
    if record_type == "descriptor" and trees and all(tree.startswith("V") for tree in trees):
        record_type = "publication_type"
    return MeshRecord(
        uid=uid,
        preferred=names[0],
        entry_terms=tuple(names[1:]),
        tree_numbers=tuple(tree for tree in trees if not tree.startswith("@")),
        record_type=record_type,
        mesh_ui=summary.get("ds_meshui") or None,
    )


__all__ = ["NCBIMeshDatabase"]
