"""What may stand behind a finished reference and still belong to it.

``Epub 2010 Mar 3.``, ``(Accessed: 3 March 2023)``, ``[Google Scholar]`` and
``Erratum in: Lancet. 2011;377:464.`` are no part of the place of an article
and no reference of their own. Two readers need the same answer: the parser,
which reads the place from the end of an entry, and the division of a list,
where anything else behind a finished reference is another one.

An addition is a closed form, so that a title is not taken for one: ``Free full
text`` is an addition, ``Free fatty acids and ...`` is a paper. This module
performs no I/O.
"""

from __future__ import annotations

import re

from .locators import MONTH, read_place

_YEAR = r"(?:1[89]|20)\d{2}"
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
# A date, but no number that opens a title: ``Published 2010 trials of ...``.
_DATE = (
    rf"(?:{_YEAR}(?=\s*(?:[-/.]\d|[.;,)\]]|$)|\s+{MONTH})|(?:{_DAY}\s+)?{MONTH}(?=[\s\d.,])"
    r"|\d{1,2}[/.-]\d{1,2}[/.-]\d)"
)
_LEAD = r"[\[(*_#†‡§\s]*"
_END = r"\s*(?:[.;|\])]|$)"
_NOTICE = (
    r"(?:partial\s+)?(?:retraction|retracted|erratum|errata|corrections?|corrected|corrigendum|comments?|commentary|"
    r"updated?|expression\s+of\s+concern|summary\s+for\s+patients|republished|reprint(?:ed)?|original(?:\s+report)?|"
    r"discussion|reply|response)(?:\s+and\s+(?:republished|reprinted))?(?:\s+(?:published|appears?|article|notice))*"
)
_JOURNAL_WORDS = r"(?-i:[A-Z])[^\W\d_]*\.?(?:\s+(?:(?-i:[A-Z])[^\W\d_]*\.?|of|and|the)){0,8}"
_ISSUE_DATE = rf"{_YEAR}(?:\s+{MONTH}(?:\s+{_DAY})?)?\s*[;:]"
# A notice that names another publication: with a colon, or in the short form ``Correction in N Engl J Med 2010;363:1``.
_NOTICE_OPENER = (
    rf"(?:(?:published\s+)?{_NOTICE}\s+(?:in|on|of|for|from|at|by|to)\s*:|(?:errat|corrigend)(?:um|a)\s+in\s"
    r"|published\s+(?:erratum|correction)\b|(?:correction|erratum|retraction)\s+appears?\s|in\s*:"
    rf"|(?:comment|correction|retraction|republished|reprint(?:ed)?)\s+(?:in|from)\s+{_JOURNAL_WORDS}\s+{_ISSUE_DATE})"
)
_LINK = (
    r"(?:(?:view|download)\s+)?(?:pubmed(?:\s+central)?|medline|cross\s?ref|google\s+scholar|scopus|web\s+of\s+science|"
    r"isi|cas|ads|mathscinet|ncbi|abstract|(?:free\s+)?full\s+text|pdf|doi|(?:pmc\s+)?(?:free\s+)?article|"
    r"free\s+pmc\s+article)\b"
)
_TYPE = (
    r"(?:systematic\s+)?review|letter|editorial|comment|guideline|meta-analysis|(?:(?:randomi[sz]ed|controlled|clinical|"
    r"pragmatic|comparative|multicent(?:er|re)|observational|validation|evaluation)\s+)+(?:trial|study)(?:,\s+phase\s+[iv]+)?|"
    r"case\s+reports?|historical\s+article|practice\s+guideline"
)
_LANGUAGE = (
    r"arabic|bulgarian|chinese|croatian|czech|danish|dutch|english|finnish|french|german|greek|hebrew|hungarian|italian|"
    r"japanese|korean|norwegian|persian|polish|portuguese|romanian|russian|serbian|slovak|spanish|swedish|turkish|ukrainian"
)
# A word or two that stand alone: links, the type and the language of an article, the state of its publication.
_LABELS = (
    rf"(?:(?:{_LINK}[\s,;|/®()\[\]]*)+|{_TYPE}|(?:{_LANGUAGE})(?:,\s+(?:{_LANGUAGE}))*|discussion|quiz|passim|in\s+press|forthcoming|preprint|e-?book|"
    r"print|web|internet|(?:advance\s+)?online(?:\s+publication)?|open\s+access|retracted|withdrawn|"
    rf"ahead\s+of\s+print|no\s+abstract\s+available){_END}"
)
#: What may stand between a title and its journal, and only alone: ``[Article in German]``, ``[Internet]``, ``. Review.``
TITLE_NOTE_RE = re.compile(
    rf"[^\w:,–—-]*(?:[\[(](?:(?:article\s+)?in\s+)?(?:{_LANGUAGE})(?:[\s,;]+[a-z]+){{0,3}}[\])]|\[(?:internet|online|preprint|{_TYPE})\]"
    rf"|\[(?:e-?pub|published\s+online)[^\]]*\]|(?<=[.?!)\]])\s+(?:review|editorial|preprint)\.)[\s.]*",
    re.IGNORECASE,
)
_ADDITIONS = (
    # When and where it was published or read online.
    rf"e-?pub\b|(?:e-?)?(?:collection|print)\s+{_DATE}|published\s+by\b",
    rf"(?:first\s+)?published\s+(?:online|electronically|ahead|first|in\s+final|{_DATE})",
    rf"online\s+(?:ahead|first|now|version|publication|{_DATE})",
    r"available\s*(?::|(?:at|from|online|via|on|in\s+pmc)\b(?!-))",
    rf"(?:last\s+|date\s+)?(?:accessed|retrieved|cited|viewed)\b(?:[:,]?\s*(?:on\b|from\b|by\b|date\b|{_DATE})|{_END})",
    r"preprint\s+at\b",
    # Identifiers and what databases print behind a reference; Doi is a surname too.
    r"doi\s*(?::|\.org|10\.)|https?:|www\.|pmc?id\b|pmc\s?\d|is[bs]n\b|arxiv:|pii\s*:|nct\d+[\s.\])]*$",
    r"(?:pubmed|medline)\s*(?::|pmid|-|citation)|indexed\s+for\s+medline",
    r"free\s+(?:full\s+text|(?:pmc\s+)?article|pdf|access)\b",
    r"(?:article\s+)?in\s+[a-z]+(?:[,;]\s*(?:with\s+)?(?:[a-z]+\s+)?(?:abstract|summary))?\s*[\])]",
    r"(?:discussion|quiz)\s+[a-z]?\d|author(?:s?['’]?s?)?\s+(?:reply|response)\b",
    # Notes, printed with the article or by the author of the list.
    r"note\s*:|presented\s+(?:in\s+part\s+)?at\b|cited\s+by\s+\d",
    rf"©|copyright\s*(?:©|\(c\)|by\b|{_YEAR})|all\s+rights\s+reserved|clinicaltrials\.gov\s+(?:id|n)|trial\s+registration\s*:",
    r"(?:shared|joint|equal|co-?)[\s-]*(?:first|senior|contribut)\w*",
)
# A remark about the paper; a title can open with the same words.
_REMARK = (
    r"(?:the\s+authors?\b(?!['’])|(?:this|these)\s+(?:[\w-]+\s+){0,3}?(?:study|studies|trials?|reviews?|papers?|articles?|reports?|analysis|"
    r"meta-analysis|guidelines?|work|book|chapter)\b|(?:level\s+of\s+evidence|evidence\s+level)\b|"
    r"suppl(?:ement(?:ary|al)?)?\s+(?:material|data|information|appendix|table|figure|fig|file)s?\b)"
)
NOTICE_RE = re.compile(_LEAD + _NOTICE_OPENER, re.IGNORECASE)
LABEL_RE = re.compile(_LEAD + _LABELS, re.IGNORECASE)
_TYPE_RE = re.compile(rf"\s*{_LEAD}(?:{_TYPE}){_END}", re.IGNORECASE)
REMARK_RE = re.compile(_LEAD + _REMARK, re.IGNORECASE)
ADDENDUM_RE = re.compile(rf"{_LEAD}(?:{'|'.join((_NOTICE_OPENER, _LABELS, *_ADDITIONS, _REMARK))})", re.IGNORECASE)
# ``Lubis LD,`` and ``Lubis, L. D.,``
NAME = (
    r"(?:[a-z]{1,4}['’ ]){0,2}[^\W\d_a-z][\w'’-]+(?:[ -][^\W\d_a-z][\w'’-]+)?"
    r"(?:,\s(?:[^\W\d_a-z]\.[ -]?){1,4}|\s[^\W\d_a-z]{1,4}(?=[,.;:]|\set\sal\b))"
)
# What follows the place that a notice names: its identifier, and another place (``Jones B. J Urol. 2011;185:12-3.``).
_NOTICE_DOI_RE = re.compile(r"\s*doi:\s*\S+", re.IGNORECASE)
_NEXT_PLACE_RE = re.compile(
    rf"\s+(?:{NAME}(?:,\s*{NAME})*(?:,?\s*et\s+al)?\.\s+)?[^\W\d_a-z][^.:;]{{1,60}}\.?\s+{_ISSUE_DATE}[^.\s]*\.(?=\s|$)"
)
# Letters printed with the article follow its pages without a new sentence.
_PRINTED_WITH_RE = re.compile(r"(?<=\d)(?:\s*[;,.]\s*(?i:discussion|author reply|quiz|passim)|\s+(?:passim|contd))\b")
_GAP_RE = re.compile(r"\s+")
# A page or an identifier (``162-169.``, ``e479``, ``710523p1.``, ``115:E4AC.``), also with the year behind it (``403 (1990).``).
_PLACE_END_RE = re.compile(
    r"(?:\d[A-Za-z]?|\d[:,]\s*E[\dA-Z]{3}|(?:\bpp?\.|[,:])\s*[ivxlc]{1,7}(?:\s*[–-]\s*[ivxlc]{1,7})?)[\s.,;)\]*_”\"]*$"
)
# MLA ends with the whole date: ``vol. 15,4 e1008097. 11 Apr. 2019,``.
_YEAR_END_RE = re.compile(
    rf"(?P<before>.?.)[\s,;(]+(?<!pp\. )(?<!: )(?:(?:{_DAY}\s+)?{MONTH}\s+)?{_YEAR}[a-z]?[\s.,;)\]]*$"
)
_YEAR_RE = re.compile(rf"(?<!\d){_YEAR}(?!\d)")
_SENTENCE_END_RE = re.compile(r"[\]).]+(?=\s|$)")
_AFTERWORD_WINDOW = 600


def ends_in_place(text: str) -> bool:
    """Whether a text ends where a reference can end: with a page or an identifier.

    A year alone ends the authors in many styles, and the title follows: ``Lee, J. (2025). Reply to: ...``.
    """
    start = max(0, len(text) - 36)
    if year := _YEAR_END_RE.search(text, start):
        return any(map(str.isdigit, year["before"]))
    return _PLACE_END_RE.search(text, start) is not None


def _first_behind_a_place(pattern: re.Pattern[str], text: str, start: int, end: int) -> int:
    """The first gap between a place and *pattern*; *end* when there is none."""
    for gap in _GAP_RE.finditer(text, start, end):
        if pattern.match(text, gap.end()) and ends_in_place(text[: gap.start()]):
            return gap.start()
    return end


def _is_whole_place(text: str) -> bool:
    """Whether a text ends with more than one number of a place: ``COVID-19`` and ``SURMOUNT-4`` are title words."""
    place = read_place(text)
    return sum(map(bool, (place.year, place.locator.volume, place.locator.issue, place.locator.first_page))) > 1


def afterword_start(text: str) -> int:
    """Where the additions behind the place of an entry begin; the end of the text when there are none."""
    start = max(0, len(text) - _AFTERWORD_WINDOW)
    end = printed.start() if (printed := _PRINTED_WITH_RE.search(text, start)) else len(text)
    while (found := _first_behind_a_place(ADDENDUM_RE, text, start, end)) < end:
        # ``Tailgut cyst: 2 case reports.``: a type of article is an addition only behind a closed sentence.
        if _is_whole_place(text[:found]) and not (text[found - 1].isalnum() and _TYPE_RE.match(text, found)):
            return found
        start = found + 1
    return end


def notice_start(text: str) -> int:
    """Where a notice that names another publication begins; the end of the text when there is none."""
    return _first_behind_a_place(NOTICE_RE, text, 0, len(text))


def without_afterword(text: str) -> str:
    """Drop what follows the place of an entry, unless only that part has a year."""
    end = afterword_start(text)
    return text[:end] if _YEAR_RE.search(text, 0, end) else text


def notice_end(text: str) -> int:
    """Where the publications end that a notice at the start of *text* names: behind the last sentence with a year."""
    year = _YEAR_RE.search(text)
    sentence = _SENTENCE_END_RE.search(text, year.end()) if year else None
    if sentence is None:
        return len(text)
    end = sentence.end()
    while found := _NOTICE_DOI_RE.match(text, end) or _NEXT_PLACE_RE.match(text, end):
        end = found.end()
    return end
