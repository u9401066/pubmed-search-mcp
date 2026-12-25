"""PubMed publication types: secondary literature, and filters by type.

Shared by the research chronicle (primary studies, stalled lines) and the
evidence ledger (primary/secondary split of gap-grid cells), so both count
the same papers as secondary, and by the citation tools' type filter. PubMed
also indexes books, whose rows :func:`book_label` tells apart.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping

#: Publication types that report, comment on or plan research rather than
#: adding primary data.
SECONDARY_PUBLICATION_TYPES: tuple[str, ...] = (
    "review",
    "systematic review",
    "meta-analysis",
    "network meta-analysis",
    "scoping review",
    "letter",
    "comment",
    "editorial",
    "news",
    "guideline",
    "practice guideline",
    "consensus statement",
    "clinical trial protocol",
    "bibliography",
)


def book_label(row: Mapping[str, Any]) -> str | None:
    """What a PubMed book record shows as its journal: ``book: GeneReviews`` for a chapter, ``book`` for a whole book.

    The row itself keeps the book title as ``journal``, which citations need
    and a reader who counts journals would take for one. ``None`` for an article.
    """
    if not row.get("book_accession"):
        return None
    title = row.get("journal")
    return f"book: {title}" if title and title != row.get("title") else "book"


#: Broader types PubMed's ``[pt]`` search counts a type under (MeSH 2026 category V, checked against
#: PubMed counts 2026-12-24). Types without a broader study type are not listed.
_BROADER_TYPES: dict[str, tuple[str, ...]] = {
    "systematic review": ("review",),
    "scoping review": ("review",),
    "meta-analysis": ("review",),
    # 2,392 of 10,411 network meta-analyses are not found by review[pt] (2026-12-25).
    "network meta-analysis": ("meta-analysis",),
    "guideline": ("review",),
    "practice guideline": ("guideline", "review"),
    "consensus statement": ("review",),
    "consensus development conference, nih": ("consensus statement", "review"),
    "clinical trial": ("clinical study",),
    "clinical trial protocol": ("clinical study",),
    "observational study": ("clinical study",),
    "controlled clinical trial": ("clinical trial", "clinical study"),
    "randomized controlled trial": ("controlled clinical trial", "clinical trial", "clinical study"),
    "equivalence trial": (
        "randomized controlled trial",
        "controlled clinical trial",
        "clinical trial",
        "clinical study",
    ),
    **dict.fromkeys(
        (
            "adaptive clinical trial",
            "clinical trial, phase i",
            "clinical trial, phase ii",
            "clinical trial, phase iii",
            "clinical trial, phase iv",
            "human challenge trials",
            "pragmatic clinical trial",
        ),
        ("clinical trial", "clinical study"),
    ),
    "randomized controlled trial, veterinary": ("clinical trial, veterinary", "clinical study"),
    "clinical trial, veterinary": ("clinical study",),
    "observational study, veterinary": ("clinical study",),
}


def count_publication_types(rows: Iterable[Iterable[str]]) -> tuple[Counter[str], dict[str, list[str]]]:
    """Records per type as PubMed's ``[pt]`` search counts them, and which narrower types each broad one holds.

    Only types some record is tagged with are counted. A record tagged
    "Network Meta-Analysis" alone also counts as a "Meta-Analysis".
    """
    tagged = [set(row) for row in rows]
    names = {name.casefold(): name for row in tagged for name in row}
    counts: Counter[str] = Counter()
    includes: dict[str, set[str]] = {}
    for row in tagged:
        broader = {
            (names[key], name) for name in row for key in _BROADER_TYPES.get(name.casefold(), ()) if key in names
        }
        counts.update(row | {broad for broad, _narrow in broader})
        for broad, narrow in broader:
            includes.setdefault(broad, set()).add(narrow)
    return counts, {broad: sorted(narrow) for broad, narrow in includes.items()}


#: Short names agents use for a type filter -> the PubMed publication type.
_TYPE_ALIASES = {
    "rct": "randomized controlled trial",
    "trial": "clinical trial",
    "meta": "meta-analysis",
    "meta analysis": "meta-analysis",
    "observational": "observational study",
    "case report": "case reports",
    "protocol": "clinical trial protocol",
}
_TYPE_TERM_RE = re.compile(r"[a-z][a-z0-9 ,.'-]{1,79}")


def publication_type_term(value: str) -> str:
    """Return the PubMed publication type for a short name or a type written in full.

    Raises:
        ValueError: *value* cannot be a publication type (quotes, brackets, operators).
    """
    term = " ".join(value.replace("_", " ").lower().split())
    term = _TYPE_ALIASES.get(term, term)
    if not _TYPE_TERM_RE.fullmatch(term):
        raise ValueError("publication_type must be a short name such as rct, or a PubMed publication type")
    return term


def publication_type_terms(value: str) -> tuple[str, ...]:
    """The types named by ``rct,meta``; ``Clinical Trial, Phase III`` (comma and space) is one type."""
    return tuple(dict.fromkeys(publication_type_term(part) for part in re.split(r",(?!\s)", value) if part.strip()))


def publication_type_filter(terms: Iterable[str]) -> str:
    """Return a PubMed clause matching any of the publication types *terms*."""
    return " OR ".join(f'"{term}"[pt]' for term in terms)


#: PubMed clause matching secondary literature.
SECONDARY_FILTER = publication_type_filter(SECONDARY_PUBLICATION_TYPES)


def _phrase_key(text: str) -> str:
    """Normalize a phrase PubMed reports (``'"letter"[pt]'`` -> ``letter``)."""
    phrase = text.strip().lower()
    if phrase.endswith("]") and "[" in phrase:
        phrase = phrase[: phrase.rindex("[")]
    return phrase.strip().strip('"').strip()


def filter_not_run(snapshot: Mapping[str, object], terms: Collection[str]) -> list[str]:
    """Return what ESearch says it dropped from a publication-type filter of *terms*.

    ESearch reports unrecognized or ignored phrases as data, not errors, so a
    count can come from a query that did not run as written: an ignored type
    term silently changes ``(query) AND (filter)``. Diagnostics about the rest
    of the query are not reported here.
    """
    errors = snapshot.get("provider_errors") or {}
    warnings = snapshot.get("provider_warnings") or {}
    if not isinstance(errors, dict) or not isinstance(warnings, dict):
        return []
    wanted = {term.lower() for term in terms}
    reported = [
        *(errors.get("phrases_not_found") or []),
        *(warnings.get("phrases_ignored") or []),
        *(warnings.get("quoted_phrases_not_found") or []),
    ]
    affected = [str(item) for item in reported if _phrase_key(str(item)) in wanted]
    affected += [f"field {item}" for item in errors.get("fields_not_found") or [] if _phrase_key(str(item)) == "pt"]
    return affected


__all__ = [
    "SECONDARY_FILTER",
    "SECONDARY_PUBLICATION_TYPES",
    "book_label",
    "count_publication_types",
    "filter_not_run",
    "publication_type_filter",
    "publication_type_term",
    "publication_type_terms",
]
