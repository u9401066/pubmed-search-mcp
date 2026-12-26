"""A chapter of a book in a cited text: ``Title. In: Editor A, editor. Book. 2nd ed. Place: Publisher; 2018. p. 398-404.``

The parser of articles takes the publisher for the journal and the editors for a part of it. Here the entry is divided
in front of the book instead. Its editors or its edition say that it names a book (``(Eds.)``, ``, edited by``,
``In: ... 2nd ed.``), and such an entry is a :attr:`Chapter.named` one. The word "in" with nothing but pages does not: a
title may have it (``Work during COVID-19, in Italy``), and German styles put it in front of a journal
(``In: Pain 159 (2018), Nr. 11, S. 2414-2416``). All of this is a guess, so it never decides alone: every entry is also
read as an article, and :func:`.readings.read_against` takes from the chapter only what is said about the name of the
journal or the book. This module performs no I/O.
"""

from __future__ import annotations

import re
from typing import NamedTuple

from .authors import are_persons
from .locators import PAGE, PAGE_RANGE, first_page_token, last_page_token, read_place

_YEAR = r"(?<![\w–-])(?:1[89]|20)\d{2}(?![\w–-])"
# ``. In: ``, ``. En: ``, ``. In J. Smith (Ed.), ``, ``. in Book (eds Smith, J.) 1–9``, ``', in `` and ``2018, in ``. A quotation mark behind a space opens a title.
_IN_RE = re.compile(
    r"""(?:(?<=[.?!”’),])|(?<=[^\s(]["']))\s*(?:\bIn\b|\b(?:E[nm]|in)\b(?=:)|\bin\b(?=[^()]*\(eds?\.?\s)|(?<=[”’"',]\s)\bin\b)(?P<colon>:?)\s+"""
    # ``(Macro)Molecular ...``, ``2018 Annual Conference``, ``40th Annual Conference``, ``2023 45th Annual Conference``
    r"(?=[(\[]?(?:\d+(?:st|nd|rd|th)?\s+){0,2}[^\W\d_a-z])"
)
# MLA has no ``In``: ``“Title.” Book, edited by R. Smith``.
_QUOTED_IN_BOOK_RE = re.compile(
    r"""(?<=[.,?!][”"’'])(?P<colon>)\s+(?=[(\[]?[^\W\d_a-z][^.]*,\s(?i:edited\s+by|ed\.\s+by)\s)"""
)
_EDITORS_RE = re.compile(
    # ``(ED)`` is an emergency department, ``International ed. in English`` a journal.
    r"[\s,]*(?:(?P<bracketed>[(\[]\s*(?:[Ee]ds?\.?|(?i:editor(?:s|es)?|hrsg\.?|coord\.?|dir\.?))\s*[)\]])|\b(?:eds?\.(?!\s+[a-z])|(?i:editor(?:s|es)?)\b\.?|eds?(?=[,:]|\s+[^\W\d_a-z])|Hrsg\.))[\s.,:]*"
)
# ``Book, eds R. C. Roach and P. D. Wagner (New York, NY: Springer), 201–207``, as Frontiers prints it, or ``eds Roach R. C.``
_NAMES_FOLLOW = r"eds?\b\.?\s+(?=[^\W\d_a-z]\.|[^\W\d_a-z][\w'’-]+,?\s[^\W\d_a-z]\.)"
_EDITED_BY_RE = re.compile(
    rf"(?P<named>\s*[,.(\[]\s*(?i:edited\s+by|ed\.\s+by)\s)|(?P<with_names>\s*,\s*{_NAMES_FOLLOW})"
    r"|[\s,.(\[]*\b(?i:edited\s+by|ed\.\s+by|eds?\.\s+(?=[A-Z]\.))"
)
_EDITION_RE = re.compile(
    r"\b(?:\d{1,2}(?:st|nd|rd|th)|(?i:second|third|fourth|fifth|revised|rev\.?))\s+(?i:edn?|edition)\b"
)
_PAGES_RE = re.compile(rf"(?<!\w)(?i:pp?|pages?|s)\b\.?\s*(?P<pages>{PAGE_RANGE})(?![\w(])")
_PAGES_BEHIND_YEAR_RE = re.compile(rf"(?:{_YEAR})\s*[:;,.]\s*(?P<pages>{PAGE_RANGE})\W*$")
# ``In Cilia, 103–119. Cham: Springer``, but not the period in ``Health Trends, 2010-2015.``
_UNLABELLED_PAGES_RE = re.compile(
    rf",\s+(?!(?:(?:1[89]|20)\d\d\W+){{2}})(?P<pages>{PAGE}\s*[-–—]\s*{PAGE})(?=[.,;]\s|\W*$)"
)
# ``in Cilia (eds Smith, J. & Lee, K.) 103–119 (Springer, 2024)``
_PAGES_BEFORE_PUBLISHER_RE = re.compile(rf"\)\s*(?P<pages>{PAGE_RANGE})\s*\([^\W\d][^()]*,\s*{_YEAR}\)\W*$")
_PAGE_PATTERNS = (_PAGES_RE, _PAGES_BEHIND_YEAR_RE, _UNLABELLED_PAGES_RE, _PAGES_BEFORE_PUBLISHER_RE)
_VOLUME_RE = re.compile(r"(?<!\w)(?i:vol(?:ume)?|bd)\b\.?\s*(\d{1,4})(?!\w)")
_YEAR_RE = re.compile(_YEAR)
# ``Book, K. Müller and H. Sato, eds. (Springer), pp. 171-183``: only the publisher stands behind these editors.
_PUBLISHER_RE = re.compile(r"\([^\d()][^()]*\)\s*(?:[,.;:]|$)")
_BOOK_END_RE = re.compile(
    rf",\s*{_NAMES_FOLLOW}"
    r"|[.;]\s|\s+[(\[]|[(\[](?=\s*(?:\d|(?i:pp?|pages?|vol|eds?)\b))|,\s*(?:\d{1,2}(?:st|nd|rd|th)\b|(?i:pp?\b|pages?\b|vol\b|edited\b|second\b|third\b|rev))|,\s*(?=(?:1[89]|20)\d{2})|\.?$"
)
# ``Proc. IEEE Int. Conf. Robot. Autom., 2018, pp. 1-8``
_ABBREVIATED_END_RE = re.compile(r",|\s\(|$")
_MARKS = " \t.,;:'\"‘’“”"


class Chapter(NamedTuple):
    """The parts of a cited chapter; ``head`` holds its authors and title, and a year behind the authors."""

    head: str
    book: str
    year: str
    first_page: str
    last_page: str
    #: Every labelled volume, of the book or of its series.
    volumes: tuple[str, ...] = ()
    #: Whether the text itself names a book: by its editors or its edition.
    named: bool = False


def read_chapter(text: str) -> Chapter | None:
    """Divide an entry that cites a part of a book, or that may cite one; ``None`` when nothing in it says so."""
    openings = [*_QUOTED_IN_BOOK_RE.finditer(text), *_IN_RE.finditer(text)]
    for opening in sorted(openings, key=lambda found: found.end(), reverse=True):
        rest = text[opening.end() :]
        editions = [edition.span() for edition in _EDITION_RE.finditer(rest)]
        # The ``ed.`` of ``3rd ed.`` names no editor.
        editors = next(
            (
                found
                for found in _EDITORS_RE.finditer(rest)
                if not any(start < found.end() - 1 and found.start() < end for start, end in editions)
            ),
            None,
        )
        in_front = _book_before(rest, editors) if editors and not editors["bracketed"] else ""
        if in_front:
            editors = None
        edited_by = _EDITED_BY_RE.search(rest)
        pages = next(filter(None, (pattern.search(rest) for pattern in _PAGE_PATTERNS)), None)
        place = read_place(rest).locator
        # ``Biocomputing 2012, 2012, pp. 259-270``
        in_journal = bool(place.issue or (place.volume and not _YEAR_RE.fullmatch(place.volume)))
        named = bool(
            (opening["colon"] and (editors or edited_by or editions))
            or (editors and editors["bracketed"])
            or (edited_by and edited_by["named"] and not in_journal)
            or (edited_by and edited_by["with_names"])
        )
        if not named and (in_journal or not (editors or edited_by or editions or pages)):
            continue
        start = editors.end() if editors and not (edited_by and edited_by.start() <= editors.start()) else 0
        whole = in_front or rest[start : pages.start() if pages and pages.start() > start else None]
        # ``(Macro)Molecular Crowding`` opens with a bracket.
        end = (_ABBREVIATED_END_RE if whole.startswith("Proc. ") else _BOOK_END_RE).search(whole, 1)
        book = whole[: end.start() if end else len(whole)].strip(_MARKS).lstrip(") ")
        if not re.search(r"[^\W\d_]{3}", book):
            continue
        cited_pages = pages["pages"] if pages else ""
        years = _YEAR_RE.findall(f"{rest[: pages.start('pages')]} {rest[pages.end('pages') :]}" if pages else rest)
        first = first_page_token(cited_pages)
        return Chapter(
            text[: opening.start()].strip(),
            book,
            years[-1] if years else "",
            first,
            last_page_token(cited_pages),
            tuple(_VOLUME_RE.findall(rest)),
            named,
        )
    return None


def _book_before(text: str, editors: re.Match[str]) -> str:
    """The book in front of its editors, or ``""``: ``Book (Smith J, eds.)`` and ``Book, J. Smith, eds. (Springer)``.

    What stands in one bracket with ``ed.`` is no book, and may be a part of the name of a journal:
    ``Angewandte Chemie (International ed. in English)``.
    """
    front = text[: editors.start()]
    bracket = front.rfind("(")
    if bracket > front.rfind(")") and re.search(r"[^\W\d_]{3}", front[:bracket]):
        return front[:bracket]
    if not _PUBLISHER_RE.match(text, editors.end()):
        return ""
    names = (comma.start() for comma in re.finditer(",", front) if are_persons(front[comma.end() :]))
    return front[: next(names, None)]


__all__ = ["Chapter", "read_chapter"]
