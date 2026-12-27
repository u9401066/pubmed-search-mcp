"""Records that state a design PubMed has not tagged them with.

Publication types are added weeks to years after a record appears, so a filter
by type misses the newest trials and reviews; others carry another type only,
such as a meta-analysis typed "Systematic Review". This module finds them the
same way for a query and for a list of linked articles: PubMed first narrows
the set to records whose title or abstract uses a word of the design, and the
study-design rules then read those texts, whatever PubMed typed them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from pubmed_search.domain.services.study_design import text_states_design
from pubmed_search.domain.services.trial_report import beside_type
from pubmed_search.domain.value_objects.publication_types import publication_type_filter
from pubmed_search.shared.exceptions import PubMedSearchError

from .records import failure_reason, read_articles

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from .records import RecordSource

#: Untagged records read to say how many state the design; a larger set is counted, not read.
MAX_READ = 1_000

#: Publication type -> study-design keys that state it, and the words such a text cannot do without:
#: every spelling the study-design rules accept, one-word forms included.
_STATED: dict[str, tuple[frozenset[str], str]] = {
    "randomized controlled trial": (frozenset({"rct"}), "random*[tiab] OR RCT[tiab]"),
    "clinical trial": (
        frozenset({"rct", "non_randomized_trial", "quasi_randomized_trial"}),
        "random*[tiab] OR nonrandom*[tiab] OR quasirandom*[tiab] OR pseudorandom*[tiab] OR RCT[tiab]",
    ),
    "meta-analysis": (
        frozenset({"meta_analysis", "systematic_review_meta_analysis"}),
        "meta-analysis[tiab] OR meta-analyses[tiab] OR metaanaly*[tiab] OR metanaly*[tiab] OR meta-nalys*[tiab]",
    ),
    "systematic review": (
        frozenset({"systematic_review", "systematic_review_meta_analysis"}),
        "systematic*[tiab]",
    ),
}


def wording(terms: Iterable[str]) -> str:
    """PubMed clause for the words of the designs *terms*; empty when no text states them."""
    return " OR ".join(dict.fromkeys(_STATED[term][1] for term in terms if term in _STATED))


@dataclass(frozen=True)
class Untagged:
    """What reading the untagged records gave.

    Attributes:
        types: The ``type`` value by PMID of each record whose title or abstract states the design: what
            the text states, whatever other tag it carries, and beside a trial what else the paper says it is.
        candidates: Every record that uses a word of it, of which ``types`` names a part.
        unread: Of these, how many could not be read or were too many; ``None`` when PubMed
            could not be asked for them. Whether they state the design is unknown.
        reason: Why they were not read.
    """

    types: dict[str, str] = field(default_factory=dict)
    candidates: tuple[str, ...] = ()
    unread: int | None = 0
    reason: str = ""

    @property
    def pmids(self) -> tuple[str, ...]:
        return tuple(self.types)

    @property
    def failed(self) -> bool:
        """Whether a source failed, as opposed to a set too large to read."""
        return self.unread is None or bool(self.unread and self.candidates)


async def stating(source: RecordSource, pmids: Sequence[str], terms: Iterable[str]) -> Untagged:
    """Which of *pmids*, none tagged with *terms*, state one of these designs in title or abstract."""
    keys = frozenset(key for term in terms if term in _STATED for key in _STATED[term][0])
    reading = await read_articles(source, pmids)
    found = {}
    for pmid in pmids:
        row = reading.rows.get(pmid) or {}
        title, abstract = str(row.get("title") or ""), str(row.get("abstract") or "")
        design = text_states_design(
            keys, row.get("publication_types"), row.get("mesh_terms"), title=title, abstract=abstract
        )
        if design is not None:
            found[pmid] = beside_type(f"{design.key}?", design, title=title, abstract=abstract) or ""
    return Untagged(found, tuple(pmids), len(reading.failed), reading.reason)


async def untagged_hits(
    source: RecordSource,
    query: str,
    terms: Sequence[str],
    *,
    min_year: int | None = None,
    max_year: int | None = None,
    maximum: int = MAX_READ,
) -> Untagged:
    """The records *query* finds that state one of the designs *terms* without PubMed's tag."""
    try:
        snapshot = await source.esearch_snapshot(
            f"({query}) AND ({wording(terms)}) NOT ({publication_type_filter(terms)})",
            retmax=maximum,
            min_year=min_year,
            max_year=max_year,
            use_history=False,
        )
    except PubMedSearchError as exc:
        return Untagged(unread=None, reason=failure_reason(exc))
    if snapshot["count"] > maximum:
        return Untagged(unread=snapshot["count"], reason=f"more than {maximum:,}")
    return await stating(source, list(dict.fromkeys(snapshot["pmids"])), terms)


__all__ = ["MAX_READ", "Untagged", "stating", "untagged_hits", "wording"]
