"""Dividing a pasted text into its references.

Two mistakes are possible and only one of them is harmless. A reference cut in
two gives a line that cannot be read, which everybody sees. Two references
taken for one hide the second behind the verdict of the first. So nothing but
an addition (:mod:`.afterword`) joins an entry that is complete already,
whatever the numbers say, and an entry in which a second work can still be seen
is reported (:func:`holds_several_works`).

This module performs no I/O.
"""

from __future__ import annotations

import re
from itertools import pairwise
from typing import TYPE_CHECKING, NamedTuple

from .afterword import (
    ADDENDUM_RE,
    LABEL_RE,
    NAME,
    NOTICE_RE,
    REMARK_RE,
    afterword_start,
    ends_in_place,
    notice_end,
)
from .locators import MONTH
from .parsing import DOI_RE, REFERENCE_MARKER_RE, ParsedReference, clean_reference_text, parse_reference_text

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

# "References", "## 7. References", "**Literature cited:**", "REFERENCES (40)", and an underline.
_LIST_HEADING_RE = re.compile(
    r"[#*_\s]*(?:\d+(?:\.\d+)*[.)]?\s+)?"
    r"(?:(?:selected\s+)?references?(?:\s+(?:list|and\s+notes))?|références|bibliography|"
    r"(?:literature|works)\s+cited|參考文獻|参考文献)"
    r"(?:\s*[(\[]\s*(?:n\s*=\s*)?\d+\s*[)\]])?[:：#*_\s]*|[=-]{3,}",
    re.IGNORECASE,
)
# Larger numbers at a line start are years, PMIDs or pages.
_MAX_ITEM_NUMBER = 999
# A line that breaks off here goes on in the next one, whatever that starts with.
_OPEN_END_RE = re.compile(r"(?:[-–—:;,&]|\([^()]{0,20})\s*$")
_OPEN_BRACKET_RE = re.compile(r"\([^()]{0,20}$")
_CLOSING_NUMBER_RE = re.compile(r"\s*\d+\)")
_YEAR_RE = re.compile(r"(?<!\d)(?:1[89]|20)\d{2}(?!\d)")
# What a reference can open with: a name, a title or a group, but no word in the middle of a sentence.
# A title may start with ``mRNA``, ``p53`` or a number (``5-HT receptors``, ``12-month outcomes``), a wrapped place too (``2010 Mar;5:1``).
_OPENING_RE = re.compile(
    r"[\"“„«'‘\[*_]*(?:(?:[a-z]{1,4}['’ ]){0,2}(?=[^\W\d_])[^a-z\W]|[a-z]{1,3}(?:[A-Z]|\d+[ -][^\W\d_])"
    rf"|\d{{1,4}}(?:[-‐‑–,.]\d{{1,4}})?[-‐‑– (%]{{1,2}}(?!{MONTH}\b|\(?(?i:suppl|pt|part|spec)\b)[^\W\d_]{{2,}})"
)
# A wrapped place: ``2002;18`` and ``Suppl 1:20-23.`` on the next line.
_SUPPLEMENT_RE = re.compile(r"(?i:suppl(?:ement)?)\b\.?\s*(?:\d+\s*)?[:(]")
# Marks in front of a reference that REFERENCE_MARKER_RE does not know: a bullet, ``|``, ``2a.``, ``S1.``, ``see also``.
_LEAD_RE = re.compile(
    r"^(?:[|/•·●▪◦‣*–—-]+\s+|\[\d+\]\s*|\(?(?:S?\d{1,3}[a-z]?[.)]|[a-z]\))\s+"
    r"|(?:[Ss]ee\s+also|[Ss]ee|and|[Aa]lso):?\s+(?=(?:[a-z]{1,4}['’ ]){0,2}[^\W\d_a-z]))+"
)
_NAME_OPENING_RE = re.compile(NAME)
# Where one reference can end and another start: behind a sentence, also without the space (``51-2.Faucett J.``),
# behind a link, and at a separator.
_WORK_BREAK_RE = re.compile(
    r"(?<=\s)(?:https?://|doi:\s?)\S+\s+|(?<=\S[.;\])”’\"'])\s+|(?<=[\d)\]][.;])(?=(?:[a-z]{1,4}['’ ]){0,2}[^\W\d_a-z][\w'’-])"
    r"|(?<=[\d)\]])\s+(?=(?:[|/•·●▪◦‣–—-]|and|see)\s)"
)
_SENTENCE_RE = re.compile(r"[.?!]\s+|[.?!](?=[^\W\d_a-z]{2}|[^\W\d_a-z][a-z])|[.,]?[”\"]|[。．]")
_LONG_WORD_RE = re.compile(r"[^\W\d_]{3,}")
_MONTH_RE = re.compile(MONTH)
_TWO_LETTER_WORD_RE = re.compile(r"[^\W\d_]{2,}")
# ``Type 2 diabetes in adults: management. https://...``: a title and where to find it.
# ``Gut 63, 1201`` and ``63:1201``: a volume and a page.
_NUMBERS_RE = re.compile(r"\d\)?\s*[:;,(]\s*\w?\d")
_LINK_RE = re.compile(r"https?://|www\.")
_LINK_BEHIND_RE = re.compile(r"[.?!\]]\s+(?:https?://|www\.)")
# Chinese and Japanese titles are written without spaces.
_CJK_TITLE_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]{5,}")
_DATED_RE = re.compile(rf"{_YEAR_RE.pattern}|https?://|www\.|\bNCT\d{{8}}|\bin press\b", re.IGNORECASE)
# ``Gut. 2014.`` and ``Geneva: WHO; 2019.``: a reference without a volume ends with its year.
_LAST_IDENTIFIER_RE = re.compile(r"(?:doi:\s?|https?://)\S+\s*$")
_CLOSING_YEAR_RE = re.compile(rf"[.;,]\s+{_YEAR_RE.pattern}[a-z]?\.$")
# A heading inside a list: a few words without any punctuation or number.
_HEADING_RE = re.compile(r"[#*_\s]*[^\W\d_][^\d.,;]{0,80}[*_\s]*")
_MIN_TITLE_WORDS = 3
# Without any other sign of a reference: ``Conflict of interest: none.`` is shorter.
_MIN_BARE_TITLE_WORDS = 5
# No reference that PubMed could have is longer; a longer text is cut before it is read again and again.
_MAX_WORK_CHARS = 4_000
_MAX_WORK_LINES = 12
# What stands in the first part of a reference shows that it is one.
_WORK_START_CHARS = 700
_PLACE_CHARS = 200


class ListedReference(NamedTuple):
    """One entry of a list, and the number that the list gives it: ``38``, or ``""`` without one."""

    text: str
    number: str = ""


def split_reference_list(text: str) -> list[str]:
    """The text of :func:`listed_references`."""
    return [entry.text for entry in listed_references(text)]


def listed_references(text: str) -> list[ListedReference]:
    """Every entry of a plain-text list, without its heading.

    A list that starts with a number, or in which the numbers count up from 1,
    has one entry per number (see :func:`_item_starts`); what stands before the
    first one is a heading or title, unless it cites a work itself. A work that
    lacks its number is still an entry of its own (see :func:`_works`). Any other
    list has one entry per line; there, lines are joined only where blank lines
    separate the entries and every further line of an entry is indented.
    Joining by mistake would hide a reference, so a lone line that looks
    numbered does not make a numbered list.
    """
    lines = [line for line in text.splitlines() if not _LIST_HEADING_RE.fullmatch(line.strip())]
    blocks: list[list[str]] = [[]]
    for line in lines:
        if line.strip():
            blocks[-1].append(line)
        elif blocks[-1]:
            blocks.append([])
    blocks = [block for block in blocks if block]
    lines = [line for block in blocks for line in block]
    starts = _item_starts(lines)
    if starts:
        entries = [("", [line]) for line in lines[: starts[0]] if _cites_work(line)]
        for start, end in pairwise([*starts, len(lines)]):
            number = _item_number(lines[start])
            works = _works([REFERENCE_MARKER_RE.sub("", lines[start], count=1), *lines[start + 1 : end]])
            entries += [(number, works[0]), *(("", work) for work in works[1:])]
    else:
        entries = [
            ("", part)
            for block in blocks
            for part in (_works(block) if len(blocks) > 1 and _hangs(block) else [[line] for line in block])
        ]
    return [ListedReference(" ".join(map(str.strip, entry)).strip(), number) for number, entry in entries]


def _item_number(line: str) -> str:
    marker = REFERENCE_MARKER_RE.match(line)
    return str(int(re.sub(r"\D", "", marker[0]))) if marker else ""


def _item_starts(lines: list[str]) -> list[int]:
    """The lines on which the items of a numbered list start; empty when *lines* are no numbered list.

    A wrapped line may start with a year, a page or a PMID that looks like an
    item number, so a number has to continue the count. A number that does not
    is an item only when text follows it and the count cannot go on without it:
    a second part that starts at 1 again, a number given twice, or an excerpt
    (3, 7, 12) in which the next number never comes.
    """
    marks = [
        (index, int(_item_number(line)), bool(line[match.end() :].strip()))
        for index, line in enumerate(lines)
        if (match := REFERENCE_MARKER_RE.match(line))
        # "35(6 Suppl" goes on with "1):51-2."
        and not (index and _CLOSING_NUMBER_RE.match(line) and _OPEN_BRACKET_RE.search(lines[index - 1]))
    ]
    numbers = [number for _, number, _ in marks]
    if marks and marks[0][0] != 0:
        first = numbers.index(1) if 1 in numbers else len(marks)
        marks, numbers = marks[first:], numbers[first:]
        if 2 not in numbers:
            return []
    starts: list[int] = []
    previous = 0
    for position, (index, number, has_text) in enumerate(marks):
        if starts and number != previous + 1:
            if not has_text or number > _MAX_ITEM_NUMBER:
                continue
            if number != 1:
                later = numbers[position:]
                part = later[: later.index(1)] if 1 in later else later
                if number != previous and previous + 1 in part:
                    continue
                end = marks[position + 1][0] if position + 1 < len(marks) else len(lines)
                if _goes_on(" ".join(lines[starts[-1] : index]), " ".join(lines[index:end])):
                    continue
        starts.append(index)
        previous = number
    # "7. Included studies" above a list without numbers is no item that holds the whole list.
    if len(starts) == 1 and sum(map(_is_citation, lines[starts[0] + 1 :])) > 1:
        return []
    return starts


def _goes_on(entry: str, text: str) -> bool:
    """Whether *text* is the rest of *entry*: it breaks off, or its year and journal are still to come."""
    return bool(_OPEN_END_RE.search(entry)) or (
        entry.rstrip()[-1:].isalpha() and not _cites_work(entry) and _cites_work(text)
    )


def _works(lines: list[str]) -> list[list[str]]:
    """Divide the lines of one entry where another work starts.

    The number of a reference may be missing, and unnumbered ones may follow
    the last number. Headings between the two are dropped.
    """
    works = [[lines[0]]]
    for index in range(1, len(lines)):
        entry = " ".join(works[-1])
        if _starts_a_work(entry, lines[index : index + _MAX_WORK_LINES]):
            while len(works[-1]) > 1 and _HEADING_RE.fullmatch(works[-1][-1]):
                works[-1].pop()
            works.append([_LEAD_RE.sub("", lines[index].strip())])
        else:
            works[-1].append(lines[index])
    return works


def _starts_a_work(entry: str, following: list[str]) -> bool:
    """Whether the lines after a finished *entry* are another reference and no rest of it."""
    first = _LEAD_RE.sub("", following[0].strip())
    if len(entry) > _MAX_WORK_CHARS or _OPEN_END_RE.search(entry) or not _opens(first) or _in_a_notice(entry):
        return False
    is_heading = _HEADING_RE.fullmatch(first) is not None
    if is_heading and len(following) > 1 and _NAME_OPENING_RE.match(following[1].strip()):
        return False
    lines = [first, *following[1:]]
    named = _NAME_OPENING_RE.match(first) is not None
    closed = entry.rstrip()[-1:] in ".)]" or _LAST_IDENTIFIER_RE.search(entry) is not None
    if not _is_citation(entry):
        # A book or a web page has no volume; behind it only an unmistakable reference counts.
        return (named and closed and _YEAR_RE.search(entry) is not None and _any(_stands_alone, lines)) or (
            _CLOSING_YEAR_RE.search(entry.rstrip()) is not None
            and len(_sentences(entry)) > 1
            and _any(_reads_as_work, lines)
        )
    if (named and len(first.split()) > _MIN_TITLE_WORDS) or _any(_stands_alone, lines):
        return True
    if not _is_finished(entry):
        return False
    # A line of its own behind the place needs no year to be a reference.
    return _any(_reads_as_work, lines) or (
        closed and ends_in_place(entry) and not is_heading and _tells_a_work(first) is not False
    )


def _in_a_notice(entry: str) -> bool:
    """Whether an entry breaks off inside ``Erratum in: Smith J.``, before the year of the notice."""
    openers = [
        gap.end()
        for gap in _WORK_BREAK_RE.finditer(entry)
        if NOTICE_RE.match(entry, gap.end()) and ends_in_place(entry[: gap.start()])
    ]
    return bool(openers) and _YEAR_RE.search(entry, openers[-1]) is None


def _any(test: Callable[[str], bool], lines: list[str]) -> bool:
    """Whether the first of the lines, or the first ones together, pass a test."""
    text = ""
    for line in lines:
        text = f"{text} {line.strip()}".lstrip()
        if len(text) > _MAX_WORK_CHARS:
            return False
        if test(text):
            return True
    return False


def _opens(text: str) -> bool:
    return bool(_OPENING_RE.match(text)) and not (_SUPPLEMENT_RE.match(text) or _is_addition(text))


def _is_addition(text: str) -> bool:
    """Whether a text behind a reference belongs to it.

    A remark that ends like a citation is a title, and so is ``Comment on:`` before more than a journal.
    A label (``Review.``) speaks for itself only.
    """
    if label := LABEL_RE.match(text):
        rest = text[label.end() :].lstrip(" .;|)]")
        return not rest or _is_addition(rest) or _tells_a_work(rest) is not True
    if notice := NOTICE_RE.match(text):
        about = re.search(r"\b(?:on|of|for|to)\s*:$", notice[0], re.IGNORECASE)
        return not about or _tells_a_work(text[notice.end() : notice_end(text)].strip()) is not True
    if REMARK_RE.match(text):
        return not (_CLOSING_YEAR_RE.search(text) or _is_finished(text))
    return ADDENDUM_RE.match(text) is not None


def _stands_alone(text: str) -> bool:
    """Whether a text is a whole reference: somebody or something, a title, a year and a place."""
    if not _YEAR_RE.search(text):
        return False
    parsed = parse_reference_text(text, index=1)
    return (
        _has_place(parsed)
        and bool(parsed.title)
        and (bool(parsed.first_author) or len(parsed.title.split()) >= _MIN_TITLE_WORDS)
    )


def _sentences(text: str) -> list[str]:
    """The parts of a reference in front of its place and additions: those that hold a word."""
    return [
        part
        for part in _SENTENCE_RE.split(_LINK_RE.split(text[: _additions_start(text)])[0])
        if _LONG_WORD_RE.search(_MONTH_RE.sub("", part)) or _CJK_TITLE_RE.search(part)
    ]


def _additions_start(text: str) -> int:
    return min(
        (gap.end() for gap in _WORK_BREAK_RE.finditer(text) if ADDENDUM_RE.match(text, gap.end())), default=len(text)
    )


def _tells_a_work(text: str) -> bool | None:
    """Whether a text has the words of a reference: two parts, one of them a name block or a title.

    ``None`` when it has only one part, but that could be a title. A journal
    with its place (``Psychiatry Res. 2025;349:1``) is the rest of a reference
    whose title cites another one.
    """
    parts = _sentences(text)
    if not parts:
        return False
    named = _NAME_OPENING_RE.match(text) is not None
    titled = any(
        len(_TWO_LETTER_WORD_RE.findall(part)) >= _MIN_TITLE_WORDS or _CJK_TITLE_RE.search(part) for part in parts
    )
    if len(parts) == 1:
        body = text[: _additions_start(text)]
        # ``... COVID-19.`` ends with a digit too, but it is no place.
        placed = ends_in_place(body) and (_YEAR_RE.search(body) or _NUMBERS_RE.search(body))
        return None if (named or titled) and not placed else False
    return named or titled


def _reads_as_work(text: str) -> bool:
    """Whether a text can only be a reference: a name or a title, more words, and a year or a link."""
    start = text[:_WORK_START_CHARS]
    if not (_DATED_RE.search(start) or DOI_RE.search(start)):
        return False
    tells = _tells_a_work(start)
    return tells is True or (tells is None and _LINK_BEHIND_RE.search(start) is not None)


def _is_finished(text: str) -> bool:
    """Whether a text holds a whole reference to an article: an identifier, or a year, a volume and a page."""
    parsed = parse_reference_text(text, index=1)
    return bool(parsed.doi or parsed.pmid or (parsed.year and parsed.first_page and (parsed.volume or parsed.issue)))


def holds_several_works(text: str, *, title: str = "", books: Iterable[str] = ()) -> bool:
    """Whether one entry holds two references: a complete one, and behind it something that is no addition to it.

    A journal with a second place counts too: ``Lancet. 1983;2:343. Lancet. 1984;1:7.``. But a title may cite
    another paper itself (``Comment on: ... Diabetes Care 2012;35:2076``), so nothing inside *title*, the cited
    title that a record confirms, is looked at. Nor is the name of one of its *books*, the volume and its series
    (``2018 Annual Conference``).
    """
    cleaned = clean_reference_text(text)[:_MAX_WORK_CHARS]
    if title:
        cleaned = cleaned.replace(title, "Title of the work", 1)
    for book in filter(None, books):
        cleaned = cleaned.replace(book, "Title", 1)
    finished = False
    skip = 0
    for gap in _WORK_BREAK_RE.finditer(cleaned):
        if gap.end() < skip:
            continue
        rest = _LEAD_RE.sub("", cleaned[gap.end() :])
        before = cleaned[: gap.start()]
        if NOTICE_RE.match(rest) and _is_addition(rest) and (finished := finished or _is_finished(before)):
            skip = len(cleaned) - len(rest) + notice_end(rest)
        if not _opens(rest):
            continue
        # Names and a title need no year to be a second reference: ``Smith J. Title. Submitted.``
        if (
            _reads_as_work(rest)
            or (_NAME_OPENING_RE.match(rest) and _tells_a_work(rest[:_WORK_START_CHARS]))
            or (_YEAR_RE.search(rest, 0, _PLACE_CHARS) and _is_finished(rest[:_PLACE_CHARS]))
        ):
            finished = finished or _is_finished(before)
            if finished:
                return True
        # Words behind the place that could be a title: whether they are a remark is for the reader to say.
        if (
            ends_in_place(before)
            and _tells_a_work(rest) is not False
            and len(rest.split()) >= _MIN_BARE_TITLE_WORDS
            and _is_finished(before)
        ):
            return True
        if len(_YEAR_RE.findall(cleaned)) > 1 and _is_citation(before) and _stands_alone(rest[: afterword_start(rest)]):
            return True
    return False


def cites_work(remark: str, entry: str) -> bool:
    """Whether the text behind the place of an entry cites something: it opens with names, or has a year or a link."""
    if not remark:
        # ``[CrossRef] [PubMed] Child survival. Lancet; 2003.``: only the labels are an addition.
        rest = entry[afterword_start(entry) :].strip()
        while label := LABEL_RE.match(rest):
            rest = rest[label.end() :].strip()
        return bool(rest and not ADDENDUM_RE.match(rest) and _OPENING_RE.match(rest) and _DATED_RE.search(rest))
    behind = entry[entry.rfind(remark) :]
    return bool(
        _NAME_OPENING_RE.match(remark)
        or _DATED_RE.search(remark)
        or _LINK_RE.match(behind[len(remark) :].lstrip(" .?!"))
    )


def _cites_work(line: str) -> bool:
    parsed = parse_reference_text(line, index=1)
    return bool(parsed.doi or parsed.pmid or parsed.volume or parsed.year)


def _is_citation(line: str) -> bool:
    """Whether a line holds the year and the place of a work; a wrapped reference has only one such line."""
    return _has_place(parse_reference_text(line, index=1))


def _has_place(parsed: ParsedReference) -> bool:
    return bool(parsed.year and (parsed.doi or parsed.pmid or parsed.volume or parsed.issue or parsed.first_page))


def _hangs(block: list[str]) -> bool:
    """Whether every line after the first is indented further than the first."""
    indents = [len(line) - len(line.lstrip()) for line in block]
    return all(indent > indents[0] for indent in indents[1:])


__all__ = ["ListedReference", "cites_work", "holds_several_works", "listed_references", "split_reference_list"]
