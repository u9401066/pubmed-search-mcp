"""Stream NLM MeSH XML into vocabulary records.

Design:
    NLM publishes descriptors (``desc{year}``) and supplementary concept
    records (``supp{year}``) as large XML files, optionally gzip-compressed.
    Records are parsed one element at a time and reduced to exactly the
    fields the E-utilities ``db=mesh`` adapter exposes, so a local lookup and
    a network lookup feed the same :class:`MeshRecord` into the same exact
    matching rules.

Maintenance:
    Keep the reduction aligned with ``_mesh_record_from_summary`` in
    ``infrastructure/ncbi/strategy.py``: qualifier names use ``and`` for
    ``&``, publication types are descriptors whose trees are all ``V``, and
    supplementary concepts carry no tree numbers or qualifiers.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import dataclass
from typing import IO, TYPE_CHECKING, Literal, cast

from defusedxml.ElementTree import iterparse

from pubmed_search.application.search.mesh_lookup import introduced_year
from pubmed_search.domain.services.mesh_phrase_matching import MeshRecord, RecordType

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path
    from xml.etree.ElementTree import Element

SourceKind = Literal["descriptor", "supplementary"]
SOURCE_RECORD_TYPES: dict[SourceKind, tuple[RecordType, ...]] = {
    "descriptor": ("descriptor", "publication_type"),
    "supplementary": ("supplementary_concept",),
}
_RECORD_TAGS: dict[SourceKind, tuple[str, str, str]] = {
    "descriptor": ("DescriptorRecord", "DescriptorUI", "DescriptorName/String"),
    "supplementary": ("SupplementalRecord", "SupplementalRecordUI", "SupplementalRecordName/String"),
}


class MeshSourceError(ValueError):
    """A MeSH source file is not the expected well-formed NLM XML."""


@dataclass(frozen=True)
class VocabularyRecord:
    """One descriptor or supplementary concept as stored locally."""

    ui: str
    record_type: RecordType
    preferred: str
    entry_terms: tuple[str, ...]
    tree_numbers: tuple[str, ...] = ()
    allowed_qualifiers: tuple[str, ...] = ()
    last_updated: str | None = None
    year_introduced: str | None = None
    previous_indexing: tuple[str, ...] = ()
    mapped_to: tuple[str, ...] = ()
    pharmacological_actions: tuple[str, ...] = ()

    @property
    def terms(self) -> tuple[str, ...]:
        return (self.preferred, *self.entry_terms)

    def content_hash(self) -> str:
        """Stable digest of every stored field; equal digests mean an unchanged record."""
        payload = json.dumps(
            [
                self.ui,
                self.record_type,
                self.preferred,
                list(self.entry_terms),
                list(self.tree_numbers),
                list(self.allowed_qualifiers),
                self.last_updated,
                self.year_introduced,
                list(self.previous_indexing),
                list(self.mapped_to),
                list(self.pharmacological_actions),
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode()).hexdigest()

    def to_mesh_record(self) -> MeshRecord:
        return MeshRecord(
            uid=self.ui,
            preferred=self.preferred,
            entry_terms=self.entry_terms,
            tree_numbers=self.tree_numbers,
            record_type=self.record_type,
            allowed_qualifiers=self.allowed_qualifiers,
            mesh_ui=self.ui,
        )


def _text(element: Element | None) -> str:
    return " ".join((element.text or "").split()) if element is not None else ""


def _date(record: Element) -> str | None:
    for tag in ("LastUpdated", "DateRevised", "DateCreated"):
        node = record.find(tag)
        if node is not None:
            parts = [_text(node.find(name)) for name in ("Year", "Month", "Day")]
            if all(part.isdigit() for part in parts):
                return f"{parts[0]}-{parts[1]:0>2}-{parts[2]:0>2}"
    return None


def _qualifier_name(name: str) -> str:
    # E-utilities DS_Subheading writes "prevention and control" for "prevention & control".
    return " ".join(name.replace("&", " and ").split())


def _referred_headings(record: Element, path: str) -> tuple[str, ...]:
    """The headings that the entries at *path* name, with a subheading where one belongs to it."""
    names = []
    for entry in record.iterfind(path):
        name = _text(entry.find(".//DescriptorName/String"))
        qualifier = _qualifier_name(_text(entry.find(".//QualifierName/String")))
        names.append(f"{name}/{qualifier}" if qualifier else name)
    return tuple(dict.fromkeys(filter(None, names)))


def _reduce(record: Element, kind: SourceKind) -> VocabularyRecord:
    _record_tag, ui_path, name_path = _RECORD_TAGS[kind]
    ui = _text(record.find(ui_path))
    preferred = _text(record.find(name_path))
    if not ui or not preferred or ui[0] not in "DC" or not ui[1:].isdigit():
        raise MeshSourceError("MeSH record without a valid unique ID or name")
    terms = [_text(term) for term in record.iterfind("ConceptList/Concept/TermList/Term/String")]
    entry_terms = tuple(dict.fromkeys(term for term in terms if term and term != preferred))
    previous = tuple(
        _qualifier_name(_text(node)) for node in record.iterfind("PreviousIndexingList/PreviousIndexing") if _text(node)
    )
    actions = _referred_headings(record, "PharmacologicalActionList/PharmacologicalAction")
    if kind == "supplementary":
        return VocabularyRecord(
            ui=ui,
            record_type="supplementary_concept",
            preferred=preferred,
            entry_terms=entry_terms,
            last_updated=_date(record),
            previous_indexing=previous,
            mapped_to=_referred_headings(record, "HeadingMappedToList/HeadingMappedTo"),
            pharmacological_actions=actions,
        )
    trees = tuple(_text(node) for node in record.iterfind("TreeNumberList/TreeNumber") if _text(node))
    qualifiers = tuple(
        dict.fromkeys(
            _qualifier_name(_text(node))
            for node in record.iterfind(
                "AllowableQualifiersList/AllowableQualifier/QualifierReferredTo/QualifierName/String"
            )
            if _text(node)
        )
    )
    record_type: RecordType = (
        "publication_type" if trees and all(tree.startswith("V") for tree in trees) else "descriptor"
    )
    return VocabularyRecord(
        ui=ui,
        record_type=record_type,
        preferred=preferred,
        entry_terms=entry_terms,
        tree_numbers=trees,
        allowed_qualifiers=qualifiers if record_type == "descriptor" else (),
        last_updated=_date(record),
        # DateIntroduced has 1966 or 1960 for the oldest headings and the first year for renamed ones; NCBI's
        # MeSH database takes the year from the history note too.
        year_introduced=introduced_year(_text(record.find("HistoryNote"))),
        previous_indexing=previous,
        pharmacological_actions=actions,
    )


def _open_source(path: Path) -> IO[bytes]:
    with path.open("rb") as probe:
        magic = probe.read(2)
    if magic == b"\x1f\x8b":
        return cast("IO[bytes]", gzip.open(path, "rb"))
    return path.open("rb")


def iter_records(path: Path, kind: SourceKind) -> Iterator[VocabularyRecord]:
    """Yield every record of one NLM MeSH XML file, plain or gzip-compressed.

    Memory stays bounded: each record element is cleared after reduction.
    A truncated gzip stream or malformed XML raises instead of yielding a
    partial vocabulary.
    """
    record_tag = _RECORD_TAGS[kind][0]
    root_tag = "DescriptorRecordSet" if kind == "descriptor" else "SupplementalRecordSet"
    root: Element | None = None
    try:
        with _open_source(path) as stream:
            for event, element in iterparse(stream, events=("start", "end")):
                if event == "start":
                    if root is None:
                        if element.tag != root_tag:
                            raise MeshSourceError(f"Expected <{root_tag}>, found <{element.tag}>")
                        root = element
                    continue
                if element.tag == record_tag and root is not None:
                    yield _reduce(element, kind)
                    root.clear()  # drop finished records so memory stays flat
    except (OSError, EOFError) as exc:  # gzip CRC/length errors and truncated streams
        raise MeshSourceError(f"Unreadable MeSH source {path.name}: {type(exc).__name__}") from None
    except SyntaxError as exc:  # xml.etree ParseError
        raise MeshSourceError(f"Malformed MeSH XML in {path.name}") from exc
    if root is None:
        raise MeshSourceError(f"Empty MeSH source {path.name}")


__all__ = [
    "SOURCE_RECORD_TYPES",
    "MeshSourceError",
    "SourceKind",
    "VocabularyRecord",
    "iter_records",
]
