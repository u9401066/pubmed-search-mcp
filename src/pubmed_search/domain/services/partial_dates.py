"""Order dates of which only the year or the month is known.

A registry gives the month a trial started, and a citation the month, a span of
months, a season or only the year a paper appeared. A paper from the year its
trial started may be older than the trial: with a year alone nobody can say, so
the answer here is "unknown" and never a guess.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable

#: The first and the last month a date can mean, as ``(year, month)``.
Period = tuple[tuple[int, int], tuple[int, int]]

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = rf"(?:{'|'.join(_MONTHS)})[a-z]*"
_SEASON = r"(?:spring|summer|fall|autumn|winter)"
_YEAR = r"(?P<year>(?:19|20)\d{2})"
_MONTHS_GIVEN = rf"(?P<first>{_MONTH})(?:\s?[-/]\s?(?P<last>{_MONTH}))?\b"
#: The issue in a citation as NLM writes it: "... BMJ Open. 2021 Dec 1;11(12):e056091."
_ISSUE = re.compile(rf"\.\s+{_YEAR}(?:\s+{_MONTHS_GIVEN}|\s+{_SEASON}\b|(?=[;:.-]))", re.IGNORECASE)
_EPUB = re.compile(rf"\bEpub\s+{_YEAR}(?:\s+{_MONTHS_GIVEN})?", re.IGNORECASE)
#: What follows is the date of another publication.
_OTHER_PAPER = re.compile(r"\b(?:Erratum|Comment|Retraction|Update|Corrected and republished)\s+(?:in|from)\s*:")


def period(year: Any, month: Any = None, last_month: Any = None) -> Period | None:
    """The span of *year*, or of the month or months in it; ``None`` without a year.

    A month is a number or an English name, whole or cut short. Anything else, such as a season, leaves the year.
    """
    text = str(year or "")
    if not re.fullmatch(r"[0-9]{4}", text):
        return None
    first = _month_number(month)
    if first is None:
        return (int(text), 1), (int(text), len(_MONTHS))
    return (int(text), first), (int(text), max(first, _month_number(last_month) or first))


def _month_number(month: Any) -> int | None:
    text = str(month or "").strip().lower()
    if re.fullmatch(r"[0-9]{1,2}", text):
        return int(text) if 1 <= int(text) <= len(_MONTHS) else None
    return _MONTHS.index(text[:3]) + 1 if text[:3] in _MONTHS else None


def iso_period(date: Any) -> Period | None:
    """The span of ``2012``, ``2012-11`` or ``2012-11-05``."""
    parts = str(date or "").split("-")
    return period(*parts[:2])


def cited_periods(citation: str) -> list[Period]:
    """When the cited paper appeared: its issue, and its electronic publication when the citation has one."""
    own = _OTHER_PAPER.split(citation)[0]
    found = [*list(_ISSUE.finditer(own))[-1:], *_EPUB.finditer(own)]
    spans = (period(match["year"], match["first"], match["last"]) for match in found)
    return [span for span in spans if span is not None]


def appeared_before(appeared: Iterable[Period | None], moment: Period | None) -> bool | None:
    """Whether the earliest of the dates of one paper is before the month of *moment*; ``None`` when nobody can say."""
    known = [span for span in appeared if span is not None]
    if moment is None or not known:
        return None
    if any(last < moment[0] for _first, last in known):
        return True
    # A year alone beside an exact date, as for journals without issues, adds nothing.
    return False if any(first >= moment[1] for first, _last in known) else None


__all__ = ["Period", "appeared_before", "cited_periods", "iso_period", "period"]
