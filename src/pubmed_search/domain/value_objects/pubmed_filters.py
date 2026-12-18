"""PubMed-only search filters and the notice for sources that cannot apply them.

Design:
    ``filters="age_group:aged,language:english"`` narrows a PubMed search with
    PubMed's own filter clauses. :data:`PUBMED_SCOPE_FILTERS` is the one
    vocabulary of these filters: each key's canonical values, the PubMed
    clause each value adds, and the word diagnostics use for the key. The
    unified_search filter parser, the pipeline action contracts and the NCBI
    search client all read it.

    No other provider has an equivalent, so a non-PubMed source searches
    without them and must say so: a filter that is silently dropped makes a
    result set look narrower than it is.

Maintenance:
    Add or rename a filter value here only. The pipeline's typed contracts
    keep ``Literal`` aliases for static typing; a test keeps them equal to
    this table. Every source runner that receives filters it cannot apply
    reports :func:`unapplied_filters_warning` in its result metadata. Keep
    this the only place that words the notice.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


@dataclass(frozen=True, slots=True)
class PubMedScopeFilter:
    """One PubMed scope filter: its canonical values and the clause each adds."""

    key: str
    # The word diagnostics use: "unsupported {label} filter '{value}'".
    label: str
    clauses: Mapping[str, str]

    @property
    def values(self) -> frozenset[str]:
        return frozenset(self.clauses)


def _scope_filter(key: str, label: str, clauses: dict[str, str]) -> PubMedScopeFilter:
    return PubMedScopeFilter(key=key, label=label, clauses=MappingProxyType(clauses))


# Clauses follow PubMed Help (https://pubmed.ncbi.nlm.nih.gov/help/) and the
# Clinical Queries filters (Broad = sensitive, Narrow = specific).
PUBMED_SCOPE_FILTERS: Mapping[str, PubMedScopeFilter] = MappingProxyType(
    {
        scope.key: scope
        for scope in (
            _scope_filter(
                "age_group",
                "age",
                {
                    "newborn": '"Infant, Newborn"[MeSH]',  # 0-1 month
                    "infant": '"Infant"[MeSH]',  # 1-23 months
                    "preschool": '"Child, Preschool"[MeSH]',  # 2-5 years
                    "child": '"Child"[MeSH]',  # 6-12 years
                    "adolescent": '"Adolescent"[MeSH]',  # 13-18 years
                    "young_adult": '"Young Adult"[MeSH]',  # 19-24 years
                    "adult": '"Adult"[MeSH]',  # 19+ years (general)
                    "middle_aged": '"Middle Aged"[MeSH]',  # 45-64 years
                    "aged": '"Aged"[MeSH]',  # 65+ years
                    "aged_80": '"Aged, 80 and over"[MeSH]',  # 80+ years
                },
            ),
            _scope_filter("sex", "sex", {"male": '"Male"[MeSH]', "female": '"Female"[MeSH]'}),
            _scope_filter("species", "species", {"humans": '"Humans"[MeSH]', "animals": '"Animals"[MeSH]'}),
            _scope_filter(
                "language",
                "language",
                {
                    "english": "eng[la]",
                    "chinese": "chi[la]",
                    "japanese": "jpn[la]",
                    "german": "ger[la]",
                    "french": "fre[la]",
                    "spanish": "spa[la]",
                    "korean": "kor[la]",
                    "italian": "ita[la]",
                    "portuguese": "por[la]",
                    "russian": "rus[la]",
                },
            ),
            _scope_filter(
                "clinical_query",
                "clinical",
                {
                    "therapy": "(Therapy/Broad[filter])",
                    "therapy_narrow": "(Therapy/Narrow[filter])",
                    "diagnosis": "(Diagnosis/Broad[filter])",
                    "diagnosis_narrow": "(Diagnosis/Narrow[filter])",
                    "prognosis": "(Prognosis/Broad[filter])",
                    "prognosis_narrow": "(Prognosis/Narrow[filter])",
                    "etiology": "(Etiology/Broad[filter])",
                    "etiology_narrow": "(Etiology/Narrow[filter])",
                    "clinical_prediction": "(Clinical Prediction Guides/Broad[filter])",
                    "clinical_prediction_narrow": "(Clinical Prediction Guides/Narrow[filter])",
                },
            ),
        )
    }
)
PUBMED_SCOPE_FILTER_KEYS: tuple[str, ...] = tuple(PUBMED_SCOPE_FILTERS)


def unapplied_filters_warning(source: str, filters: Iterable[str]) -> str | None:
    """The notice for PubMed-only filters ``source`` did not apply, or ``None``.

    Keys starting with ``_`` are internal runner options, never user filters.
    """
    keys = sorted({key for key in filters if not key.startswith("_")})
    if not keys:
        return None
    return f"{source} does not apply PubMed-only filter(s): {', '.join(keys)}"


__all__ = [
    "PUBMED_SCOPE_FILTERS",
    "PUBMED_SCOPE_FILTER_KEYS",
    "PubMedScopeFilter",
    "unapplied_filters_warning",
]
