"""PubMed publication types that mark secondary literature.

Shared by the research chronicle (primary studies, stalled lines) and the
evidence ledger (primary/secondary split of gap-grid cells), so both count
the same papers as secondary.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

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


__all__ = ["SECONDARY_FILTER", "SECONDARY_PUBLICATION_TYPES", "filter_not_run", "publication_type_filter"]
