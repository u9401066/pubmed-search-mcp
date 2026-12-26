"""Reading a reference with the record that it may cite.

No punctuation says for certain where the parts of an entry begin: styles put them in any order, a title may contain
a period or a whole citation, and a journal name may too. So the parser (:mod:`.parsing`) only guesses, which is good
enough to find candidates. The comparison with a candidate starts from the record instead: its title, its journal, its
authors and its place are looked up in the cited text, whatever stands between them. A name or a number counts once,
and only where the text allows its role: volume, issue and pages keep their order.

What is left over decides. Nothing left is no contradiction. A leftover that stands where a field has to be is that
field, cited wrongly; there the guess of the parser helps to name it. Known additions are dropped, other words behind
the place are quoted as a remark, and what fits no field is ``unread``. A reading only divides the text; whether its
parts are right is for :mod:`.matching` to say. This module performs no I/O.
"""

from __future__ import annotations

import re
from dataclasses import replace
from functools import lru_cache
from itertools import islice
from typing import TYPE_CHECKING, Any

from pubmed_search.shared.article_identity import normalize_article_doi

from .afterword import ADDENDUM_RE, LABEL_RE, TITLE_NOTE_RE
from .authors import are_persons, is_author, names_group, parse_author_surnames, read_names, reads_like_names
from .chapters import read_chapter
from .locators import DATE_RE, MONTH, Locator, issue_key, read_place
from .matching import (
    COCHRANE_DATABASE,
    PREPRINT_RE,
    SERVER_RE,
    article_title_similarity,
    build_comparison,
    folded_word,
    is_cochrane_review,
    is_journal_name,
    is_on_server,
    is_translated,
    name_key,
    online_year,
    record_titles,
    same_words,
)
from .parsing import as_article, as_chapter
from .places import match_place

if TYPE_CHECKING:
    from collections.abc import Iterator

    from .chapters import Chapter
    from .parsing import ParsedReference

_WORD_RE = re.compile(r"[^\W_]+|[&×]")
# A journal and its volume may touch: ``Cell19, 593`` and ``Acta Cryst. D73, 469``.
_NAME_PART_RE = re.compile(r"[^\W\d_]+|\d+|&")
_CLAUSE_BREAK_RE = re.compile(r"[.?!…:;]\s+|\bet\s+al\b|,\s+(?=[A-Z])|[\"“”«»]|\s\[")
_MAX_OCCURRENCES = 3
_MAX_DATES = 5
_PLACE_AND_YEAR = ("year", "volume", "issue", "first_page", "last_page")
# The fields whose boundaries are in doubt.
_DIVIDED_FIELDS = ("title", "journal", "first_author")
_MARKS = " \t.,;:?!\"'“”‘’«»„/|–—-"
_BRACKETS = "()[]"
_YEAR = r"(?P<year>(?:1[89]|20)\d{2})[a-z]?"
# ``(1983)``, ``1983.`` or ``1983`` between the authors and the title, whoever the authors are, and behind a title.
_CLOSING_YEAR_RE = re.compile(
    rf"[\s,.;:]*[(\[]?(?<![\w-]){_YEAR}(?:,?\s+{MONTH}(?:\s+\d{{1,2}})?)?\s*[)\]]?[\s.,:;]*[\"'“‘«„\[]*\s*$"
)
#: From 2015 on PubMed gives the volume of the series itself, 9351 and higher.
_SERIES_VOLUME_DIGITS = 4
_YEAR_BEHIND_RE = re.compile(rf"[\s.,;:]*[(\[]?{_YEAR}(?:,?\s+{MONTH}(?:\s+\d{{1,2}})?)?[)\]]?(?=[\s.,:;]|$)")
_PLACE_START_RE = re.compile(
    rf"[(\[]?(?<!\w)(?:(?i:vol(?:ume)?|bd|nos?|pp?|suppl(?:ement)?)\b\.?\s*)?[^\W\d_]*\d|\b{MONTH}\s+\d|$"
)
_CLOSING_BRACKET_RE = re.compile(r"[\s.]*\)")
_PLACE_RE = re.compile(r"\d\W+\d")
_NUMBER_RE = re.compile(r"\d+")
# What a volume counts that PubMed may not: ``Lecture Notes in Computer Science, vol``, ``LNCS, vol``, ``MICCAI 2009 (Vol``.
_OTHER_VOLUME_RE = re.compile(
    r"\b(?:Lecture\s+Notes\s+in\s+[^\W\d_]+(?:\s+[^\W\d_]+)?|LN(?:CS|AI|BI)|[A-Z][A-Za-z-]*[A-Z]\s+(?:19|20)\d{2})"
    r"\W*\b(?i:vol(?:ume)?)\b\.?\s*(?P<volume>\d{1,5})(?!\w)"
)
# The cover page of a Cochrane review prints ``Title (Review)``.
_REVIEW_LABEL_RE = re.compile(r"\s*\(\s*review\s*\)[\s.]*$", re.IGNORECASE)
_REST_OF_SERVER = frozenset({"", "at", "electronic journal"})
_PREPRINT_AT_RE = re.compile(r"^\W*preprint\s+at\b", re.IGNORECASE)
# ``Viruses. 2022;14(3). Preprint: medRxiv 10.1101/...`` names the preprint of an article beside its journal.
_PREPRINT_BESIDE_RE = re.compile(r"\bpreprint\s*:", re.IGNORECASE)
# ``Title. arXiv preprint``, ``Title [Preprint``, ``Title (Preprint)`` and ``Title. Preprint at``
CLOSING_NOTE_RE = re.compile(rf"(?:\W+(?:{SERVER_RE.pattern}|preprint(?:\s+at)?)\b)+\W*$", re.IGNORECASE)
# ``CD006173``, ``e2421832``, ``g7594``: no issue has such a number.
_ARTICLE_NUMBER_RE = re.compile(r"[^\W\d_]+\d{3,}")
_PAGE_FOLLOWS_RE = re.compile(r"\d\s*:\s*$")
_BOOK_RE = re.compile(r"[\W_]*\b[Ii]n\b")
# What names the whole that a title is a part of, and not more of the title: ``. In: Goodman's Book``, ``, in: Cancer``,
# ``,” in International Conference on ...``.
_IN_RE = re.compile(r"[\W_]*\b(?:In\b:?|in:|E[nm]:|in(?=[\W_]*$)|(?<=[”\"’]\s)in\b)")
# The parts of a place that may be the wrong ones, the likeliest first.
_ONE_ERROR = tuple(frozenset(parts.split()) for parts in ("issue", "last_page", "first_page", "volume", "volume issue"))


def read_against(parsed: ParsedReference, article: dict[str, Any]) -> ParsedReference:
    """The division of the cited text that agrees best with a record.

    When the whole title of the record stands in the text, its place tells where every other part is. Without it the
    journal does, and the reading of the parser is a candidate too.

    An entry that cites or may cite a chapter is read as an article all the same. The chapter only replaces what that
    reading says about the journal, and only while nothing shows that the cited name is one of a journal: the record
    does not have it, the text gives no issue, and PubMed was not found to know it (``container``). A title that goes
    on behind the "in" (``Work during COVID-19, in Italy``) stays whole.
    """
    parsed = _with_recorded_doi(parsed, str(article.get("doi") or ""))
    if article.get("book_accession") or not parsed.chapter:
        reading = _as_article(parsed, article)
    else:
        reading = _article_or_chapter(parsed, parsed.chapter, article)
    if is_cochrane_review(article) and not any(map(_REVIEW_LABEL_RE.search, record_titles(article))):
        reading = replace(reading, title=_REVIEW_LABEL_RE.sub("", reading.title))
    if is_on_server(article) and not _PREPRINT_BESIDE_RE.search(f"{parsed.journal} {parsed.unread}"):
        reading = _as_on_server(reading, article)
    reading = _with_yearly_volume(_with_issue_for_page(reading, parsed, article), article)
    return _without_other_volume(reading, article)


def _as_on_server(reading: ParsedReference, article: dict[str, Any]) -> ParsedReference:
    """Leave out what only says that a preprint is one: ``bioRxiv [Preprint]``, ``Preprint at medRxiv``, ``Title (Preprint)``.

    The name of another server stays, and so does one that the record of the preprint does not have.
    """
    server, cited, title = str(article.get("journal") or ""), reading.journal, reading.title
    if named := SERVER_RE.findall(cited.casefold()):
        is_right = any(name in server.casefold() for name in named)
    else:
        # ``Preprint at JMIR Preprints``, ``Authorea Preprints``, and ``Preprint at`` in front of the DOI.
        names = [_PREPRINT_AT_RE.sub("", cited), PREPRINT_RE.sub("", cited)]
        is_right = not name_key(names[-1]) or any(is_journal_name(name, article) for name in names)
    # ``Preprint`` and ``at Preprints.org``, ``SSRN`` and ``Electronic Journal``
    says_no_more = PREPRINT_RE.sub("", reading.unread).strip(_MARKS).casefold() in _REST_OF_SERVER and all(
        name in server.casefold() for name in SERVER_RE.findall(reading.unread.casefold())
    )
    if not any(map(CLOSING_NOTE_RE.search, record_titles(article))):
        title = CLOSING_NOTE_RE.sub("", title)
    return replace(
        reading,
        journal=server if cited and is_right else cited,
        title=title,
        unread="" if says_no_more else reading.unread,
    )


def without_review_label(parsed: ParsedReference) -> ParsedReference:
    """Leave the "(Review)" behind the title of a cited Cochrane review out of what is searched.

    PubMed does not have it there, but in the title of a short version in another journal.
    """
    if not is_journal_name(parsed.journal, COCHRANE_DATABASE):
        return parsed
    return replace(parsed, title=_REVIEW_LABEL_RE.sub("", parsed.title))


def _article_or_chapter(parsed: ParsedReference, cited: Chapter, article: dict[str, Any]) -> ParsedReference:
    """Read an entry that cites or may cite a chapter as what it is."""
    reading = _as_article(as_article(parsed) if parsed.book else parsed, article)
    container, comparison = article.get("container") or {}, build_comparison(reading, article)
    if re.fullmatch(_YEAR, reading.volume) and not comparison["volume"]:
        # ``In GeNeDis 2022 (pp. 485-489)``: the year of a book or a meeting.
        reading = replace(reading, volume="")
    chapter = _as_chapter(parsed, article)
    # ``In CVPR (pp. 10423-10431). IEEE.``: each reading finds a place that the other one misses.
    reading, chapter = _completed(reading, chapter), _completed(chapter, reading)
    if "journal" in container:
        return replace(reading, chapter=None)
    journal = ""
    if cited.named:
        # The journal of the record beside a book is the series of that, unless Crossref has the work as an article.
        journal = _journal_in_place_of_book(parsed, article) or (chapter.series if container.get("is_article") else "")
        is_article = bool(comparison["journal"] and journal)
    else:
        # A book has no issue: ``In: Annals of Surgery 51.4 (2010)`` is a wrong journal.
        is_article = not chapter.title or bool(comparison["journal"] or comparison["issue"])
    if is_article and journal and reading.unread and not chapter.unread:
        # ``in Adv. Exp. Med. Biol., Vol. 903, eds R. Roach and P. Hackett (Boston, MA: Springer), 247–258``
        return replace(chapter, journal=journal, book="", series="")
    if is_article or article_title_similarity(chapter.title, article) < article_title_similarity(
        reading.title, article
    ):
        return reading
    return replace(chapter, journal=journal, book="", series="") if journal else chapter


def _with_issue_for_page(reading: ParsedReference, parsed: ParsedReference, article: dict[str, Any]) -> ParsedReference:
    """Read the last number of a place without a page as the issue, when its marks (*parsed*) show no page.

    In ``2004;1(1).`` the brackets say so. The first page of the record and a number that no issue has stay the page in
    brackets, too: ``2015;350(g7594).`` In ``2010;4.`` for ``2010;(4):MR000013`` PubMed has no volume that the number
    could be. It is the issue then if it is that of the record or the year, and always in the Cochrane Database, whose
    pages open with letters.
    """
    last = reading.first_page
    if not last or parsed.first_page:
        return reading
    if last == parsed.issue:
        # ``9(9)`` was read as an issue and a page.
        in_brackets = replace(reading, volume=reading.volume or reading.issue, issue=last, first_page="")
        if build_comparison(in_brackets, article)["issue"]:
            return in_brackets
        is_page = build_comparison(reading, article)["first_page"] or _ARTICLE_NUMBER_RE.fullmatch(last)
        return reading if is_page else in_brackets
    if article.get("volume") or reading.volume or reading.issue or last != parsed.volume:
        return reading
    known = issue_key(last) == issue_key(article.get("issue") or "") or last == str(article.get("year") or "")
    return replace(reading, issue=last, first_page="") if known or is_cochrane_review(article) else reading


def _with_yearly_volume(reading: ParsedReference, article: dict[str, Any]) -> ParsedReference:
    """Read the number that stands for the volume of a journal that counts its issues by the year.

    PubMed has the year as such a volume, ``2013;2013(3)``, or none, and citations often give the issue: ``2013;3``. Of
    the Cochrane Database PubMed itself has all three, ``2016;2016(4)``, ``2016;4(4)`` and ``2014;(4)``, and the issue
    as the volume alone, ``2015;8``. A number that is neither the year nor the issue of the record stays the volume, and
    a lone one that is the year is no issue.
    """
    cited, issue, year = reading.volume, issue_key(article.get("issue") or ""), str(article.get("year") or "")
    recorded = str(article.get("volume") or "")
    if not recorded:
        if cited or reading.issue != year or issue_key(year) == issue:
            return reading
        return replace(reading, volume=year, issue="")
    if not cited or cited == recorded:
        return reading
    if cited == year and not issue and is_cochrane_review(article):
        return replace(reading, volume=reading.issue, issue="", other_volume=cited)
    if not issue:
        return reading
    if recorded == year and issue_key(cited) == issue and issue_key(reading.issue or cited) == issue:
        return replace(reading, volume="", issue=reading.issue or cited, other_volume=cited)
    if cited == year and issue_key(recorded) == issue and is_cochrane_review(article):
        return replace(reading, volume="", other_volume=cited)
    return reading


def _without_other_volume(reading: ParsedReference, article: dict[str, Any]) -> ParsedReference:
    """Leave out a volume that does not count what the record's volume counts.

    PubMed numbers the MICCAI meetings itself until 2014, while citations give the volume of ``Lecture Notes in
    Computer Science``. The title of a book may hold a number, too: ``COVID-19``, ``Translational Medicine, Volume 19``.
    """
    recorded = str(article.get("volume") or "")
    if not reading.volume or reading.volume == recorded:
        return reading
    books = (article.get("container") or {}).get("books") or ()
    if any(reading.volume in _NUMBER_RE.findall(title) for title in books):
        return replace(reading, volume="")
    other = _OTHER_VOLUME_RE.search(reading.bibliography)
    if other is None or len(recorded) >= _SERIES_VOLUME_DIGITS or other["volume"] == recorded:
        return reading
    return replace(reading, volume="", issue="" if other["volume"] in reading.issue else reading.issue)


def _completed(parsed: ParsedReference, other: ParsedReference) -> ParsedReference:
    missing = {field: getattr(other, field) for field in _PLACE_AND_YEAR if not getattr(parsed, field)}
    if parsed.first_page:
        missing.pop("last_page", None)
    return replace(parsed, **missing)


def _journal_in_place_of_book(parsed: ParsedReference, article: dict[str, Any]) -> str:
    """The name of a record's journal where the book stands, and not beside it as the series of the book."""
    if (chapter := read_chapter(parsed.bibliography)) is None:
        return ""
    behind = parsed.bibliography[len(chapter.head) :]
    book = chapter.book.rstrip(" 0123456789" + _MARKS + _BRACKETS)
    at = behind.find(book)
    spans = _journal_spans(behind, article)
    return next((behind[start:end] for start, end in spans if start <= at and at + len(book) <= end), "")


def _as_article(parsed: ParsedReference, article: dict[str, Any]) -> ParsedReference:
    readings = list(_around_title(parsed, article))
    if not readings or article.get("book_accession"):
        readings += [*_around_journal(parsed, article), parsed]
    if len(readings) == 1:
        return readings[0]
    comparisons = [build_comparison(reading, article) for reading in readings]
    agreeing = [sum(comparison[field] is True for field in _DIVIDED_FIELDS) for comparison in comparisons]
    return readings[agreeing.index(max(agreeing))]


def _as_chapter(parsed: ParsedReference, article: dict[str, Any]) -> ParsedReference:
    """Read a chapter: its marks show the book and the place, the record where the authors end, and the series.

    PubMed names the series of a book as the journal, so the record does not say where the book stands in the text.
    """
    if (chapter := read_chapter(parsed.bibliography)) is None:
        return parsed
    parsed, head = as_chapter(parsed), chapter.head
    for start, end in islice(_title_spans(head, tuple(record_titles(article))), 1):
        reading = _with_authors(parsed, head[:start], article)
        behind = _YEAR_BEHIND_RE.sub("", head[end:], count=1).rstrip(_MARKS + _BRACKETS)
        title = f"{reading.title}{head[start:end]}{behind}"
        parsed = replace(reading, title=title, year=parsed.year or reading.year)
    behind = parsed.bibliography[len(head) :].partition(chapter.book)[2]
    start, end = next(_journal_spans(behind, article), (0, 0))
    volume = str(article.get("volume") or "")
    return replace(
        parsed, series=behind[start:end], volume=volume if volume in chapter.volumes else "".join(chapter.volumes[-1:])
    )


def _with_recorded_doi(parsed: ParsedReference, doi: str) -> ParsedReference:
    """Read the DOI as the record has it: ``10.1580/1080-6032(1996)007[0133:batotm]2.3.co;2`` ends where no other does."""
    rest = doi[len(parsed.doi) :]
    if not (parsed.doi and rest and doi.casefold().startswith(parsed.doi)):
        return parsed
    if not re.search(rf"{re.escape(doi)}(?!\w)", parsed.cleaned_text, re.IGNORECASE):
        return parsed
    bibliography, afterword, remark = (
        re.sub(re.escape(rest), "", part, flags=re.IGNORECASE)
        for part in (parsed.bibliography, parsed.afterword, parsed.remark)
    )
    return replace(
        parsed, doi=normalize_article_doi(doi), bibliography=bibliography, afterword=afterword, remark=remark
    )


def _around_title(parsed: ParsedReference, article: dict[str, Any]) -> Iterator[ParsedReference]:
    text = parsed.bibliography
    for start, end in islice(_title_spans(text, tuple(record_titles(article))), _MAX_OCCURRENCES):
        front, behind = text[:start], text[end:]
        named = next(_journal_spans(front, article), None)
        if named and _PLACE_RE.search(front, named[1]) and next(_journal_spans(behind, article), None) is None:
            # ``Smith J. Lancet 2001;357:12-9. The title.``
            front, behind = front[: named[0]], f". {front[named[0] :]} ; {behind}"
        reading = _with_authors(parsed, front, article)
        yield _with_journal(replace(reading, title=f"{reading.title}{text[start:end]}"), behind, article)


def _around_journal(parsed: ParsedReference, article: dict[str, Any]) -> Iterator[ParsedReference]:
    """The reading in which the journal stands right in front of the place of the record, for a text without its title."""
    text = parsed.bibliography
    for start, end in _journal_spans(text, article):
        reading = _with_place(
            replace(_with_authors(parsed, text[:start], article, titled=False), journal=text[start:end]),
            text[end:],
            article,
        )
        if (reading.volume or reading.first_page) and not reading.unread:
            yield replace(reading, title=reading.title.strip(_MARKS))
            return


def _title_spans(text: str, titles: tuple[str, ...]) -> Iterator[tuple[int, int]]:
    """Where a title stands in a text, whatever its punctuation, spacing and notation."""
    letters, starts, ends = _letters(text)
    for title in titles:
        wanted = _letters(title)[0]
        found = letters.find(wanted) if wanted else -1
        while found >= 0:
            if found in starts and found + len(wanted) in ends:
                span = starts[found], ends[found + len(wanted)]
                if same_words(text[slice(*span)], title):
                    yield span
            found = letters.find(wanted, found + 1)


@lru_cache(maxsize=512)
def _letters(text: str) -> tuple[str, dict[int, int], dict[int, int]]:
    """The folded letters of a text, and the place in the text of each one that opens or closes a word."""
    starts, ends = {}, {}
    letters: list[str] = []
    count = 0
    for word in _WORD_RE.finditer(text):
        starts[count] = word.start()
        letters.append(folded_word(word[0]))
        count += len(letters[-1])
        ends[count] = word.end()
    return "".join(letters), starts, ends


def _with_authors(
    parsed: ParsedReference, text: str, article: dict[str, Any], *, titled: bool = True
) -> ParsedReference:
    """Read what stands in front of a title: authors and a year, and words that open another title.

    Without the title of the record (*titled*) the cited title itself stands behind the authors.
    """
    # Where the names end that are not the record's, only the parser can tell.
    block = len(parsed.authors_text) if text.startswith(parsed.authors_text) else 0
    names, end = read_names(text, article, block=len(text) if titled else block)
    # No name follows a colon: ``Bloch EM, Krause PJ: Persistence of Babesia Infection in Humans``.
    if block < end or (end and (text[:end].rstrip().endswith(":") or not reads_like_names(text[end:block]))):
        block = end
    if not titled and end and re.search(r"[^\W\d_]{2}", text[end:block]) and not are_persons(text[end:block]):
        # ``Siegel RL, Jemal A. Cancer treatment, 2023``: no name, but the title that is cited.
        block = end
    is_original = is_translated(article) and text.rstrip().endswith("[")
    words = original = ""
    year = _YEAR_BEHIND_RE.match(text, end) or _YEAR_BEHIND_RE.match(text, block)
    if year and not titled and parsed.year and parsed.title.startswith(year["year"]):
        # The year of ``Kirchhof P, et al. 2016 ESC Guidelines for ... Eur Heart J. 2016;37.`` stands behind the journal.
        year = None
    if year:
        words = text[year.end() :]
    elif titled and not is_original:
        year = _CLOSING_YEAR_RE.search(text)
    if year:
        others = text[end : year.start()]
    else:
        others, words = text[end:block], text[block:]
        names_too = words.rstrip(_MARKS + "[")
        # The parser takes ``Lubis LD, and the study group for rare tumours`` for a title.
        if (
            not words.strip(_MARKS + "[")
            or names_group(names_too, alone=titled)
            or are_persons(names_too)
            or (titled and not parsed.authors_text and is_author(names_too, article))
        ):
            others, words = text[end:].rstrip(_MARKS + "["), ""
    authors = text[: end + len(others)]
    if names:
        # ``Afzali B Noris M Lambrecht BN``: nothing but the record tells where a name ends.
        authors = ", ".join((*names, others.strip(_MARKS + _BRACKETS)))
    words = words.lstrip(_MARKS).rstrip("[" if is_original else "")
    if is_original:
        # ``Apport de ... [Value of ...]``: PubMed has only the English title.
        words, original = "", words.strip(_MARKS)
    surnames = parse_author_surnames(authors)
    return replace(
        parsed,
        authors=surnames,
        first_author=surnames[0] if surnames else "",
        authors_text=authors,
        year=year["year"] if year else "",
        title=words,
        original_title=original,
    )


def _with_journal(reading: ParsedReference, text: str, article: dict[str, Any]) -> ParsedReference:
    """Divide what follows a title: further words of the title, the journal, and the place."""
    start, end = next(_journal_spans(text, article), (0, 0))
    gap = text[:start]
    if end and article.get("book_accession") and _BOOK_RE.search(gap):
        # ``2012 Dec 6 [updated 2018 Jul 26]. In: Adam MP, editors. GeneReviews``
        return _with_place(replace(reading, journal=text[start:end]), gap + text[end:], article)
    # GOST names the authors behind the title too.
    names, named = read_names(gap, article)
    date = DATE_RE.search(gap, named)
    if end and date and _NUMBER_RE.search(gap[named : date.start()] + gap[date.end() :]):
        # Words with a whole place are another journal.
        start = end = 0
    boundary = start
    if not end:
        found = _PLACE_START_RE.search(text)
        boundary, start = named, found.start() if found else len(text)
        end, date = start, None
    if names:
        first = reading.first_author or parse_author_surnames(names[0])[0]
        reading = replace(reading, authors=names, first_author=first, authors_text=", ".join(names))
    if container := _IN_RE.match(text[named:start]):
        boundary = named = named + container.end()
    rest = text[named:start]
    unread = ""
    if TITLE_NOTE_RE.fullmatch(rest) or DATE_RE.fullmatch(rest.strip(_MARKS)):
        reading = replace(reading, year=reading.year or (date["year"] if date else ""))
    elif date:
        unread = rest.strip(_MARKS + _BRACKETS)
    elif rest.strip(_MARKS + _BRACKETS):
        # Which of the words in front of the place are the journal, the parser knows: ``BMC Bioinformatics``.
        whole = text[:end].rstrip(_MARKS + _BRACKETS)
        if not container and not reads_like_names(rest) and reading.journal and whole.endswith(reading.journal):
            boundary = max(named, min(start, len(whole) - len(reading.journal)))
        reading = replace(reading, title=f"{reading.title}{text[named:boundary]}".rstrip(_MARKS))
    journal = text[boundary:end].lstrip(_MARKS + _BRACKETS).rstrip(_MARKS + "[")
    reading = _with_place(replace(reading, title=reading.title.strip(), journal=journal), text[end:], article)
    return replace(reading, unread=" … ".join(part for part in (unread, reading.unread) if part))


def _journal_spans(text: str, article: dict[str, Any]) -> Iterator[tuple[int, int]]:
    """Where a text names the journal of a record, each time with as many words as possible."""
    words = list(_NAME_PART_RE.finditer(text))
    openings, most, numbers = _journal_openings(
        str(article.get("journal") or ""), str(article.get("journal_abbrev") or "")
    )
    for first, word in enumerate(words):
        if folded_word(word[0])[:1] not in openings:
            continue
        for last in range(min(first + most, len(words)) - 1, first - 1, -1):
            end = words[last].end()
            # ``J Appl Physiol (1985)`` and ``Hepatology (Baltimore, Md.)``
            if "(" in text[word.start() : end] and (closing := _CLOSING_BRACKET_RE.match(text, end)):
                end = closing.end()
            name = text[word.start() : end]
            # The year in ``Acta Radiol (2004)`` is no part of the name.
            if is_journal_name(name, article) and numbers.issuperset(_NUMBER_RE.findall(name)):
                yield word.start(), end
                break


@lru_cache(maxsize=512)
def _journal_openings(title: str, abbreviation: str) -> tuple[frozenset[str], int, frozenset[str]]:
    """The letters that a name of a journal opens with, the most words it has, and its numbers."""
    # The name with its article, and the names that share no wording with PubMed's.
    openings = frozenset(folded_word(name)[:1] for name in (title, abbreviation, *title.split(" = "), "the", "c", "p"))
    numbers = frozenset(_NUMBER_RE.findall(f"{title} {abbreviation}"))
    return openings, max(*(len(_WORD_RE.findall(name)) for name in (title, abbreviation)), 9) + 1, numbers


def _with_place(parsed: ParsedReference, text: str, article: dict[str, Any]) -> ParsedReference:
    """Read year, volume, issue and pages behind the journal: as the record has them, or else from the end."""
    known = parsed.year
    volume, issue = str(article.get("volume") or ""), str(article.get("issue") or "")
    pages = str(article.get("pages") or article.get("article_number") or "")
    entry = text[: max(0, len(text) - len(parsed.afterword))]
    years = {str(article.get("year") or ""), str(article.get("electronic_year") or ""), online_year(article)}
    # ``12:2012``: behind a colon a year is a page.
    found_dates = (date for date in DATE_RE.finditer(text) if not _PAGE_FOLLOWS_RE.search(text[: date.start()]))
    dates = list(islice(found_dates, _MAX_DATES))
    options = [(text, known, True)] if known or not dates else []
    # Behind the authors stands the year already: another one may be a volume or a page, cited wrongly.
    options += [
        (f"{text[: date.start()]} ; {text[date.end() :]}", known or date["year"], not known)
        for date in dates
        if not known or date["year"] in {known, *years}
    ]
    exact: list[ParsedReference] = []
    for wrong in (frozenset[str](), *_ONE_ERROR):
        places = []
        for option, year, may_lack_parts in options:
            found = match_place(option, volume, issue, pages, wrong=wrong)
            if found and (
                may_lack_parts or ((found.locator.volume or not volume) and (found.locator.first_page or not pages))
            ):
                unread, remark = found.unread.strip(_MARKS + _BRACKETS), _remark(option[found.end :])
                places.append(replace(_with_locator(parsed, found.locator), year=year, unread=unread, remark=remark))
        clean = [place for place in places if not place.unread]
        exact = exact or places
        if clean:
            return max(clean, key=lambda place: (_parts(place), not place.remark, place.year in years))
    if exact:
        return max(exact, key=lambda place: (_parts(place), place.year in years))
    if article.get("book_accession") and not pages:
        # What stands there is the publisher, and how long the book has been written: ``1993-2026``.
        return replace(_with_locator(parsed, Locator()), year=known or (dates[0]["year"] if dates else ""))
    dates = [date for date in dates if date.end() <= len(entry)]
    if len(dates) == 1 and dates[0]["year"] in years and (not known or "(" in dates[0][0]):
        entry, known = f"{entry[: dates[0].start()]} ; {entry[dates[0].end() :]}", known or dates[0]["year"]
    place = read_place(entry, year_known=bool(known))
    unread = _remark(entry[: place.start].strip(_BRACKETS))
    return replace(_with_locator(parsed, place.locator), year=known or place.year, unread=unread)


def _parts(place: ParsedReference) -> int:
    return sum(map(bool, (place.volume, place.issue, place.first_page, place.last_page)))


def _with_locator(parsed: ParsedReference, place: Locator) -> ParsedReference:
    return replace(
        parsed, volume=place.volume, issue=place.issue, first_page=place.first_page, last_page=place.last_page
    )


def _remark(text: str) -> str:
    """What stands behind the pages and is no known addition."""
    rest = text.strip(_MARKS + ")]")
    while label := LABEL_RE.match(rest):
        rest = rest[label.end() :].strip(_MARKS + ")]")
    return "" if ADDENDUM_RE.match(rest) else rest


def clauses(parsed: ParsedReference) -> list[str]:
    """The stretches of the entry without a mark that could end a title, longest first.

    Wherever the boundaries are, one of the longest is nearly always a part of the title.
    """
    head = ". ".join(part for part in (parsed.authors_text, parsed.title, parsed.journal) if part)
    found = [clause.strip() for clause in _CLAUSE_BREAK_RE.split(head)]
    return sorted((clause for clause in found if " " in clause), key=lambda clause: len(clause.split()), reverse=True)
