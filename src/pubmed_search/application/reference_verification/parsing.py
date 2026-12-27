"""Plain-text bibliographic parsing for reference-list verification.

The parser guesses the parts of an entry before any record is known. Its guess only has to be good enough to find
candidates; :mod:`.readings` divides the text again by the record that was found, so no rule for a single style belongs
here. It looks for, in this order:

    - a title in quotation marks;
    - a year behind the authors, in brackets or as a sentence of its own;
    - the place (:mod:`.locators`) with its year, volume, issue and pages, and in front of it the journal, the title
      and the authors.

The year is that of the place, not the first four-digit number, so a title may contain a year (``... and
surgery-2018.``), and an access date (``Accessed March 3, 2023``) is never the publication year. Identifiers (DOI, PMID)
are removed before the other fields are read. This module performs no I/O.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import unquote

from pubmed_search.domain.value_objects.article_identifiers import SICI_DOI_PATTERN, preprint_server_for_doi
from pubmed_search.shared.article_identity import normalize_article_doi

from .afterword import ends_in_place, notice_start, without_afterword
from .authors import (
    ET_AL_RE,
    NAME_PARTICLES,
    NAME_WORD_RE,
    cited_names,
    is_initials,
    parse_author_surnames,
    reads_like_names,
)
from .chapters import Chapter, read_chapter
from .locators import MONTH, Locator, Place, plain_hyphens, read_place

# ``12.``, ``12)``, ``(12)`` or ``[12]``, also bold or escaped; the ``10.`` of a DOI is no item number.
REFERENCE_MARKER_RE = re.compile(
    r"^\s*(?:\*\*)?(?:\[\d+\]|\(\d{1,3}\)|\d+\)|(?!(?:1[89]|20)\d\d\.)\d+\\?\.(?!\d))(?:\*\*)?\s*"
)
DOI_RE = re.compile(
    rf"\b(?:https?://(?:dx\.)?doi\.org/|doi:\s*)?({SICI_DOI_PATTERN}|10\.\d{{4,9}}/[-._;()/:A-Z0-9]+\b(?:\+(?!\w))?)",
    re.IGNORECASE,
)
# An entry that is only a number, too long for a year or pages: a PMID, as a bare DOI is a DOI.
_BARE_PMID_RE = re.compile(r"([1-9]\d{4,8})[.,;]?")
PMID_RE = re.compile(r"\bPMID\s*:?\s*([1-9][0-9]{0,19})\b", re.IGNORECASE)
# Also the publisher's number of an article without a volume: ``S0385-8146(26)00152-5``.
_URL_RE = re.compile(r"\bhttps?://\S+|\bPMCID\s*:?\s*PMC\d+|:?\s*\bS\d{4}-\d{3}[\dX]\(\d\d\)\d{5}-[\dX]", re.IGNORECASE)
# AMA, between the server and the date: ``bioRxiv. Preprint posted online July 30, 2020.``
_POSTED_RE = re.compile(rf"\bpreprint\.?\s+posted\s+online:?\s+(?={MONTH}\s+\d|\d)", re.IGNORECASE)
# ``BMJ, published online April 12.``: the day is no volume. With its year behind it the date is read as one.
_ONLINE_DAY_RE = re.compile(
    rf"[\s,.;]*\b(?:(?:first|article|and)\s+|e-?)?published\s+online:?\s+(?:{MONTH}\s+\d{{1,2}}|\d{{1,2}}\s+{MONTH})(?![\w–-])(?!,?\s*(?:19|20)\d\d)",
    re.IGNORECASE,
)
# What is left of ``(doi:10.1098/rsbl.2009.0301)``, ``(published online March 29; doi:10.1136/bmj.n71)`` and, without
# what stands behind the entry, ``(published online March 29; accessed April 2, 2021)``.
_EMPTY_BRACKETS_RE = re.compile(r"\s*(?:\([\s,.;]*(?:\)|$)|\[[\s,.;]*(?:\]|$))")
# ``[Retracted] Wansink B, Payne CR. The joy of cooking too much``
_MARK_BEFORE_AUTHORS_RE = re.compile(r"^[\[(](?:retracted|withdrawn)(?: article)?[\])][\s:.]*", re.IGNORECASE)
_AHEAD_OF_PRINT_RE = re.compile(r"(?i)\b(?:e-?pub|online)\s+ahead\s+of\s+print\b")
_DATE = rf"(?:(?:19|20)\d\d,?\s+{MONTH}\s+\d{{1,2}}|\d{{1,2}}\s+{MONTH},?\s+(?:19|20)\d\d)(?!\d)"
# How a work was read, which belongs to no field and may stand anywhere: ``[Internet]``, ``[cited 2020 Jan 1]``,
# ``[2020-01-01]``, ``[Epub ahead of print]``, and the ``[J]`` and ``[J/OL]`` of GB/T 7714 behind a title.
_MEDIUM_RE = re.compile(
    r"\s*\[(?:(?i:(?:[a-z ]{1,20}\son\sthe\s)?internet|(?:serial\s)?online"
    r"|(?:cited|accessed|retrieved|viewed)\b[^\[\]]{0,40}|e-?pub\sahead\sof\sprint\b[^\[\]]{0,30})|\d{4}([-/.])\d{1,2}\1\d{1,2})\]"
    r"|\s?\[(?:[ACDGJMNPRSZ]|CP|DB|DS|EB)(?:/(?:CD|DK|MT|OL))?\](?=\s*(?:[.,]|//|$))"
    r"|(?:(?<=[\d.])|(?<=\d,))\s+(?i:(?:e-?pub|(?:published\s)?online)\sahead\sof\sprint)\b(?!,?\s\d)"
    # ``2019. Epub ahead of print 3 May 2019.``
    rf"|(?:(?<=\d)|(?<=\d[.,)])|(?<=\d\)\.))\s+(?i:e-?pub\sahead\sof\sprint)[,:]?\s{_DATE}"
)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_LOOKED_UP_RE = re.compile(r"(?i)\b(?:cited|accessed|retrieved|viewed)\b[^\[\];]{0,40}")
_ACCESS_DATE_BEHIND_UPDATE_RE = re.compile(r"(?i)(?<=\d)\s*;\s*cited\b[^\[\];]{0,40}(?=\])")
# What the address of a page has behind the DOI: ``https://www.frontiersin.org/articles/10.3389/fimmu.2019.01234/full``.
_PAGE_OF_DOI_RE = re.compile(r"/(?:full(?:-?text)?|abstract|e?pdf|html?|meta|summary)(?:\.\w{3,4})?$", re.IGNORECASE)
# The page of a version, ``biorxiv.org/content/10.1101/303255v2.full``; the DOI is that of all of them.
_OPENRXIV_VERSION_RE = re.compile(r"(?<=\d{6})v\d+(?:\.[\w.+-]*)?$")
_EMPHASIS_TAG_RE = re.compile(r"</?(?:i|em|b|strong|u|italic|bold|sub|sup)(?:\s[^<>]*)?/?>", re.IGNORECASE)
_EMPHASIS_RE = re.compile(r"(?<![\w*/.])(\*{1,3}|_{1,3})(?=[^\s*_])(.{1,1000}?)(?<=[^\s*_])\1(?![\w*])")

_YEAR_TOKEN_RE = re.compile(r"(?<!\d)((?:1[89]|20)\d{2})(?!\d)")
_WORD_RE = re.compile(r"[A-Za-z]{3,}")
_ACCESS_DATE_RE = re.compile(r"[\s.,;(\[]*\b(?i:accessed|cited|retrieved|viewed)\b[^;\[\]]{0,30}$")
# A segment that continues an author list after a break at an initial (``Knopman, D. S., & Scott``).
_AUTHOR_CONTINUATION_RE = re.compile(r"&|and\s|et\s+al\b|[JS]r\b|[^\W\d_](?:[.,]|-[A-Z]\b|$)")
_YEAR_AFTER_AUTHORS_RE = re.compile(
    rf"(?P<bracket>\(\s*)?(?<!\d)(?P<year>(?:1[89]|20)\d{{2}})[a-z]?(?(bracket)(?:\s*,\s*{MONTH}(?:\s+\d{{1,2}})?)?\s*\)|(?=\s*(?:[.;,)]|$)))"
)
_SEGMENT_BREAK_RE = re.compile(r"\.\s+|\.(?=[A-Z][a-z])|(?:(?<=[?!])|(?<=\w…))\s+")
_SEGMENT_STRIP = " .;,("
_SEGMENT_LEFT_STRIP = " .;,"
_ABBREVIATED_WORDS_RE = re.compile(r"(?![IVX]+$)[A-Z][A-Za-z]{0,19}(?: [A-Z][A-Za-z]{0,19}){0,2}")
_OPENING_QUOTE_RE = re.compile(r"""(?:^|(?<=[\s(]))(?P<mark>["“„«'‘])(?=\S)""")
_CLOSING_QUOTE_RE = re.compile(r"""(?P<mark>["”“»'’])(?:(?<=[.,?!…].)[.,;]?|[.,;])(?=\s|$)""")
_QUOTE_PAIRS = {'"': '"”', "“": '”"', "„": '“”"', "«": "»", "'": "'’", "‘": "’'"}
# ``(1983)`` or ``1983.`` right before the title.
_CLOSING_YEAR_RE = re.compile(
    rf"[(\[]?\b(?P<year>(?:1[89]|20)\d{{2}})[a-z]?(?:,?\s+{MONTH}(?:\s+\d{{1,2}})?)?[)\]]?[.,:;]?$"
)
_CLOSING_YEAR_WINDOW = 30
_AUTHOR_BLOCK_ENDS = ("", ".", ",")
_MIN_PROSE_WORDS = 3
_AUTHOR_BLOCK_END_RE = re.compile(r"(?:\b[A-Z][A-Z.\s-]{0,5}|\bet\s*al)$")
# ``Allen, G M; Walshe, M u. a.: Title``
_UND_ANDERE_RE = re.compile(r"\bu\.\s?a\.(?=\s*:)")
# ``Guzman, Maria G; Halstead, Scott B et al.: Dengue: a continuing global threat``
_ET_AL_COLON_RE = re.compile(r"(?P<authors>[^:]+\bet\s+al\.?):\s+")
_NOTE_RE = re.compile(r"^preprint\.\s+|\s*\[[^\[\]]*\]$|(?<=rxiv)\s+preprint$|[.,]\s*published online$", re.IGNORECASE)
_REMARK_WINDOW = 400
# ``K.A. Chan, M. Hauben, Title, J. Abbrev.``: names with their initials in front, and commas between all parts.
_SURNAME = (
    r"(?:(?:(?:a[lfv]|bin|d[aeiou]|das|del|della|de[nr]|dos|el|l[aeo]|te[nr]?|v[ao]n|zu[mr]?|y)[\s-]|[dl]['’]"
    r"|[^\W\d_a-z][\w'’-]*\s)){0,4}[^\W\d_a-z][\w'’-]*"
)
_INITIALS_FIRST_NAMES_RE = re.compile(
    rf"(?:(?:[^\W\d_a-z][a-z]?\.[\s-]?){{1,5}}{_SURNAME}(?:\s*(?:,|&|\band\b))+(?:\s+et\s+al\.?,?)?\s+)+"
)
# Not a journal name: a question, a quotation, a date, or a whole sentence.
_NO_JOURNAL_RE = re.compile(r'["“”?]|\((?:19|20)\d{2}\)|(?:\S+\s+){15}')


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
        authors_text: The author block as cited; with ``title`` and ``journal`` it is the text a record may divide
            differently (see :mod:`.readings`).
        original_title: Words in front of a bracketed translation, set aside by a reading (see :mod:`.readings`).
        remark: Text behind the place that is no known addition, and that nothing was compared with.
        bibliography: The entry without its identifiers, and ``afterword`` the end of it that belongs to no field.
        chapter: The entry divided in front of a book, when it cites a chapter or could cite one.
        book: The book, when the entry is read as a chapter of it; ``journal`` has it too.
        series: The name of a record's journal where the entry gives it as the series of the book, set by a reading.
        other_volume: The issue or the year that is cited as the volume of a journal without volumes of its own, set
            aside by a reading.
        unread: Text between the journal and the place that fits no field (see :mod:`.readings`).
        online: For an entry that says ``ahead of print``, the date it gives: ``2015-11-28``, or the year alone.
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
    authors_text: str = ""
    original_title: str = ""
    remark: str = ""
    bibliography: str = ""
    afterword: str = ""
    unread: str = ""
    chapter: Chapter | None = None
    book: str = ""
    series: str = ""
    other_volume: str = ""
    online: str = ""

    @property
    def unread_fields(self) -> tuple[str, ...]:
        """What every reference to an article has and this text was not seen to have.

        A search for such a reference may have looked for the wrong words, so
        finding nothing says little about the cited work.
        """
        misread = {"journal"} if _NO_JOURNAL_RE.search(self.journal) else set()
        return tuple(field for field in ("title", "journal", "year") if field in misread or not getattr(self, field))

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
            "unread_fields": list(self.unread_fields),
            **({"book": self.book} if self.book else {"possible_book": self.chapter.book} if self.chapter else {}),
        }


@dataclass(frozen=True, slots=True)
class _Fields:
    """The parts of one entry, as cited."""

    authors: str = ""
    title: str = ""
    journal: str = ""
    locator: Locator = field(default_factory=Locator)
    year: str = ""


def clean_reference_text(reference_text: str) -> str:
    """Normalize whitespace and hyphens, and remove one leading numbering marker and the marks of emphasis."""
    cleaned = plain_hyphens(REFERENCE_MARKER_RE.sub("", reference_text.strip(), count=1))
    return without_emphasis(re.sub(r"\s+", " ", cleaned).strip())


def without_emphasis(text: str) -> str:
    """Drop the marks of italics and bold: APA sets the volume in italics, Nature in bold.

    Only a pair around words is one: the ``*`` of ``HLA-B*27`` and the ``_`` of a DOI stay.
    """
    return _EMPHASIS_RE.sub(r"\2", _EMPHASIS_TAG_RE.sub("", text))


def fold_ascii(value: str) -> str:
    """Remove combining diacritics (``Müller`` -> ``Muller``) without lowercasing."""
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def parse_reference_text(reference_text: str, *, index: int) -> ParsedReference:
    """Extract verification fields from one already-validated reference entry."""
    cleaned = clean_reference_text(reference_text)
    if "%3c" in cleaned.casefold():
        # A doi.org link percent-encodes the angle brackets of a SICI DOI.
        cleaned = unquote(cleaned)
    if bare := _BARE_PMID_RE.fullmatch(cleaned):
        cleaned = f"PMID: {bare[1]}"
    # ``Erratum in: JAMA. 2020;323:389. doi: ...`` names the DOI of the erratum.
    doi_match = DOI_RE.search(cleaned, 0, notice_start(cleaned))
    doi = normalize_article_doi(_PAGE_OF_DOI_RE.sub("", doi_match.group(1))) if doi_match else ""
    if preprint_server_for_doi(whole := _OPENRXIV_VERSION_RE.sub("", doi)):
        doi = whole
    pmid_match = PMID_RE.search(cleaned)
    # Identifier text is not bibliographic author, journal, or date evidence.
    bibliography = _EMPTY_BRACKETS_RE.sub("", _URL_RE.sub("", PMID_RE.sub("", DOI_RE.sub("", cleaned))))
    bibliography = _MARK_BEFORE_AUTHORS_RE.sub("", _POSTED_RE.sub("", bibliography))
    bibliography = _MEDIUM_RE.sub("", _ACCESS_DATE_BEHIND_UPDATE_RE.sub("", bibliography))
    bibliography = _UND_ANDERE_RE.sub("et al.", bibliography.strip(" .;"), count=1)

    entry = _ACCESS_DATE_RE.sub("", without_afterword(bibliography))
    # Behind the place it is an addition like any other.
    dayless = _EMPTY_BRACKETS_RE.sub("", _ONLINE_DAY_RE.sub("", entry))
    bibliography = dayless + bibliography[len(entry) :]
    entry, remark = _set_aside_remark(dayless)
    parsed = ParsedReference(
        index=index,
        raw_text=reference_text,
        cleaned_text=cleaned,
        doi=doi,
        pmid=pmid_match.group(1) if pmid_match else "",
        remark=remark,
        bibliography=bibliography,
        afterword=bibliography[len(entry) :],
        chapter=read_chapter(entry),
    )
    if parsed.chapter and parsed.chapter.named:
        return as_chapter(parsed)
    parsed = _with_fields(parsed, _read_fields(entry))
    return replace(parsed, online=_online_date(cleaned, parsed.year)) if _AHEAD_OF_PRINT_RE.search(cleaned) else parsed


def _online_date(text: str, year: str) -> str:
    """The first full date of the cited year, as PubMed writes one (``2015-11-28``), or the year alone."""
    for date in re.findall(_DATE, _LOOKED_UP_RE.sub("", text)):
        month = "".join(filter(str.isalpha, date))[:3].casefold()
        day, found = sorted(re.findall(r"\d+", date), key=len)
        if month in _MONTHS and year in {"", found}:
            return f"{found}-{_MONTHS.index(month) + 1:02d}-{int(day):02d}"
    return year


def _with_fields(parsed: ParsedReference, fields: _Fields) -> ParsedReference:
    authors = parse_author_surnames(fields.authors)
    return replace(
        parsed,
        first_author=authors[0] if authors else "",
        authors=authors,
        year=fields.year,
        journal=fields.journal,
        volume=fields.locator.volume,
        issue=fields.locator.issue,
        first_page=fields.locator.first_page,
        last_page=fields.locator.last_page,
        title=fields.title,
        authors_text=fields.authors,
    )


def _set_aside_remark(text: str) -> tuple[str, str]:
    """Divide ``... Gut, 63(8), 1201-9. Key reference.`` behind its place, whatever the words behind it are.

    Only behind a year, a volume and a page, and only what is no place itself.
    """
    if _is_complete(read_place(text)):
        return text, ""
    for gap in reversed(list(re.compile(r"\s+").finditer(text, max(0, len(text) - _REMARK_WINDOW)))):
        entry, rest = text[: gap.start()], text[gap.end() :]
        if _is_complete(read_place(rest)):
            break
        if ends_in_place(entry) and _is_complete(read_place(entry)) and _read_fields(entry).year:
            return entry, rest.strip()
    return text, ""


def _is_complete(place: Place) -> bool:
    return bool(place.locator.volume and place.locator.first_page)


def _read_fields(bibliography: str) -> _Fields:
    """Divide one entry: by the quotation marks of its title, the year behind its authors, or the place at its end."""
    if (quoted := _parse_quoted_title(bibliography)) is not None:
        return quoted
    place = read_place(bibliography)
    if year := _year_after_authors(bibliography, place.start if place.found else len(bibliography)):
        return _parse_author_year(bibliography, year)
    locator, closing_year = place.locator, place.year
    if not closing_year and _YEAR_TOKEN_RE.fullmatch(locator.volume) and not (locator.issue or locator.first_page):
        # ``Eur Heart J 2019.``
        locator, closing_year = Locator(), locator.volume
    return _Fields(*_split_head(bibliography[: place.start]), locator, closing_year)


def as_article(parsed: ParsedReference) -> ParsedReference:
    """Read an entry that names a book as an article, as every other one is read first."""
    entry = parsed.bibliography[: len(parsed.bibliography) - len(parsed.afterword)]
    return replace(_with_fields(parsed, _read_fields(entry)), book="", series="")


def as_chapter(parsed: ParsedReference) -> ParsedReference:
    """Read an entry as the chapter of a book: authors, the year behind them and title, as in ``Lee J (2018) 'Sepsis'``."""
    if (chapter := parsed.chapter) is None:
        return parsed
    head, year = chapter.head, chapter.year
    if behind := _year_after_authors(head, len(head)):
        authors, title, year = head[: behind.start()], head[behind.end() :], behind["year"]
    else:
        # A year at the end of a title, ``... Pre-2008. In:``, is not the date when the book has one.
        closing = None if year else _CLOSING_YEAR_RE.search(head, max(0, len(head) - _CLOSING_YEAR_WINDOW))
        if closing and head[: closing.start()].endswith(("-", "–")):
            closing = None
        if closing:
            head, year = head[: closing.start()], closing["year"]
        # ``Harvey et al. 2018, in ...``: a chapter without its title.
        authors, title = (head, "") if closing and reads_like_names(head) else _authors_and_title(head)
    volume = chapter.volumes[-1] if chapter.volumes else ""
    place = Locator(volume, first_page=chapter.first_page, last_page=chapter.last_page)
    title = title.strip(_SEGMENT_STRIP + ")").strip("'\"‘’“”").strip(_SEGMENT_STRIP)
    fields = _Fields(authors.strip(_SEGMENT_STRIP), title, chapter.book, place, year)
    return replace(_with_fields(parsed, fields), book=chapter.book)


def _authors_and_title(head: str) -> tuple[str, str]:
    """Divide ``Authors. Title``, where no journal follows."""
    if opening := _OPENING_QUOTE_RE.search(head):
        return head[: opening.start()], head[opening.end() :]
    if names := _INITIALS_FIRST_NAMES_RE.match(head):
        return names[0], head[names.end() :]
    spans = _segment_spans(head)
    if not spans or _is_prose(_span_text(head, spans[0])):
        return "", head
    end = spans[_author_span_count(head, spans) - 1][1]
    return head[:end], head[end:]


def _year_after_authors(text: str, end: int) -> re.Match[str] | None:
    """The year of ``Authors (1983). Title`` and ``Authors, 1983. Title``: the first one, right after nothing but names.

    ``guidelines (2018) on heart failure`` has its year in the title.
    """
    block_end = min(end, _author_block_end(text))
    for match in _YEAR_AFTER_AUTHORS_RE.finditer(text):
        if match.start() > block_end:
            break
        if match["bracket"] or (match.start() and reads_like_names(text[: match.start()])):
            return match if _WORD_RE.search(text, match.end()) else None
    return None


def _author_block_end(text: str) -> int:
    """Start of the first segment that cannot continue the leading author list, which is the title.

    Sentence-like breaks inside a list of authors fall after an initial: ``Knopman, D. S., & Scott, D. A.``
    """
    later = _segment_spans(text)[1:]
    return next((start for start, end in later if not _AUTHOR_CONTINUATION_RE.match(text, start, end)), len(text))


def _parse_author_year(bibliography: str, anchor: re.Match[str]) -> _Fields:
    """Parse ``Authors (Year). Title. Journal, Vol(Issue), Pages`` styles."""
    authors = bibliography[: anchor.start()].strip(_SEGMENT_STRIP)
    body = bibliography[anchor.end() :].lstrip(" .,;:)")
    place = read_place(body, year_known=True)
    if place.found:
        body = body[: place.start]
    title, journal = _split_title_and_journal(body, _segment_spans(body))
    if title and not journal and place.found:
        title, journal = _split_at_last_comma(title)
        if not journal:
            # ``Title. (1886). Journal, 33(1), 28``: without an author the title comes first. The Cite button of PubMed
            # leaves out a translated title: ``Luo, L. M., & Zhu, H. (2013). Fa yi xue za zhi, 29(5), 330``.
            named = ET_AL_RE.search(authors) or all(name.form == "initials" for name in cited_names(authors))
            authors, title, journal = (authors, "", title) if named else ("", authors, title)
    return _Fields(authors, title, journal, place.locator, anchor["year"])


def _parse_quoted_title(text: str) -> _Fields | None:
    """Parse the styles that put the title in quotation marks, or ``None`` when no mark encloses a whole title.

    A title may hold quotation marks and apostrophes itself. The opening mark
    therefore has to follow the authors or the year, and the closing one is
    the last that ends a sentence or clause in front of a journal name.
    """
    for opening in _OPENING_QUOTE_RE.finditer(text):
        before = text[: opening.start()].rstrip()
        year = _CLOSING_YEAR_RE.search(before, max(0, len(before) - _CLOSING_YEAR_WINDOW))
        authors = before[: year.start()] if year else before
        if not year and (
            before[-1:] not in _AUTHOR_BLOCK_ENDS or _YEAR_TOKEN_RE.search(before) or not reads_like_names(authors)
        ):
            continue
        closings = [
            match
            for match in _CLOSING_QUOTE_RE.finditer(text, opening.end())
            if match["mark"] in _QUOTE_PAIRS[opening["mark"]]
        ]
        if not closings:
            continue
        closing = closings[-1]
        tail = text[closing.end() :]
        place = read_place(tail, year_known=year is not None)
        return _Fields(
            authors.strip(_SEGMENT_STRIP),
            text[opening.end() : closing.start()].strip().rstrip(".,;"),
            _trimmed(tail[: place.start]),
            place.locator,
            year["year"] if year else place.year,
        )
    return None


def _split_head(head: str) -> tuple[str, str, str]:
    """Divide ``Authors. Title. Journal``; a part that is not there is empty."""
    head = head.rstrip().removesuffix("(")
    if names := _INITIALS_FIRST_NAMES_RE.match(head):
        title, journal = _split_at_last_comma(head[names.end() :].strip(_SEGMENT_STRIP))
        return names[0].strip(_SEGMENT_STRIP), *((title, journal) if journal else ("", _trimmed(title)))
    if names := _ET_AL_COLON_RE.match(head):
        return names["authors"], *_split_title_and_journal(head, _segment_spans(head, names.end()))
    spans = _segment_spans(head)
    if not spans:
        return "", "", ""
    if len(spans) > 1 and _is_prose(_span_text(head, spans[0])):
        return "", *_split_title_and_journal(head, spans)
    count = _author_span_count(head, spans)
    authors = _span_text(head, (spans[0][0], spans[count - 1][1]))
    rest = spans[count:]
    if len(rest) == 1:
        return authors, "", _trimmed(head[slice(*rest[0])])
    return authors, *_split_title_and_journal(head, rest)


def _split_title_and_journal(text: str, spans: list[tuple[int, int]]) -> tuple[str, str]:
    """The last sentence is the journal; one sentence alone is the title."""
    if len(spans) <= 1:
        return (_span_text(text, spans[0]) if spans else ""), ""
    journal = len(spans) - 1
    # ``Proc. Natl Acad. Sci. USA`` is one journal, not four sentences.
    for index in range(journal - 1, 0, -1):
        if not _ABBREVIATED_WORDS_RE.fullmatch(text, *spans[index]):
            break
        journal = index
    title = text[spans[0][0] : spans[journal - 1][1]].strip()
    return title, _trimmed(text[spans[journal][0] : spans[-1][1]])


def _split_at_last_comma(text: str) -> tuple[str, str]:
    """Divide ``Title, Journal``, written without any other mark between the two."""
    title, comma, journal = text.rpartition(", ")
    return (title, _trimmed(journal)) if comma and journal[:1].isupper() else (text, "")


def _segment_spans(text: str, start: int = 0) -> list[tuple[int, int]]:
    """Split on sentence-like boundaries and return trimmed, non-empty spans."""
    raw_spans: list[tuple[int, int]] = []
    for separator in _SEGMENT_BREAK_RE.finditer(text, start):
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


def _author_span_count(text: str, spans: list[tuple[int, int]]) -> int:
    """How many leading segments are authors: initials (``Aldrete J. A.``) and ``& Name, D.`` go on the block."""
    count = 1
    while count < len(spans) and _AUTHOR_CONTINUATION_RE.match(text, *spans[count]):
        if is_initials(_span_text(text, spans[count])) and count + 1 < len(spans):
            start, end = spans[count + 1]
            if end - start > 1 and text[start].islower() and not _AUTHOR_CONTINUATION_RE.match(text, start, end):
                break  # ``E. coli`` opens the title.
        count += 1
    return count


def _is_prose(text: str) -> bool:
    """Whether a first segment is a title, because the entry names no author."""
    words = [word for word in NAME_WORD_RE.findall(text) if word[0].islower() and word not in NAME_PARTICLES]
    return len(words) >= _MIN_PROSE_WORDS and not _AUTHOR_BLOCK_END_RE.search(text)


def _trimmed(text: str) -> str:
    """The name of a journal without the marks around it and a note such as ``[Internet]``."""
    return _NOTE_RE.sub("", text.lstrip(_SEGMENT_LEFT_STRIP).rstrip(_SEGMENT_STRIP))


def _span_text(text: str, span: tuple[int, int]) -> str:
    """Return one trimmed segment (a leading parenthesis belongs to the text)."""
    return text[span[0] : span[1]].lstrip(_SEGMENT_LEFT_STRIP).rstrip(_SEGMENT_STRIP)
