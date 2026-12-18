"""PubMed-only search filters and the notice for sources that cannot apply them.

Design:
    ``filters="age_group:aged,language:english"`` narrows a PubMed search with
    PubMed's own filter clauses. No other provider has an equivalent, so a
    non-PubMed source searches without them and must say so: a filter that is
    silently dropped makes a result set look narrower than it is.

Maintenance:
    Every source runner that receives filters it cannot apply reports
    :func:`unapplied_filters_warning` in its result metadata. Keep this the
    only place that words the notice.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable


def unapplied_filters_warning(source: str, filters: Iterable[str]) -> str | None:
    """The notice for PubMed-only filters ``source`` did not apply, or ``None``.

    Keys starting with ``_`` are internal runner options, never user filters.
    """
    keys = sorted({key for key in filters if not key.startswith("_")})
    if not keys:
        return None
    return f"{source} does not apply PubMed-only filter(s): {', '.join(keys)}"


__all__ = ["unapplied_filters_warning"]
