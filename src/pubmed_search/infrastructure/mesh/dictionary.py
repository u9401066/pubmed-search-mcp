"""Look MeSH terms up in the installed vocabulary, or in NCBI's MeSH database when there is none to use.

The choice follows the policy every MeSH consumer shares
(:class:`~.vocabulary.LocalMeshPolicy`). One call is answered by one source
from beginning to end, and says which one it was.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from pubmed_search.application.search.mesh_lookup import MeshEntry, MeshNeighbours, look_up_terms
from pubmed_search.domain.services.mesh_phrase_matching import (
    MIN_TRUNCATED_CHARS,
    MeshRecord,
    content_words,
    word_stem,
)

from .store import lacking_values
from .vocabulary import LocalMeshUnavailableError

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from pubmed_search.application.search.mesh_lookup import MeshSource
    from pubmed_search.shared.settings import AppSettings

    from .store import MeshStoreReader
    from .vocabulary import LocalMeshPolicy, LocalMeshVocabulary

#: Installs the vocabulary, or replaces one that cannot be used.
UPDATE = "pubmed-search-mcp-mesh update"
LOCAL_ONLY = (
    f"PUBMED_MESH_RESOLVER=local allows only the installed vocabulary, and none can be used; run {UPDATE}, "
    "or unset the variable to ask NCBI"
)
_WHY_NOT_LOCAL = {
    "local not_installed": f"no local vocabulary is installed: {UPDATE}",
    "local stale": f"the local vocabulary was not checked for updates lately: {UPDATE}",
    "mode=network": "PUBMED_MESH_RESOLVER=network",
}


class LocalMeshSource:
    """The installed vocabulary."""

    def __init__(self, vocabulary: LocalMeshVocabulary) -> None:
        self._vocabulary = vocabulary

    def _reader(self) -> MeshStoreReader:
        reader = self._vocabulary.installation.reader()
        if reader is None:
            raise LocalMeshUnavailableError("MeshNotInstalled")
        return reader

    async def lookup_mesh_records(self, phrases: Iterable[str]) -> dict[str, tuple[MeshRecord, ...]]:
        return self._vocabulary.lookup_sync(phrases)

    async def neighbours(self, records: Sequence[MeshRecord]) -> dict[str, MeshNeighbours]:
        reader = self._reader()
        headings, below = reader.tree()

        def around(record: MeshRecord) -> MeshNeighbours:
            above = (headings.get(number.rpartition(".")[0]) for number in record.tree_numbers)
            children = [number for own in record.tree_numbers for number in below.get(own, ())]
            every: list[str] = []
            step = children
            while step:
                every += step
                step = [number for one in step for number in below.get(one, ())]
            stored = reader.record(record.uid)

            def held(name: str) -> tuple[str, ...] | None:
                return None if stored is None or name in reader.lacks else getattr(stored, name)

            return MeshNeighbours(
                mesh_ui=record.mesh_ui,
                broader=tuple(dict.fromkeys(name for name in above if name)),
                narrower=tuple(sorted({headings[number] for number in children})),
                all_narrower=tuple(sorted({headings[number] for number in every})),
                year_introduced=stored.year_introduced if stored else None,
                previous_indexing=held("previous_indexing"),
                mapped_to=held("mapped_to"),
                pharmacological_actions=held("pharmacological_actions"),
            )

        return {record.uid: around(record) for record in records}

    async def records_with_words(self, phrase: str) -> tuple[list[MeshRecord], int]:
        words = content_words(phrase)
        whole = not any(len(word) >= MIN_TRUNCATED_CHARS for word in words)
        found = self._reader().records_with([word if whole else word_stem(word) for word in words], whole=whole)
        return [record.to_mesh_record() for record in found], 0


@dataclass(frozen=True)
class MeshAnswer:
    """One entry per term, and the vocabulary they come from.

    Attributes:
        lacks: The values of :class:`MeshNeighbours` that the source has for no heading.
        remedy: What to run to have them, where that is not in the name of the source.
    """

    entries: list[MeshEntry]
    source: str
    lacks: tuple[str, ...] = ()
    remedy: str = ""


class MeshDictionary:
    """Answer :func:`look_up_terms` from the source the policy chooses."""

    def __init__(self, *, policy: LocalMeshPolicy, network: MeshSource) -> None:
        self._policy = policy
        self._network = network

    async def look_up(self, terms: Sequence[str], *, candidates: int = 10) -> MeshAnswer:
        source, reason = self._policy.active_source()
        if source == "local":
            local = LocalMeshSource(self._policy.local)
            try:
                entries = await look_up_terms(local, terms, candidates=candidates)
            except Exception as exc:  # store read failure (sqlite3.Error, OSError, MeshStoreError)
                if self._policy.mode == "local":
                    if isinstance(exc, LocalMeshUnavailableError):
                        raise
                    raise LocalMeshUnavailableError(type(exc).__name__) from None
                self._policy.degrade(type(exc).__name__)
                source, reason = self._policy.active_source()
            else:
                version = self._policy.local.installation.current()
                year = f" {version.production_year}" if version else ""
                name = f"the installed MeSH{year} vocabulary"
                lacks = lacking_values(version.meta) if version else ()
                return MeshAnswer(entries, name, lacks, UPDATE if lacks else "")
        entries = await look_up_terms(self._network, terms, candidates=candidates)
        why = _WHY_NOT_LOCAL.get(reason, reason)
        if reason.startswith("local store failed") or (
            reason == "local not_installed" and self._policy.local.installation.unreadable()
        ):
            why = f"the installed vocabulary could not be read: {UPDATE}"
        return MeshAnswer(entries, f"NCBI's MeSH database ({why})", ("all_narrower",))


def get_mesh_dictionary(settings: AppSettings | None = None) -> MeshDictionary:
    """The dictionary over this process's MeSH installation, with NCBI behind it."""
    from pubmed_search.infrastructure.ncbi.mesh_database import NCBIMeshDatabase
    from pubmed_search.infrastructure.ncbi.strategy import SearchStrategyGenerator
    from pubmed_search.shared.settings import get_settings

    from .runtime import get_mesh_runtime

    settings = settings or get_settings()
    generator = SearchStrategyGenerator(email=settings.ncbi_email, api_key=settings.ncbi_api_key)
    network = NCBIMeshDatabase(generator, email=settings.ncbi_email, api_key=settings.ncbi_api_key)
    return MeshDictionary(policy=get_mesh_runtime(settings).policy, network=network)


__all__ = ["LOCAL_ONLY", "LocalMeshSource", "MeshAnswer", "MeshDictionary", "get_mesh_dictionary"]
