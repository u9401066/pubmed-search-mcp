"""PubMed query construction for reference-verification fallbacks.

The two resolution queries deliberately omit the cited publication year, because a wrong
year is the most common citation error.

Title search uses AND-ed title words rather than one quoted phrase: E-utilities
ESearch only matches quoted phrases present in PubMed's phrase index, so long
article titles return ``QuotedPhraseNotFound`` and zero hits. PubMed stopwords
are dropped because a tagged stopword (``among[ti]``) matches nothing, and
common British/American spelling pairs are OR-ed so ``anaesthetic`` still finds
``anesthetic``.

This module performs no I/O.
"""

from __future__ import annotations

import re
from itertools import combinations
from typing import TYPE_CHECKING, Any

from .authors import fold_letters
from .matching import build_comparison
from .parsing import fold_ascii

if TYPE_CHECKING:
    from .parsing import ParsedReference

MAX_TITLE_QUERY_TERMS = 12
MIN_TITLE_QUERY_TERMS = 2
MAX_TEXT_QUERY_TERMS = 25
_LOCATORS_THAT_AGREE = 2
_CLAUSES_TRIED = 3
_MIN_TERM_LENGTH = 2
# How far around a cited page to look for the articles that occupy it.
PAGES_BEFORE = 40
PAGES_AFTER = 15
_BROAD_QUERY_TERMS = 3
_NUMBER_BEHIND_E_RE = re.compile(r"(?<=^e)\d+$", re.IGNORECASE)
#: Title words that name a design, a comparison or an effect: half of all titles have some, so they
#: say nothing about the topic of a paper that could not be found.
_UNSPECIFIC_WORD = re.compile(
    r"after|analys[ei]s|before|blind(?:ed)?|case|clinical|cohort|compar(?:ative|ed|ing|ison)|control(?:led)?|cross(?:over)?|data"
    r"|design|double|effect(?:s|iveness)?|efficacy|evaluation|evidence|feasibility|following|groups?|impact|improves|increases"
    r"|influence|label|masked|meta|multicent(?:er|re)|national|new|observational|open|outcomes?|parallel|patients?"
    r"|phase|pilot|placebo|pragmatic|prevention|prospective|protocol|randomi[sz]ed|rct|reduces|report|results"
    r"|retrospective|reviews?|role|safety|secondary|single|stud(?:y|ies)|systematic|therapy|treatment|trials?|update"
    r"|versus|vs|without"
)

# PubMed's documented stopword list (https://pubmed.ncbi.nlm.nih.gov/help/#help-stopwords).
PUBMED_STOPWORDS = frozenset(
    """
    a about again all almost also although always among an and another any are as at be because been before
    being between both but by can could did do does done due during each either enough especially etc for found
    from further had has have having here how however i if in into is it its itself just kg km made mainly make
    may mg might ml mm most mostly must nearly neither no nor obtained of often on our overall perhaps pmid
    quite rather really regarding seem seen several should show showed shown shows significantly since so some
    such than that the their theirs them then there therefore these they this those through thus to upon use
    used using various very was we were what when which while with within without would
    """.split()  # noqa: SIM905 - a word list reads better as text
)

# PubMed reads "or" and "not" as operators, also with a field tag, and refuses the query.
_NOT_SEARCHED = PUBMED_STOPWORDS | {"or", "not"}

# American -> British stems; each match adds the other spelling as an OR alternative.
_SPELLING_STEMS = (
    ("anesth", "anaesth"),
    ("ischemi", "ischaemi"),
    ("esophag", "oesophag"),
    ("pediatr", "paediatr"),
    ("leukemi", "leukaemi"),
    ("anemi", "anaemi"),
    ("edema", "oedema"),
    ("estrogen", "oestrogen"),
    ("diarrhea", "diarrhoea"),
    ("orthoped", "orthopaed"),
    ("gynecol", "gynaecol"),
)
_SPELLING_PREFIXES = (("hemorrh", "haemorrh"), ("hemat", "haemat"), ("hemo", "haemo"), ("hema", "haema"))
# ``oe`` is British only word-initially (oesophagus) or in a few stems; elsewhere
# it is ordinary spelling (electroencephalography).
_BRITISH_OE_RE = re.compile(r"^oe|foet|coeli|oea|oeuv")
_IZE_RE = re.compile(r"iz(e|ed|es|ing|ation|ations)$")
_ISE_RE = re.compile(r"(?<=[a-z]{3})is(e|ed|es|ing|ation|ations)$")
_SENTENCE_BREAK_RE = re.compile(r"[.?!]\s+")
_QUERY_UNSAFE_RE = re.compile(r'["\[\]()]')
_QUERY_NAME_UNSAFE_RE = re.compile(r"[^\w\s'.-]")


def title_search_terms(title: str, *, limit: int = MAX_TITLE_QUERY_TERMS) -> list[str]:
    """Return distinctive lowercase title words in cited order (stopwords removed)."""
    terms: list[str] = []
    for word in re.findall(r"[a-z0-9]+", fold_letters(title)):
        if len(word) < _MIN_TERM_LENGTH or word in _NOT_SEARCHED or word in terms:
            continue
        terms.append(word)
        if len(terms) >= limit:
            break
    return terms


def spelling_variants(word: str) -> list[str]:
    """Return ``word`` plus its common British/American spelling counterparts."""
    variants = [word]

    def add(candidate: str) -> None:
        if candidate and candidate not in variants:
            variants.append(candidate)

    for american, british in _SPELLING_STEMS:
        if british in word:
            add(word.replace(british, american))
        elif american in word:
            add(word.replace(american, british))
    for american, british in _SPELLING_PREFIXES:
        if word.startswith(british):
            add(american + word[len(british) :])
            break
        if word.startswith(american):
            add(british + word[len(american) :])
            break
    if "ae" in word:
        add(word.replace("ae", "e"))
    if _BRITISH_OE_RE.search(word):
        add(word.replace("oe", "e"))
    if _IZE_RE.search(word):
        add(_IZE_RE.sub(r"is\1", word))
    elif _ISE_RE.search(word):
        add(_ISE_RE.sub(r"iz\1", word))
    return variants


def title_word_query(title: str) -> str | None:
    """Build ``word[ti] AND (variant[ti] OR variant[ti]) ...`` for one cited title, or all words in the original title."""
    terms = title_search_terms(title)
    return _title_words(terms) if len(terms) >= MIN_TITLE_QUERY_TERMS else None


def _title_words(terms: list[str]) -> str:
    """All terms in the title, or all in ``[tt]``, the title in the language of the article, which ``[ti]`` leaves out."""
    return f"(({' AND '.join(_title_clause([term]) for term in terms)}) OR ({' AND '.join(f'{term}[tt]' for term in terms)}))"


def _title_clause(terms: list[str]) -> str:
    """OR the terms and their spelling variants as title words."""
    variants = [variant for term in terms for variant in spelling_variants(term)]
    clause = " OR ".join(f"{variant}[ti]" for variant in variants)
    return clause if len(variants) == 1 else f"({clause})"


def safe_phrase(text: str) -> str:
    """Remove characters that would break a quoted PubMed phrase or field tag."""
    return re.sub(r"\s+", " ", _QUERY_UNSAFE_RE.sub(" ", text)).strip()


def _author_term(parsed: ParsedReference) -> str:
    author = re.sub(r"\s+", " ", _QUERY_NAME_UNSAFE_RE.sub(" ", fold_ascii(parsed.first_author))).strip(" .'-")
    # Unquoted, so PubMed matches any initials.
    return f"{author}[1au]" if author else ""


def metadata_query(parsed: ParsedReference) -> str | None:
    """Build ``Surname[1au] AND "Journal"[ta] AND ("vol"[vi] OR "page"[pg])``.

    Volume and first page are alternatives so one mis-cited locator does not
    hide the record.
    """
    author = _author_term(parsed)
    journal = safe_phrase(parsed.journal)
    locators = [
        f'"{value}"[{tag}]'
        for value, tag in ((safe_phrase(parsed.volume), "vi"), (safe_phrase(parsed.first_page), "pg"))
        if value
    ]
    if not author or not journal or not locators or parsed.book:
        return None
    locator_clause = locators[0] if len(locators) == 1 else f"({' OR '.join(locators)})"
    return f'{author} AND "{journal}"[ta] AND {locator_clause}'


def cited_journal_query(parsed: ParsedReference) -> str | None:
    """The words of the cited title in the cited journal and year: what the reference says, but for its authors and page."""
    journals, terms = journal_queries(parsed.journal), title_search_terms(parsed.title)
    if not journals or not terms or not parsed.year or parsed.book:
        return None
    return f"{_title_words(terms)} AND ({' OR '.join(journals)}) AND {parsed.year}[dp]"


def cited_place_query(title: str, parsed: ParsedReference) -> str | None:
    """The words of a title at the cited volume and first page, or what is cited of these, whatever the year is."""
    terms = title_search_terms(title)
    cited = ((safe_phrase(parsed.volume), "vi"), (safe_phrase(parsed.first_page), "pg"))
    place = [f'"{value}"[{tag}]' for value, tag in cited if value]
    return " AND ".join((_title_words(terms), *place)) if place and terms else None


def alike_queries(parsed: ParsedReference, article: dict[str, Any]) -> list[str]:
    """What else has the words of the cited title: in the cited journal if the record is in another one, then beside it.

    In a journal, the first search is for the cited first author and year, or for either when the record has not both.
    The last one does without what the record does not have: it may be cited wrongly. PubMed's date search knows the
    year of the issue and that of the online publication.
    """
    comparison = build_comparison(parsed, article)
    terms = title_search_terms(parsed.title)
    words = [_title_words(terms)] if terms else []
    author, year = _author_term(parsed), f"{parsed.year}[dp]" if parsed.year else ""
    either = [f"({' OR '.join(filter(None, (author, year)))})"] if author or year else []
    record_journal = f'"{safe_phrase(str(article.get("journal_abbrev") or article.get("journal") or ""))}"[ta]'
    searches = []
    if comparison["journal"] is False and not parsed.book and (names := journal_queries(parsed.journal)):
        searches.append([*words, f"({' OR '.join(names)})", *either])
    beside = [*words, record_journal]
    if comparison["year"] and comparison["first_author"]:
        searches.append([author, *beside, year])
    elif either:
        searches.append([*beside, *either])
    if comparison["year"]:
        beside.append(year)
    return [" AND ".join(filter(None, clauses)) for clauses in (*searches, beside)]


def author_title_query(parsed: ParsedReference) -> str | None:
    """The cited first author with the words of one sentence of the title, for a reference without a volume or page.

    The author keeps a title of one word, as chapters of books have, from being lost among its namesakes.
    """
    author = _author_term(parsed)
    if not author or _place_clause(parsed):
        return None
    sentences = [title_search_terms(part) for part in _SENTENCE_BREAK_RE.split(parsed.title)]
    clauses = [_title_words(terms) for terms in sentences if terms]
    return f"{author} AND ({' OR '.join(clauses[:_CLAUSES_TRIED])})" if clauses else None


def cited_volume_queries(parsed: ParsedReference) -> list[str]:
    """Build searches for the cited volume (or year) of the cited journal, strictest first.

    A quoted ``[ta]`` phrase matches only a name PubMed lists, so ``NEJM``,
    ``The Lancet`` and ``New England Journal of Medicine`` find nothing. The
    unquoted name, without its article, goes through PubMed's own journal mapping.
    """
    container = f'"{safe_phrase(parsed.volume)}"[vi]' if parsed.volume else f"{parsed.year}[dp]" if parsed.year else ""
    return [f"{query} AND {container}" for query in journal_queries(parsed.journal)] if container else []


def journal_queries(name: str) -> list[str]:
    """Search for a journal by a cited name: as PubMed lists it, and through its mapping of other names."""
    phrase = safe_phrase(name)
    words = " ".join(_QUERY_NAME_UNSAFE_RE.sub(" ", name.replace("&", " and ")).lower().split()).removeprefix("the ")
    return [f'"{phrase}"[ta]', f"{words}[ta]"] if phrase and words else []


def first_page_clause(first_page: str) -> str:
    """Match the articles that start around a cited page.

    ``[pg]`` matches a first page only and takes no range, so the pages before
    and after the cited one are OR-ed. An article number (``e310``) has no
    neighbours; without its letter it is searched too, as PubMed lists many
    (``1010`` for ``E1010``).
    """
    page = safe_phrase(first_page)
    pages = (
        [str(number) for number in range(max(1, int(page) - PAGES_BEFORE), int(page) + PAGES_AFTER + 1)]
        if page.isdecimal()
        else [page, *_NUMBER_BEHIND_E_RE.findall(page)]
    )
    return f"({' OR '.join(f'{number}[pg]' for number in pages)})"


def topic_words(title: str) -> list[str]:
    """The words of a title that say what the work is about, without those of its design."""
    return [term for term in title_search_terms(title) if not _UNSPECIFIC_WORD.fullmatch(term)]


def broader_title_queries(title: str) -> list[str]:
    """Title-word searches broader than the full one that found nothing, narrowest first.

    Only words of the topic are used, never those of the design. All of them together come first;
    then the longest, which are the most specific: three, two, and the longest with any of the next three.
    """
    full = title_search_terms(title)
    terms = sorted(topic_words(title), key=len, reverse=True)
    if len(terms) < MIN_TITLE_QUERY_TERMS:
        return []
    queries = [
        _title_words(terms[:count])
        for count in (len(terms), _BROAD_QUERY_TERMS, MIN_TITLE_QUERY_TERMS)
        if count <= len(terms) and count < len(full)
    ]
    if len(terms) > MIN_TITLE_QUERY_TERMS:
        queries.append(f"{_title_clause(terms[:1])} AND {_title_clause(terms[1 : _BROAD_QUERY_TERMS + 1])}")
    return list(dict.fromkeys(queries))


def author_journal_query(parsed: ParsedReference) -> str | None:
    """Everything the cited first author published in the cited journal."""
    author, journal = _author_term(parsed), safe_phrase(parsed.journal)
    return f'{author} AND "{journal}"[ta]' if author and journal else None


def locator_query(parsed: ParsedReference) -> str | None:
    """The cited first author with any two of year, volume and first page; needs no journal name.

    Two of three find the record although one of them, or the journal, is mis-cited or misread.
    """
    author, place = _author_term(parsed), _place_clause(parsed)
    return f"{author} AND {place}" if author and place else None


def place_query(parsed: ParsedReference) -> str | None:
    """Volume, first page and year together, whatever the journal and the authors are: few articles share all three."""
    volume, page = safe_phrase(parsed.volume), safe_phrase(parsed.first_page)
    return f'"{volume}"[vi] AND "{page}"[pg] AND {parsed.year}[dp]' if volume and page and parsed.year else None


def author_year_query(parsed: ParsedReference) -> str | None:
    """What the cited first author published around the cited year with any of the most specific words of the title."""
    author = _author_term(parsed)
    words = sorted(topic_words(parsed.title), key=len, reverse=True)[:_BROAD_QUERY_TERMS]
    if not author or not words or not parsed.year:
        return None
    years = f"{int(parsed.year) - 1}:{int(parsed.year) + 1}[dp]"
    return f"{author} AND {years} AND ({' OR '.join(f'{_title_clause([word])} OR {word}[tt]' for word in words)})"


def clause_query(clauses: list[str], parsed: ParsedReference) -> str | None:
    """Any of the longest clauses as title words at the cited place; without a place, the longest clause alone.

    The place also keeps a short or common title from being lost among its namesakes.
    """
    words = [query for clause in clauses if (query := title_word_query(clause))][:_CLAUSES_TRIED]
    place = _place_clause(parsed)
    if not words or not place:
        return words[0] if words else None
    return f"({' OR '.join(words)}) AND {place}"


def author_clause_query(clauses: list[str], parsed: ParsedReference) -> str | None:
    """The cited first author with any of the longest clauses as title words, when the title or the place is misread."""
    author = _author_term(parsed)
    words = [query for clause in clauses if (query := title_word_query(clause))][:_CLAUSES_TRIED]
    return f"{author} AND ({' OR '.join(words)})" if author and words else None


def _place_clause(parsed: ParsedReference) -> str:
    """Any two of year, volume and first page, or nothing when fewer are cited."""
    places = [
        term.format(value)
        for value, term in (
            (parsed.year, "{}[dp]"),
            (safe_phrase(parsed.volume), '"{}"[vi]'),
            (safe_phrase(parsed.first_page), '"{}"[pg]'),
        )
        if value
    ]
    if len(places) < _LOCATORS_THAT_AGREE:
        return ""
    return f"({' OR '.join(f'({first} AND {second})' for first, second in combinations(places, 2))})"


def raw_text_query(text: str) -> str | None:
    """The words of a whole entry without field tags, so that PubMed itself maps names, title words and journals."""
    terms = title_search_terms(text, limit=MAX_TEXT_QUERY_TERMS)
    return " ".join(terms) if len(terms) >= MIN_TITLE_QUERY_TERMS else None
