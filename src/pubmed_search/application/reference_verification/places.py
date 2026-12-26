"""The place of an article in a cited text, read with the one that a record gives it.

:mod:`.locators` reads any place by its marks. Here the volume, the issue and the pages are known, so that no style is:
the marks between the numbers are free, their order is not. This module performs no I/O.
"""

from __future__ import annotations

import re
from functools import lru_cache
from itertools import islice
from typing import TYPE_CHECKING, NamedTuple

from .afterword import ADDENDUM_RE
from .locators import PAGE_RANGE, Locator, first_page_token, issue_key, last_page_token, page_parts, split_supplement

if TYPE_CHECKING:
    from collections.abc import Iterator

# What may stand in front of the volume, the issue and the pages of a known place.
_VOLUME_LABEL_RE = re.compile(r"[\W_]*(?:\b(?:vol(?:ume)?|v|bd|band|tom[eo]?|t)\b[\s.:]*)?$", re.IGNORECASE)
_ISSUE_LABEL_RE = re.compile(
    r"^[\W_]*(?:n\.?\s?º|(?:nos?|nr|n|issues?|iss|number|heft|h)\b)[\s.°]*(?=\w)", re.IGNORECASE
)
# ``vol. 2007, no. 2``, ``8,8`` and ``2007/2`` hold a volume in front of the issue.
_VOLUME_AND_MORE_RE = re.compile(
    r"\bvol|\d[^,]*(?:,|\b(?:n\.?\s?º|nos?|nr|n|issues?|iss|number)\b)|\b(?:1[89]|20)\d{2}\W+\d", re.IGNORECASE
)
_PAGE_LABEL_RE = re.compile(
    r"(?<!\w)(?:pp?|pages?|pgs?|s|art(?:icle)?\.?(?:\s*(?:no|number|id))?)[\s.:]*$", re.IGNORECASE
)
# An issue without pages behind it: ``29(1)``, ``29/1``, ``29, no. 1`` and ``vol. 29,1``. In ``29:1`` it is a page.
_MARKED_ISSUE_RE = re.compile(r"\s*[(\[/]|,(?=\S)|[\W_]*(?:[^\W\d_]{2}|[nh]\b)", re.IGNORECASE)
_FURTHER_PAGES_RE = re.compile(rf"\s*(?:[,;&+/.\s]|and\b)\s*(?P<pages>{PAGE_RANGE})(?!\w)")
# Without a volume such a number stands in its place: ``Drug Discov Today 9-10: 523``.
_BARE_NUMBER_RE = re.compile(r"[\s.,;:]*\d")
# ``6:ISCB Comm J-998``: a label that PubMed does not have as pages.
_LABEL_RE = re.compile(r"(?<!\w)[A-Z]{3}(?:[\w-]|[. ](?=\w))*")
_SENTENCE_RE = re.compile(r"(?<![^\W\d_])\.\s+(?=[^\W\d_])")
_LONG_NUMBER_RE = re.compile(r"e0*(?=\d{4})", re.IGNORECASE)
# In ``2007/2`` the issue follows a year.
_ANY_VOLUME_RE = re.compile(r"(?<![^\W_])[A-Za-z]{0,2}\d+[A-Za-z]?(?:(?:[-–]|(?<!\b(?:19|20)\d\d)/)\d+)?(?![^\W_])")
_ANY_PAGES_RE = re.compile(rf"(?<![^\W_]){PAGE_RANGE}(?![^\W_])(?!\s*[-–—]\s*[^\W_])")
_ISSUE_WINDOW = 60
_MAX_OCCURRENCES = 5


class MatchedPlace(NamedTuple):
    """A place, where the text goes on behind it, and what stands around its numbers that is no part of it."""

    locator: Locator
    end: int
    unread: str = ""


def match_place(
    text: str, volume: str, issue: str, pages: str, *, wrong: frozenset[str] = frozenset()
) -> MatchedPlace | None:
    """Read the place of a record in a text without a year.

    ``None`` when a number up to the pages is another one, or stands where the volume, the issue or the pages cannot
    stand: the marks between them are free, their order is not. A part that is not cited stays empty. The parts named
    in *wrong* may have any value, so that a place with one error is known by the others.
    """
    first = None
    for place in _places(text, volume.strip(), issue.strip(), pages, wrong):
        if not place.unread:
            return place
        first = first or place
    return None if wrong else first


def _places(text: str, volume: str, issue: str, pages: str, wrong: frozenset[str]) -> Iterator[MatchedPlace]:
    plain_volume, plain_issue = split_supplement(volume, issue)
    issues = None if "issue" in wrong else {issue_key(plain_issue), issue_key(issue)}
    pages_re = _ANY_PAGES_RE if "first_page" in wrong else _pages_re(pages, any_end="last_page" in wrong)
    for cited_volume in dict.fromkeys((volume, plain_volume) if wrong else (volume, plain_volume, "")):
        # ``312 ( Pt 1)``: the part of the volume is the issue.
        with_part = plain_issue if cited_volume != plain_volume and cited_volume else ""
        for start, end in _volumes(text, cited_volume, any_value="volume" in wrong):
            front = _VOLUME_LABEL_RE.sub("", text[:start])
            found_volume = text[start:end] if "volume" in wrong else plain_volume if cited_volume else ""
            for page in pages_re.finditer(text, end, end + _ISSUE_WINDOW + len(pages)) if pages else ():
                between = text[end : page.start()]
                cited_issue = _issue_between(between, issues)
                if cited_issue and "issue" in wrong and not plain_volume and _VOLUME_AND_MORE_RE.search(cited_issue):
                    # PubMed has no volume, but the text does: that is the part that differs, and no wrong issue.
                    continue
                if cited_issue is None or (plain_volume and not cited_volume and _BARE_NUMBER_RE.match(between)):
                    continue
                last, close = _last_page(text, page, pages)
                if "first_page" in wrong and not plain_volume and _pages_re(pages).search(text[page.end() : close]):
                    # ``2015, 9, CD011612``: the page follows, so that the year is none.
                    continue
                first = first_page_token(page[0] if "first_page" in wrong else pages) or pages
                rest = _going_on(text[close:])
                if rest and plain_volume and not cited_volume:
                    continue
                unread = " … ".join(part for part in (front, rest) if part)
                yield MatchedPlace(
                    Locator(found_volume, cited_issue or with_part, first, last), close + len(rest), unread
                )
            if wrong or not cited_volume:
                continue
            if not pages and (label := _LABEL_RE.search(text, end, end + _ISSUE_WINDOW)):
                cited_issue = _issue_between(text[end : label.start()], issues)
                if cited_issue is not None:
                    yield MatchedPlace(Locator(plain_volume, cited_issue or with_part, label[0]), label.end(), front)
            close = sentence.start() if (sentence := _SENTENCE_RE.search(text, end)) else len(text)
            cited_issue = _issue_between(text[end:close], issues)
            if cited_issue is not None and (not pages or not cited_issue or _MARKED_ISSUE_RE.match(text, end)):
                yield MatchedPlace(Locator(plain_volume, cited_issue or with_part), close, front)


def _volumes(text: str, volume: str, *, any_value: bool) -> Iterator[tuple[int, int]]:
    """Where a text may name a volume; its start for a place without one."""
    if any_value:
        yield from (match.span() for match in islice(_ANY_VOLUME_RE.finditer(text), _MAX_OCCURRENCES))
    elif volume:
        yield from (match.span() for match in islice(_volume_re(volume).finditer(text), _MAX_OCCURRENCES))
    else:
        yield 0, 0


def _last_page(text: str, page: re.Match[str], pages: str) -> tuple[str, int]:
    """The last page that is cited, and where the pages end: a further range has to be one of the record's."""
    last, close = last_page_token(page[0]), page.end()
    known = {(first, end) for _, first, end in page_parts(pages)}
    while further := _FURTHER_PAGES_RE.match(text, close):
        first = first_page_token(further["pages"])
        end = last_page_token(further["pages"]) or first
        repeated = first == first_page_token(page[0])
        if repeated or ((first, end) not in known and (not first.isdecimal() or end in {span[1] for span in known})):
            break
        last, close = end if end != first or first.isdecimal() else last, further.end()
    return last, close


def _going_on(text: str) -> str:
    """The rest of the sentence with the pages when it holds another number that is part of no known addition."""
    sentence = _SENTENCE_RE.search(text)
    rest = text[: sentence.start()] if sentence else text
    plain = rest.strip(" .,;:()[]")
    return rest if re.search(r"\d", plain) and not ADDENDUM_RE.match(plain) else ""


def _issue_between(text: str, issues: set[tuple[str, ...]] | None) -> str | None:
    """The issue in a text between volume and pages; ``""`` when it has none and ``None`` when it is another one."""
    cited = _ISSUE_LABEL_RE.sub("", _PAGE_LABEL_RE.sub("", text)).strip(" .,;:()[]/|–—-")
    # In ``1–1`` the first number is a page.
    if re.search(r"\d\s*[-–—]\s*$", text):
        return None
    if issues is None:
        return cited if re.fullmatch(r"[^\d()\[\]:;]*\d[^()\[\]:;]*", cited) else None
    key = issue_key(cited)
    return cited if not key or key in issues else None


@lru_cache(maxsize=1024)
def _volume_re(volume: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![^\W_]){_loosely(volume)}(?![^\W_])", re.IGNORECASE)


def _loosely(text: str) -> str:
    """A pattern for a text whatever stands between its words and numbers."""
    return r"[\W_]{0,3}".join(map(re.escape, re.findall(r"[^\W_]+", text)))


@lru_cache(maxsize=1024)
def _pages_re(pages: str, *, any_end: bool = False) -> re.Pattern[str]:
    """A pattern for the pages of a record: as they are, any of their parts, and its first page alone."""
    # Only a dash joins two pages: ``5243:55`` is a volume and a page.
    forms = [_loosely(pages) if re.search(r"[,;]", pages) else _loosely(pages).replace(r"\W_", r"^\w:,;")]
    for plain, _, _ in page_parts(pages):
        first, dash, _ = re.split(r"\s*([-–—])\s*", f"{plain}-", maxsplit=1)
        start = _LONG_NUMBER_RE.sub("e?0*", _loosely(first))
        if any_end:
            return re.compile(rf"(?<![^\W_]){start}\s*[-–—]+\s*[^\W_]+(?![^\W_])", re.IGNORECASE)
        if dash and (last := last_page_token(plain)):
            prefix, digits = re.match(r"(\D*)(.*)", last).groups()  # type: ignore[union-attr]
            ends = [digits[at:] for at in range(len(digits)) if last_page_token(f"{first}-{digits[at:]}") == last]
            forms.append(rf"{start}\s*[-–—]+\s*(?:{re.escape(prefix)})?(?:{'|'.join(map(re.escape, ends))})[A-Za-z]?")
        forms.append(start)
    known = "|".join(form for form in dict.fromkeys(forms) if form) or r"(?!)"
    return re.compile(rf"(?<![^\W_])(?:{known})(?:\s?passim\b)?(?![^\W_])(?!\s*[-–—]\s*[^\W_])", re.IGNORECASE)
