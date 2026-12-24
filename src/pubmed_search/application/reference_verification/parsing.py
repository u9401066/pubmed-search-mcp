"""Plain-text bibliographic parsing for reference-list verification.

The parser is heuristic but position-aware. The publication year is taken from
the citation locator (``Journal. 2019 Feb 5;321(5):473-483``) instead of the
first four-digit number in the entry, so a year inside a title such as
``...anaesthesia and surgery-2018.``, ``COVID-19 in 2020; 12 lessons`` or
``guidelines (2018) on heart failure`` keeps the title and journal intact, and
an access date (``Accessed March 3, 2023``, ``[cited 2023 Mar 3]``) is never
read as the publication year.

Supported shapes, in order of preference:
    - Vancouver / AMA: ``Authors. Title. Journal. Year[ Mon[ Day]];Vol(Issue):Pages.``
      including issue-only locators (``2012;(6):CD003843``), e-pages, and
      supplements.
    - Author-year (APA / Harvard): ``Authors (Year). Title. Journal, Vol(Issue), Pages.``
    - Nature: ``Authors. Title. Journal Vol(Issue), Pages (Year).``
    - A bare trailing year (``Title. Journal. 2024.``) as a last resort.

Identifier text (DOI / PMID) is removed before bibliographic fields are read.
This module performs no I/O.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Any, Literal
from urllib.parse import unquote

from pubmed_search.domain.value_objects.article_identifiers import SICI_DOI_PATTERN
from pubmed_search.shared.article_identity import normalize_article_doi

# ``12.``, ``12)``, ``(12)`` or ``[12]``, also bold or escaped; the ``10.`` of a DOI is no item number.
REFERENCE_MARKER_RE = re.compile(r"^\s*(?:\*\*)?(?:\[\d+\]|\(\d{1,3}\)|\d+\)|\d+\\?\.(?!\d))(?:\*\*)?\s*")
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
_OPEN_END_RE = re.compile(r"[-–—:;,(&]\s*$")
DOI_RE = re.compile(
    rf"\b(?:https?://(?:dx\.)?doi\.org/|doi:\s*)?({SICI_DOI_PATTERN}|10\.\d{{4,9}}/[-._;()/:A-Z0-9]+\b)",
    re.IGNORECASE,
)
PMID_RE = re.compile(r"\bPMID\s*:?\s*([1-9][0-9]{0,19})\b", re.IGNORECASE)

MAX_PARSED_AUTHORS = 12

_YEAR_TOKEN_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_MONTH = (
    r"(?i:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
    r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?|Spring|Summer|Autumn|Fall|Winter)\.?"
)
# Optional disambiguation letter (2018a), then an optional month/season range and day.
_DATE_SUFFIX_RE = re.compile(
    rf"(?:[a-z](?![A-Za-z]))?(?:\s+{_MONTH}(?:\s*[-–/]\s*{_MONTH})?(?:\s+\d{{1,2}}(?:\s*[-–]\s*\d{{1,2}})?)?)?"
)
# A year in citation position is followed by ``;volume``, ``;(issue)`` or ``, volume(``.
_STRONG_TAIL_RE = re.compile(
    r"\s*(?:;\s*(?:[A-Za-z]{0,4}\d|\(|(?i:suppl))|,\s*[A-Za-z]?\d+[A-Za-z]?\s*[(:])",
)
_WEAK_TAIL_RE = re.compile(r"\s*(?:[.;,)]|$)")
_WORD_RE = re.compile(r"[A-Za-z]{3,}")
# Searched in a short window that ends at a candidate year.
_ACCESS_DATE_RE = re.compile(r"\b(?i:accessed|cited|retrieved|viewed)\b[^;\[\]]{0,30}$")
_ACCESS_DATE_WINDOW = 48
_PUBLISHED_OPENER_RE = re.compile(r"\b(?i:published)(?:\s+(?i:online))?\s+$")
_PUBLISHED_OPENER_WINDOW = 24
# A segment that continues an author list after a break at an initial (``Knopman, D. S., & Scott``).
_AUTHOR_CONTINUATION_RE = re.compile(r"&|and\s|et\s+al\b|[A-Z](?:[.,-]|$)")
_DOTTED_ABBREVIATION_END_RE = re.compile(r"(?:^|[\s,;])(?:[A-Z]\.)+[A-Z]$")
_PAREN_YEAR_RE = re.compile(
    rf"\(\s*((?:19|20)\d{{2}})[a-z]?(?:\s*,\s*{_MONTH}(?:\s+\d{{1,2}})?)?\s*\)",
)
_PAGE = r"[A-Za-z]{0,4}\d+[A-Za-z]?"
_PAGE_RANGE = rf"{_PAGE}(?:\s*[-–—]\s*{_PAGE})?"
_LOCATOR_RE = re.compile(
    r"\s*[;,]\s*"
    r"(?P<volume>[A-Za-z]?\d+[A-Za-z]?(?:\s+(?i:suppl)\.?(?:\s*\d+[A-Za-z]?)?)?)?"
    r"\s*(?:\((?P<issue>[^()]{1,30})\))?"
    rf"(?:\s*[:,]\s*(?:(?i:pp?)\.\s*)?(?P<pages>{_PAGE_RANGE}))?",
)
_TRAILING_LOCATOR_RE = re.compile(
    r"(?:[,;:]\s*|\s+)(?P<volume>[A-Za-z]?\d+[A-Za-z]?)"
    r"\s*(?:\((?P<issue>[^()]{1,30})\))?"
    rf"\s*[:,]\s*(?:(?i:pp?)\.\s*)?(?P<pages>{_PAGE_RANGE})[\s.]*$",
)
_FIRST_PAGE_RE = re.compile(rf"\s*({_PAGE})")
_PAGE_SPAN_RE = re.compile(r"\s*(?P<prefix>[A-Za-z]{0,4})(?P<first>\d+)[A-Za-z]?\s*[-–—]\s*[A-Za-z]{0,4}(?P<last>\d+)")
_VOLUME_SUPPLEMENT_RE = re.compile(r"^(?P<volume>\S+)\s+(?P<supplement>suppl.*)$", re.IGNORECASE)
_SEGMENT_BREAK_RE = re.compile(r"\.\s+|\.(?=[A-Z][a-z])|(?<=[?!])\s+")
_SEGMENT_STRIP = " .;,("
_SEGMENT_LEFT_STRIP = " .;,"
_ABBREVIATED_WORD_RE = re.compile(r"[A-Z][A-Za-z]{0,9}")
_JOURNAL_NOISE_RE = re.compile(r"\s*\[(?:Internet|serial on the Internet)\]\s*$", re.IGNORECASE)
_INITIALS_ONLY_RE = re.compile(r"^(?:[A-Z]\.?\s*-?\s*){1,4}$")
_ONLINE_MARKER_RE = re.compile(
    r"^(?:published online|epub|online ahead of print|\[epub ahead of print\])", re.IGNORECASE
)
_ET_AL_RE = re.compile(r"\bet\s*al\b\.?", re.IGNORECASE)
_AUTHOR_SPLIT_RE = re.compile(r"\s*(?:[,;&]|\band\b)\s*")
_NON_NAME_CHARS_RE = re.compile(r"[^\w\s'’-]|[\d_]")
_MAX_INITIALS_TOKEN_LENGTH = 4
_MAX_UNDOTTED_INITIALS = 2

CitationStyle = Literal["vancouver", "author_year", "unknown"]


@dataclass(slots=True)
class ParsedReference:
    """Structured fields extracted from one reference entry.

    Attributes:
        index: 1-based position in the provided reference list.
        raw_text: Original reference string as received.
        cleaned_text: Whitespace-normalized reference string without numbering.
        first_author: Parsed first author surname chunk.
        authors: Parsed author surnames in cited order (``et al.`` removed).
        year: Four-digit publication year taken from the citation locator.
        journal: Parsed journal name or abbreviation.
        volume: Parsed volume token.
        issue: Parsed issue token, including a supplement label.
        first_page: Parsed first page or article-number token.
        last_page: Last page in full (``1368-77`` -> ``1377``); empty when only one page was cited.
        title: Parsed article title candidate.
        doi: Normalized DOI if present.
        pmid: Explicit PMID if present in the reference text.
    """

    index: int
    raw_text: str
    cleaned_text: str
    first_author: str = ""
    year: str = ""
    journal: str = ""
    volume: str = ""
    first_page: str = ""
    title: str = ""
    doi: str = ""
    pmid: str = ""
    issue: str = ""
    last_page: str = ""
    authors: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialize the parsed fields for JSON output; the report carries the cited text itself once."""
        return {
            "first_author": self.first_author,
            "authors": list(self.authors),
            "year": self.year,
            "journal": self.journal,
            "volume": self.volume,
            "issue": self.issue,
            "first_page": self.first_page,
            "last_page": self.last_page,
            "title": self.title,
            "doi": self.doi,
            "pmid": self.pmid,
        }


@dataclass(frozen=True, slots=True)
class _YearAnchor:
    """Location of the publication year chosen for one reference."""

    year: str
    start: int
    end: int
    style: CitationStyle


@dataclass(frozen=True, slots=True)
class _Locator:
    """Volume / issue / page tokens read from a citation tail."""

    volume: str = ""
    issue: str = ""
    first_page: str = ""
    last_page: str = ""


def split_reference_list(text: str) -> list[str]:
    """Every entry of a plain-text list, without its heading and numbers.

    A list that starts with a number, or in which the numbers count up from 1,
    has one entry per number (see :func:`_item_starts`); what stands before the
    first one is a heading or title, unless it cites a work itself. Any other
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
        entries = [[line] for line in lines[: starts[0]] if _cites_work(line)]
        for start, end in pairwise([*starts, len(lines)]):
            entries.append([REFERENCE_MARKER_RE.sub("", lines[start], count=1), *lines[start + 1 : end]])
    else:
        entries = [
            part
            for block in blocks
            for part in ([block] if len(blocks) > 1 and _hangs(block) else [[line] for line in block])
        ]
    return [" ".join(map(str.strip, entry)).strip() for entry in entries]


def _item_starts(lines: list[str]) -> list[int]:
    """The lines on which the items of a numbered list start; empty when *lines* are no numbered list.

    A wrapped line may start with a year, a page or a PMID that looks like an
    item number, so a number has to continue the count. A number that does not
    is an item only when text follows it and the count cannot go on without it:
    a second part that starts at 1 again, a number given twice, or an excerpt
    (3, 7, 12) in which the next number never comes.
    """
    marks = [
        (index, int(re.sub(r"\D", "", match[0])), bool(line[match.end() :].strip()))
        for index, line in enumerate(lines)
        if (match := REFERENCE_MARKER_RE.match(line))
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


def _cites_work(line: str) -> bool:
    parsed = parse_reference_text(line, index=1)
    return bool(parsed.doi or parsed.pmid or parsed.volume or parsed.year)


def _is_citation(line: str) -> bool:
    """Whether a line holds the year and the place of a work; a wrapped reference has only one such line."""
    parsed = parse_reference_text(line, index=1)
    return bool(parsed.year and (parsed.doi or parsed.pmid or parsed.volume))


def _hangs(block: list[str]) -> bool:
    """Whether every line after the first is indented further than the first."""
    indents = [len(line) - len(line.lstrip()) for line in block]
    return all(indent > indents[0] for indent in indents[1:])


def clean_reference_text(reference_text: str) -> str:
    """Normalize whitespace and remove one leading numbering marker."""
    cleaned = REFERENCE_MARKER_RE.sub("", reference_text.strip(), count=1)
    return re.sub(r"\s+", " ", cleaned).strip()


def fold_ascii(value: str) -> str:
    """Remove combining diacritics (``Müller`` -> ``Muller``) without lowercasing."""
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def first_page_token(pages: object) -> str:
    """Return the first page / article number of a pages string (``1338-44`` -> ``1338``)."""
    match = _FIRST_PAGE_RE.match(str(pages or ""))
    return match.group(1) if match else ""


def last_page_token(pages: object) -> str:
    """Return the last page in full (``1368-77`` -> ``1377``, ``e310-8`` -> ``e318``), or ``""`` for one page."""
    match = _PAGE_SPAN_RE.match(str(pages or ""))
    if match is None:
        return ""
    first, last = match.group("first"), match.group("last")
    return match.group("prefix") + first[: max(0, len(first) - len(last))] + last


def split_supplement(volume: str, issue: str) -> tuple[str, str]:
    """Move a supplement written with the volume (``41 Suppl 1``) to the issue, where PubMed usually has it."""
    match = _VOLUME_SUPPLEMENT_RE.match(volume)
    if match is None:
        return volume, issue
    return match.group("volume"), f"{issue} {match.group('supplement')}".strip()


def parse_reference_text(reference_text: str, *, index: int) -> ParsedReference:
    """Extract verification fields from one already-validated reference entry."""
    cleaned = clean_reference_text(reference_text)
    if "%3c" in cleaned.casefold():
        # A doi.org link percent-encodes the angle brackets of a SICI DOI.
        cleaned = unquote(cleaned)
    doi_match = DOI_RE.search(cleaned)
    pmid_match = PMID_RE.search(cleaned)
    # Identifier text is not bibliographic author, journal, or date evidence.
    bibliography = PMID_RE.sub("", DOI_RE.sub("", cleaned)).strip(" .;")

    anchor = _locate_publication_year(bibliography)
    if anchor is None:
        authors_text, title, journal, locator = _parse_without_year(bibliography)
        year = ""
    elif anchor.style == "author_year":
        authors_text, title, journal, locator = _parse_author_year(bibliography, anchor)
        year = anchor.year
    else:
        authors_text, title, journal, locator = _parse_vancouver(bibliography, anchor)
        year = anchor.year

    authors = parse_author_surnames(authors_text)
    return ParsedReference(
        index=index,
        raw_text=reference_text,
        cleaned_text=cleaned,
        first_author=authors[0] if authors else "",
        authors=authors,
        year=year,
        journal=journal,
        volume=locator.volume,
        issue=locator.issue,
        first_page=locator.first_page,
        last_page=locator.last_page,
        title=title,
        doi=normalize_article_doi(doi_match.group(1)) if doi_match else "",
        pmid=pmid_match.group(1) if pmid_match else "",
    )


def parse_author_surnames(authors_text: str) -> tuple[str, ...]:
    """Return cited author surnames in order, ignoring initials and ``et al.``."""
    text = _ET_AL_RE.sub(" ", authors_text or "")
    surnames: list[str] = []
    for chunk in _AUTHOR_SPLIT_RE.split(text):
        surname = _surname_from_chunk(chunk)
        if surname:
            surnames.append(surname)
        if len(surnames) >= MAX_PARSED_AUTHORS:
            break
    return tuple(surnames)


def _is_initials(text: str) -> bool:
    """Whether a fragment is only author initials (``A``, ``J.A``, ``D. S.``).

    Undotted runs longer than two letters (``JAMA``, ``BMJ``) are journal
    abbreviations, not initials.
    """
    stripped = text.strip()
    if not _INITIALS_ONLY_RE.match(stripped):
        return False
    return "." in stripped or len(re.sub(r"[^A-Za-z]", "", stripped)) <= _MAX_UNDOTTED_INITIALS


def _surname_from_chunk(chunk: str) -> str:
    """Drop trailing initials from one ``Surname AB`` author chunk."""
    stripped = chunk.strip()
    if not stripped or _is_initials(stripped):
        return ""
    tokens = _NON_NAME_CHARS_RE.sub(" ", stripped).split()
    while len(tokens) > 1 and (
        len(tokens[-1]) == 1 or (tokens[-1].isupper() and len(tokens[-1]) <= _MAX_INITIALS_TOKEN_LENGTH)
    ):
        tokens.pop()
    return " ".join(tokens).strip(" '’-")


def _locate_publication_year(bibliography: str) -> _YearAnchor | None:
    """Choose the year in citation position rather than the first year in the text."""
    # Every check below is O(1) per candidate year (no prefix/suffix slicing),
    # so an adversarial 4,000-character entry stays linear.

    # 1. Vancouver/AMA: the first year directly followed by ``;volume`` / ``;(issue)``
    #    whose locator ends the citation. A title year followed by more words
    #    (``COVID-19 in 2020; 12 lessons``) is used only when nothing better exists.
    fallback: _YearAnchor | None = None
    for match in _YEAR_TOKEN_RE.finditer(bibliography):
        date = _DATE_SUFFIX_RE.match(bibliography, match.end())
        date_end = date.end() if date else match.end()
        if _STRONG_TAIL_RE.match(bibliography, date_end):
            anchor = _YearAnchor(match.group(1), match.start(), date_end, "vancouver")
            if not _locator_runs_into_prose(bibliography, date_end):
                return anchor
            fallback = fallback or anchor
    if fallback is not None:
        return fallback

    last_word_start = _last_word_start(bibliography)

    # 2. Author-year: ``Authors (2018). Title. Journal, 121(5), 1005-1012.`` The
    #    parenthesised year must close the author block; a year in parentheses
    #    inside the title (``guidelines (2018) on heart failure``) is not one.
    author_block_end = _author_block_end(bibliography)
    for match in _PAREN_YEAR_RE.finditer(bibliography):
        if match.start() > author_block_end:
            break
        if last_word_start >= match.end():
            return _YearAnchor(match.group(1), match.start(), match.end(), "author_year")

    # 3. A standalone year that opens a segment (``cohort. 2024.``) or ends the
    #    entry (``Lancet 2015``); prefer the last one, which follows the title
    #    in every common style. Years inside title prose (``1990 to 2010``) or
    #    glued to a hyphen (``surgery-2018``) are not publication dates.
    content_end = len(bibliography.rstrip(" .;,)"))
    weak: _YearAnchor | None = None
    for match in _YEAR_TOKEN_RE.finditer(bibliography):
        start = match.start()
        date = _DATE_SUFFIX_RE.match(bibliography, match.end())
        date_end = date.end() if date else match.end()
        opens_segment = _opens_segment(bibliography, start)
        ends_entry = date_end >= content_end
        glued = start > 0 and bibliography[start - 1] in "-–/"
        if (
            not glued
            and (opens_segment or ends_entry)
            and _WEAK_TAIL_RE.match(bibliography, date_end)
            and not _ACCESS_DATE_RE.search(bibliography, max(0, start - _ACCESS_DATE_WINDOW), start)
        ):
            weak = _YearAnchor(match.group(1), start, date_end, "vancouver")
    if weak is None:
        return None
    pre_segments = _segment_spans(bibliography[: weak.start])
    if len(pre_segments) <= 1 and last_word_start >= weak.end:
        return _YearAnchor(weak.year, weak.start, weak.end, "author_year")
    return weak


def _last_word_start(text: str) -> int:
    """Start of the last window of three ASCII letters, or ``-1``.

    ``text[pos:]`` contains a three-letter word iff the result is ``>= pos``.
    """
    last = -1
    for match in _WORD_RE.finditer(text):
        last = match.end() - 3
    return last


def _opens_segment(text: str, start: int) -> bool:
    """Whether ``start`` begins the entry or follows ``.``, ``,``, ``;``, ``(`` or ``Published``."""
    if start == 0:
        return True
    end = start
    while end > 0 and text[end - 1].isspace():
        end -= 1
    if end > 0 and text[end - 1] in ".,;(":
        return True
    return _PUBLISHED_OPENER_RE.search(text, max(0, start - _PUBLISHED_OPENER_WINDOW), start) is not None


def _locator_runs_into_prose(text: str, date_end: int) -> bool:
    """Whether the ``;volume(issue):pages`` read after a year is followed by more words."""
    locator = _LOCATOR_RE.match(text, date_end)
    position = locator.end() if locator else date_end
    while position < len(text) and text[position].isspace():
        position += 1
    return position < len(text) and text[position].isalnum()


def _author_block_end(text: str) -> int:
    """Start of the first segment that cannot continue the leading author list.

    Sentence-like breaks inside an author list fall after an initial
    (``Knopman, D. S., & Scott, D. A.``) or a dotted abbreviation (``U.S.``);
    the next segment then starts with another initial, ``&`` / ``and``, or
    follows the abbreviation. A segment that starts any other way is the title.
    """
    spans = _segment_spans(text)
    for previous, (start, end) in pairwise(spans):
        if _AUTHOR_CONTINUATION_RE.match(text, start, end):
            continue
        if _DOTTED_ABBREVIATION_END_RE.search(text[previous[0] : previous[1]]):
            continue
        return start
    return len(text)


def _parse_vancouver(bibliography: str, anchor: _YearAnchor) -> tuple[str, str, str, _Locator]:
    """Parse ``Authors. Title. Journal. Year;Vol(Issue):Pages`` around the year anchor."""
    pre_year = bibliography[: anchor.start]
    before_year = pre_year.rstrip().removesuffix("(").rstrip()
    if pre_year.rstrip().endswith("(") and _TRAILING_LOCATOR_RE.search(before_year):
        # ``J Mol Biol 215, 403-410 (1990)``: without its year the entry reads like the author-year styles.
        authors_end = _author_block_end(before_year)
        return _parse_author_year(before_year, replace(anchor, start=authors_end, end=authors_end))
    segments = _merge_initials_segments(pre_year, _segment_spans(pre_year))
    while len(segments) > 1 and _ONLINE_MARKER_RE.match(_span_text(pre_year, segments[-1])):
        segments.pop()

    authors_text = _span_text(pre_year, segments[0]) if segments else ""
    journal = _clean_journal(_span_text(pre_year, segments[-1])) if len(segments) >= 2 else ""
    title = pre_year[segments[1][0] : segments[-2][1]].strip() if len(segments) >= 3 else ""

    locator_match = _LOCATOR_RE.match(bibliography, anchor.end)
    locator = _locator_from_match(locator_match) if locator_match else _Locator()
    return authors_text, title, journal, locator


def _parse_author_year(bibliography: str, anchor: _YearAnchor) -> tuple[str, str, str, _Locator]:
    """Parse ``Authors (Year). Title. Journal, Vol(Issue), Pages`` styles."""
    authors_text = bibliography[: anchor.start].strip(_SEGMENT_STRIP)
    body = bibliography[anchor.end :].lstrip(" .,;:)")
    locator_match = _TRAILING_LOCATOR_RE.search(body)
    locator = _locator_from_match(locator_match) if locator_match else _Locator()
    if locator_match:
        body = body[: locator_match.start()]

    segments = _segment_spans(body)
    while len(segments) > 2 and _ABBREVIATED_WORD_RE.fullmatch(body, *segments[-2]):
        # ``J. Mol. Biol.`` is one journal, not three sentences.
        segments[-2:] = [(segments[-2][0], segments[-1][1])]
    if len(segments) >= 2:
        title = body[segments[0][0] : segments[-2][1]].strip()
        journal = _clean_journal(_span_text(body, segments[-1]))
    elif segments:
        title = _span_text(body, segments[0])
        journal = ""
    else:
        title = journal = ""
    return authors_text, title, journal, locator


def _parse_without_year(bibliography: str) -> tuple[str, str, str, _Locator]:
    """Keep the legacy segment split when no publication year can be located."""
    segments = _merge_initials_segments(bibliography, _segment_spans(bibliography))
    authors_text = _span_text(bibliography, segments[0]) if segments else ""
    journal = _clean_journal(_span_text(bibliography, segments[-1])) if len(segments) >= 2 else ""
    title = bibliography[segments[1][0] : segments[-2][1]].strip() if len(segments) >= 3 else ""
    return authors_text, title, journal, _Locator()


def _locator_from_match(match: re.Match[str]) -> _Locator:
    """Convert a locator regex match into normalized tokens."""
    volume, issue = split_supplement((match.group("volume") or "").strip(" .;"), (match.group("issue") or "").strip())
    pages = match.group("pages") or ""
    return _Locator(volume, issue, first_page_token(pages), last_page_token(pages))


def _segment_spans(text: str) -> list[tuple[int, int]]:
    """Split on sentence-like boundaries and return trimmed, non-empty spans."""
    raw_spans: list[tuple[int, int]] = []
    start = 0
    for separator in _SEGMENT_BREAK_RE.finditer(text):
        raw_spans.append((start, separator.start()))
        start = separator.end()
    raw_spans.append((start, len(text)))

    spans: list[tuple[int, int]] = []
    for span_start, span_end in raw_spans:
        segment = text[span_start:span_end]
        left = len(segment) - len(segment.lstrip(_SEGMENT_LEFT_STRIP))
        right = len(segment.rstrip(_SEGMENT_STRIP))
        if right > left:
            spans.append((span_start + left, span_start + right))
    return spans


def _merge_initials_segments(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Re-attach dotted initials (``Aldrete J. A.``) that split the author block."""
    if not spans:
        return spans
    merged = [spans[0]]
    index = 1
    while index < len(spans) and _is_initials(_span_text(text, spans[index])):
        merged[0] = (merged[0][0], spans[index][1])
        index += 1
    return merged + spans[index:]


def _clean_journal(journal: str) -> str:
    """Drop medium markers such as ``[Internet]`` from a journal segment."""
    return _JOURNAL_NOISE_RE.sub("", journal).lstrip(_SEGMENT_LEFT_STRIP).rstrip(_SEGMENT_STRIP)


def _span_text(text: str, span: tuple[int, int]) -> str:
    """Return one trimmed segment (a leading parenthesis belongs to the text)."""
    return text[span[0] : span[1]].lstrip(_SEGMENT_LEFT_STRIP).rstrip(_SEGMENT_STRIP)
