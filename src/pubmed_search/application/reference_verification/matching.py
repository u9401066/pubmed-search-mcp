"""Candidate comparison, ranking, and correction rules for reference verification.

These rules decide whether a PubMed record is the cited work and, if it is,
which cited fields disagree with it. They are deliberately conservative:

- ``verified`` still requires every supplied field to agree (see the service).
  A field PubMed has no value for is unconfirmed, neither a match nor a mismatch.
- A record found by a search that ignored the cited year is only *accepted* as
  the cited work when its title agrees with the cited title and the first
  author or journal also agree (or, without a cited title, when author,
  journal, volume and first page all agree).
- Field-level corrections are offered only when at least two independent cited
  fields corroborate the record *beyond the lookup key that found it* (the
  PMID, the DOI, the searched title, the searched first author + journal +
  locator, or the journal + year sent to ECitMatch). A title hit that agrees on
  one other field may be a fabricated reference that happens to share words
  with a real paper, so it is returned for manual review without corrections.
- A conflicting cited title means the identifier or locator may point to a
  different work, so no correction is proposed either.

This module performs no I/O.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Literal

from pubmed_search.shared.article_identity import normalize_article_doi, plain_title
from pubmed_search.shared.script_marks import fold_title_scripts

from .authors import (
    article_surnames,
    check_co_authors,
    fold_letters,
    fold_name,
    fold_text,
    is_full_name,
    is_same_group,
    is_short_for,
    listed_authors,
    parse_author_surnames,
    trailing_group,
)
from .locators import first_page_token, issue_key, last_page_token, page_parts, split_supplement

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .parsing import ParsedReference

_PLACE = ("volume", "issue", "first_page", "last_page")
_WORDS = ("first_author", "authors", "title")
COMPARED_FIELDS = ("pmid", "doi", "year", "journal", *_PLACE, *_WORDS)
CORRECTABLE_FIELDS = ("year", *_PLACE, "journal", *_WORDS, "doi", "pmid")
# Fields every article citation can carry; an identifier is optional in all styles.
BIBLIOGRAPHIC_FIELDS = frozenset(COMPARED_FIELDS) - {"pmid", "doi"}

TITLE_DICE_THRESHOLD = 0.8
TITLE_CONTAINMENT_THRESHOLD = 0.9
MIN_CONTAINMENT_TOKENS = 5
MIN_IDENTITY_LOCATOR_MATCHES = 3
MIN_CORROBORATING_FIELDS = 2
#: The servers that name themselves in any entry, and what else says that an entry cites a preprint.
SERVER_RE = re.compile(r"\b\w*rxiv\b|\bresearch square\b|\bssrn\b|\bpreprints\.org\b", re.IGNORECASE)
PREPRINT_RE = re.compile(rf"{SERVER_RE.pattern}|\bpreprints?\b(?:\s+at\b)?", re.IGNORECASE)
NOT_IN_RECORD = "PubMed has no value"
NO_PAGES = "PubMed has no pages, and the cited label is no page number"
NOT_IN_CITATION = "not found in the cited text"
NOT_JUDGED = "a cited name fits no author of the record, but the names or the list of the record are incomplete"
LAST_REVISION_ONLY = "the record has only the year of the last revision"
ONLY_THE_ARTICLE = "the record is that of the journal article, and the preprint could not be compared"
FIRST_VERSION_ONLY = "Crossref has only the year of the first version"
NOT_IN_CROSSREF = "Crossref has no value"
SERVER_NOT_NAMED = "Crossref does not name the server of this DOI"
TRANSLATION_ONLY = "the record has only the translated title"
OTHER_ORIGINAL = "PubMed has another original title"
SERIES_ONLY = "the record and the text name the series; no source confirms the book"
BOOK_UNKNOWN = "the record names a journal or series; no source confirms the book"
BOOK_NEARLY_NAMED = "Crossref names a book whose title is nearly the cited one"
BOOK_LOOKUP_FAILED = "Crossref, which names the book, did not answer"
NEAR_YEAR_TOLERANCE = 1
AMBIGUITY_SCORE_MARGIN = 5.0

_FIELD_WEIGHTS = {
    "pmid": 100.0,
    "doi": 100.0,
    "journal": 30.0,
    "volume": 20.0,
    "first_page": 20.0,
    "first_author": 15.0,
}
_EXACT_YEAR_WEIGHT = 35.0
_NEAR_YEAR_WEIGHT = 20.0
_NEAR_YEAR_PENALTY_PER_YEAR = 5.0
_TITLE_SIMILARITY_WEIGHT = 40.0
_EXACT_TITLE_WEIGHT = 10.0
_AUTHOR_ORDER_WEIGHT = 15.0
_ISSUE_WEIGHT = 5.0
_SINGLING_FIELDS = ("doi", "pmid", "volume", "first_page")
_LOCATOR_FIELDS = ("first_author", "journal", "volume", "first_page")
_EVIDENCE_FIELDS = ("title", "first_author", "journal", "year", "volume", "first_page", "doi", "pmid")
# Fields each resolution strategy matched by construction: they cannot corroborate its own hit.
_LOOKUP_KEY_FIELDS: dict[str, frozenset[str]] = {
    "pmid": frozenset({"pmid"}),
    "doi_search": frozenset({"doi"}),
    "ecitmatch": frozenset({"journal", "year"}),
    "title_search": frozenset({"title"}),
    "metadata_search": frozenset({"first_author", "journal"}),
    "place_search": frozenset({"year", "volume", "first_page"}),
    "broad_search": frozenset({"title"}),
    "clause_search": frozenset({"title"}),
    "locator_search": frozenset({"first_author"}),
    "text_search": frozenset({"title"}),
}
CorrectionBlocker = Literal["title_conflict", "few_locators", "weak_corroboration", "other_place"]
_IZE_RE = re.compile(r"(?<=[a-z])is(ation|ations|e|ed|es|ing)$")
# The letters that ``colour``, ``signalling`` and ``analogue`` have more than ``color``, ``signaling`` and ``analog``.
_LONGER_SPELLING_RE = re.compile(r"(?<=[a-z]{2}o)u(?=r)|(?<=l)l(?=(?:ed|ing|ers?)$)|(?<=og)ue(?=s?$)")
_TITLE_WORD_RE = re.compile(r"[^\W_]+")
# PubMed's marker on the title of a retracted or withdrawn article; ``integrity`` reports it.
# Citations also have the publisher's: ``Title. [RETRACTED]``, ``Title-RETRACTED``, and in front of a title that was
# read without its first bracket ``RETRACTED ARTICLE] Title``.
_WITHDRAWAL_MARKER_RE = re.compile(
    r"(?i:^\W*(?:retracted|withdrawn)(?: article)?\s*:\s*|^\W*(?:retracted|withdrawn)(?: article)?[\])]\W*"
    r"|\s*[\[(](?:retracted|withdrawn)(?: article)?[\])]\W*$)|\s*[-–—]\s*(?:RETRACTED|WITHDRAWN)\W*$"
)
# PubMed's full title goes on after the name: "Brain : a journal of neurology", or the same title in other languages.
_JOURNAL_SUBTITLE_RE = re.compile(r"\s+[:=/]\s+|(?<=\b[A-Z]), ")
# What a citation leaves out at the end: "... of the United States of America", "Acta oto-laryngologica. Supplementum".
_JOURNAL_ENDING_RE = re.compile(
    r"(?: of the united states of america|\W+suppl(?:ement(?:s|a|um)?)?\.?)$", re.IGNORECASE
)
_SUPPLEMENT_WORD_RE = re.compile(r"\bsuppl(?:ement(?:s|a|um)?)?\b", re.IGNORECASE)
_JOURNAL_SMALL_WORDS = frozenset({"and", "for", "in", "of", "on", "the"})
_MIN_ACRONYM_LENGTH = 3
# ``Proc Natl Acad Sci`` and ``Angew Chem Int Ed``: citations leave the country or the language of the edition out.
_TRAILING_COUNTRY = frozenset({"usa", "us", "engl", "lond"})
_SECTION_LETTER_RE = re.compile(r"^\w+ .*? [A-H](?= )")
# So long a word may stand for a name of one word.
_MIN_CUT_WORD = 6
# Names in use that share no wording with PubMed's, by the openings of their words.
_OTHER_JOURNAL_NAMES = (
    ("chem eur j", "chemistry"),
    ("proc r soc b", "proc biol sci"),
    ("proc r soc lond b", "proc biol sci"),
    ("phil trans r soc b", "philos trans r soc lond b biol sci"),
    ("phil trans r soc a", "philos trans a math phys eng sci"),
)
# "10,000" and "10 000" are 10000.
_THOUSANDS_RE = re.compile(r"(?<![\w.,·–-])\d{1,3}(?:(?:,\s?|\s)\d{3})+(?![\d.,·]\d|\d)")
# In German and Spanish "10.000" is that number too, in English it is ten.
_DOTTED_THOUSANDS_RE = re.compile(r"(?<![\w.,·–-])\d{1,3}(?:\.\d{3})+(?![\d.,·]\d|\d)")
# Whatever stands between two numbers, but for the mark of a power: ``10^5`` is also written 105.
_NUMBER_BREAK_RE = re.compile(r"(?<=\d)(?!\^\d)[\W_]+(?=\d)")
# Signs that are also written with letters: "β-blocker" and "beta-blocker", "2×2" and "2x2".
_SPELLED_SIGNS = str.maketrans(
    {letter: unicodedata.name(letter).split()[-1].lower() for letter in "αβγδεζηθικνξπρστυφχψωΑΒΓΔΕΖΗΘΙΚΝΞΟΠΡΣΤΥΦΧΨΩ"}
    | {"λ": "lambda", "Λ": "lambda", "×": "x", "&": " and "}
)
_COMPARISON_RE = re.compile(r"[<>≤≥]")
_FRACTION_RE = re.compile(r"[¼-¾⅐-⅞]")
# ".05" is 0.05.
_BARE_DECIMAL_RE = re.compile(r"(?<![\w.,·])[.·](?=\d)")
# A letter, so that it stays inside a word: the Khoisan click "ǀ", which stands in no title.
_NUMBER_BREAK = "\u01c0"
_SECTION_HEADING_RE = re.compile(r"[A-Z][A-Z\s&,/'-]{3,60}\.\s+(?=\S)")
# What stands between a title and its subtitle: ``Title: a review``, ``Title. A review``, ``Title? A review``, ``Title - a review``.
_SUBTITLE_MARK_RE = re.compile(r"(?:[.:?!]|\s[-–—])[\s\"'“”„«»‘’(\[]*$|—$")
_TRANSLATION_BRACKETS_RE = re.compile(r"^\[(.*)\](\W*)$")
_LEAD_TO_GROUP_RE = re.compile(r"^(?:for |by |on behalf of |from )?(?:the )?", re.IGNORECASE)
_MIN_BOOK_WORDS = 2
# ``Proceedings of the IEEE conference on ...`` and ``2018 IEEE/CVF Conference on ... (CVPR)`` share so much.
_NEAR_BOOK_THRESHOLD = 0.7
# ``2018 Annual International Conference``, ``40th Annual ...``, ``Proceedings of the 2018 IEEE ...``
_MEETING_COUNT_RE = re.compile(r"\b(?:(?:19|20)\d{2}|\d{1,3}(?:st|nd|rd|th))\s+")
COCHRANE_DATABASE = {
    "journal": "The Cochrane database of systematic reviews",
    "journal_abbrev": "Cochrane Database Syst Rev",
}
_JOURNAL_PLACE_RE = re.compile(r"\s*\([^()]*\)\s*$")


def is_on_server(article: dict[str, Any]) -> bool:
    """Whether a record is that of a preprint: Crossref gives the type, PubMed the server as the journal."""
    return bool(
        article.get("is_preprint") or SERVER_RE.search(f"{article.get('journal')} {article.get('journal_abbrev')}")
    )


def normalize_field(value: object) -> str:
    """Normalize free-text bibliographic fields for comparison."""
    normalized = fold_text(value)
    normalized = re.sub(r"[^\w\s]", "", normalized)
    normalized = re.sub(r"\b(et|al)\b", "", normalized)
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized.strip()


def name_key(value: object) -> str:
    """Normalize an author or journal name: ``The Lancet`` and ``Lancet (London, England)`` are one journal."""
    name = _JOURNAL_PLACE_RE.sub("", str(value or "")).replace("&", " and ")
    return re.sub(
        r"^(?:the|la|le|les|der|die|das) (?=\w)|(?<=\bu) (?=s a\b)|(?<=\bu s) (?=a\b)", "", normalize_field(name)
    )


def _surname_key(name: str) -> str:
    """Normalize a surname: ``Müller``, ``Muller`` and ``Mueller`` are one spelling, as are ``Paniagua-Voirol`` and ``Paniagua Voirol``."""
    return fold_name(name_key(name)).replace(" ", "")


def is_journal_name(cited: str, article: dict[str, Any]) -> bool:
    """Whether a cited journal is one of the names of the record's journal, or an abbreviation of one.

    Two spellings of an abbreviation differ in their spaces only (``U S A``, ``USA``), initials stand for a name
    (``PNAS``, ``NEJM``), and the words of ``Zool. Sci.`` open those of the full name.
    """
    cited_name = name_key(_SUPPLEMENT_WORD_RE.sub("suppl", cited))
    key = cited_name.replace(" ", "")
    names, solid, acronyms = _journal_keys(str(article.get("journal") or ""), str(article.get("journal_abbrev") or ""))
    if not key or key in solid or key in acronyms or _acronym(cited_name) in names:
        return bool(key)
    words = _telling_words(cited_name)
    known = " ".join(names).split()
    for openings in (other.split() for other, name in _OTHER_JOURNAL_NAMES if name in names):
        # ``Proceedings of the Royal Society B: Biological Sciences``
        if all(map(str.startswith, words, openings)) and set(words[len(openings) :]) <= set(known):
            return len(words) >= len(openings)
    if len(words) <= 1:
        # ``Rheumatol (Oxford)``
        return len(key) >= _MIN_CUT_WORD and any(name.startswith(key) and " " not in name for name in names)
    # ``J. P.`` is a person, and no journal of physiology.
    return max(map(len, words), default=0) >= _MIN_ACRONYM_LENGTH and any(
        _stand_for(words, _telling_words(name), known) for name in names
    )


def may_be_another_journal(cited: str, article: dict[str, Any]) -> bool:
    """Whether a cited journal is the record's only by the openings of its words: ``Pharm Res`` for ``Pharmacol Res``.

    Then another journal may have that very name, which PubMed has to tell. Not so for a name made of the words of the
    record's own names, and for an abbreviation of a translated title, which PubMed does not list for the journal.
    """
    title, abbreviation = str(article.get("journal") or ""), str(article.get("journal_abbrev") or "")
    original = title.split(" = ")[0]
    if not is_journal_name(cited, {"journal": original, "journal_abbrev": abbreviation}):
        return False
    name = name_key(_SUPPLEMENT_WORD_RE.sub("suppl", cited))
    names, solid, acronyms = _journal_keys(title, abbreviation)
    if name.replace(" ", "") in solid | acronyms or _acronym(name) in names:
        return False
    return not set(name.split()) <= set(" ".join(names).split())


def is_cochrane_review(article: dict[str, Any]) -> bool:
    return is_journal_name(COCHRANE_DATABASE["journal_abbrev"], article)


def _stand_for(cited: list[str], name: list[str], known: list[str]) -> bool:
    """Whether each cited word is the word of a name, its opening, or what it is short for: ``Natl``, ``EFSA Journal``."""
    if len(cited) != len(name):
        return _TRAILING_COUNTRY.issuperset(cited[len(name) :] + name[len(cited) :]) and (
            min(len(cited), len(name)) >= _MIN_ACRONYM_LENGTH
            and _stand_for(cited[: len(name)], name[: len(cited)], known)
        )
    return all(
        full.startswith(word) or (word in known and is_short_for(*sorted((word, full), key=len)))
        for word, full in zip(cited, name, strict=True)
    )


def _telling_words(name: str) -> list[str]:
    return [word for word in name.split() if word not in _JOURNAL_SMALL_WORDS]


@lru_cache(maxsize=1024)
def _journal_keys(title: str, abbreviation: str) -> tuple[tuple[str, ...], frozenset[str], frozenset[str]]:
    """The normalized names of a journal, the abbreviation first; the full title and these without spaces; their initials.

    The names are the abbreviation, also up to the letter of a section (``Acta Crystallogr D Struct Biol``), and the
    title without its subtitle or ending, in each of its languages. The marks in ``Medical image computing ... : MICCAI
    ... International Conference on Medical Image Computing ...`` stand for the number of a meeting in front of its name.
    """
    found = [
        abbreviation,
        *_SECTION_LETTER_RE.findall(abbreviation),
        *title.split(" = "),
        *(name for name in title.split(" ... ")[1:] if len(_telling_words(name)) > _MIN_ACRONYM_LENGTH),
        title,
    ]
    found = [_JOURNAL_SUBTITLE_RE.split(name)[0] for name in found] + [title.split(" : ")[0]]
    found += [_JOURNAL_ENDING_RE.sub("", name) for name in found]
    keys = [name_key(_SUPPLEMENT_WORD_RE.sub("suppl", name)) for name in (*found, title)]
    names = tuple(dict.fromkeys(filter(None, keys[:-1]))) or ("",)
    return names, frozenset(name.replace(" ", "") for name in (*names, keys[-1])), frozenset(map(_acronym, names))


def _acronym(name: str) -> str:
    """The initials of a normalized journal name that has at least three words of its own."""
    words = _telling_words(name)
    return "".join(word[0] for word in words) if len(words) >= _MIN_ACRONYM_LENGTH else "-"


def _bare_title(title: object) -> str:
    return _WITHDRAWAL_MARKER_RE.sub("", plain_title(title))


def record_titles(article: dict[str, Any]) -> list[str]:
    """Every form in which a reference may give the title of a record.

    PubMed's title, and the one in the language of the article; each also without the heading of its section
    (``DRUG DEVELOPMENT. Phthalimide ...``) and without the group that some old records name at its end
    (``... of preterm labour. The Worldwide Atosiban versus Beta-agonists Study Group.``).
    """
    found = _whole_titles(article)
    found += [title[: -len(group)].rstrip() for title in found if (group := trailing_group(title, article))]
    return list(dict.fromkeys(found)) or [""]


def _whole_titles(article: dict[str, Any]) -> list[str]:
    """:func:`record_titles` with the group that ends them."""
    found: list[str] = []
    for title in (plain_title(article.get("title")), str(article.get("original_title") or "").strip("[]")):
        bare = _bare_title(title)
        heading = _SECTION_HEADING_RE.match(bare)
        found += (title, bare, bare[heading.end() :] if heading and not bare.isupper() else bare)
    return list(dict.fromkeys(title for title in found if title))


def group_only_in_one_title(cited: str, article: dict[str, Any]) -> tuple[str, str]:
    """The group that PubMed's title or only the cited one names at its end: ``("pubmed", "The ABC Study Group.")``."""
    title = _bare_title(article.get("title"))
    here, there = trailing_group(cited, article), trailing_group(title, article)
    if bool(here) == bool(there) or same_words(cited, title):
        return "", ""
    return ("cited", here) if here else ("pubmed", there)


def _is_cited_title(cited: str, article: dict[str, Any]) -> bool:
    """Whether a cited title has the words of one of the record's, but for a group that only one of them names."""
    if any(same_words(cited, title) for title in record_titles(article)):
        return True
    if not (group := trailing_group(cited, article)):
        return False
    bare = cited[: -len(group)].rstrip()
    return any(
        same_words(bare, title if not (other := trailing_group(title, article)) else title[: -len(other)])
        and (not other or same_words(_LEAD_TO_GROUP_RE.sub("", group), _LEAD_TO_GROUP_RE.sub("", other)))
        for title in _whole_titles(article)
    )


def omitted_subtitle(parsed: ParsedReference, article: dict[str, Any]) -> str:
    """The subtitle that a cited title leaves out, or ``""`` when the title is whole or stops anywhere else.

    So few words as ``Acute pancreatitis`` open the titles of many works. They are one of these only when the authors
    or the place say so.
    """
    cited = parsed.title
    if not cited or _is_cited_title(cited, article):
        return ""
    for title in record_titles(article):
        opening, omitted = _divided_title(cited, title)
        if omitted and _SUBTITLE_MARK_RE.search(opening):
            return omitted if not is_common_title(cited) or _is_vouched_for(parsed, article) else ""
    return ""


def _is_vouched_for(parsed: ParsedReference, article: dict[str, Any]) -> bool:
    if is_singled_out({field: _agrees(parsed, article, field) for field in _SINGLING_FIELDS}):
        return True
    authors = check_co_authors(parsed.authors_text, article)
    return bool(_agrees(parsed, article, "first_author") and authors.agree is not False and not authors.other_initials)


def is_singled_out(comparison: dict[str, bool | None]) -> bool:
    """Whether a DOI, a PMID, or volume and first page together say which of several alike records is cited."""
    return bool(comparison["doi"] or comparison["pmid"] or (comparison["volume"] and comparison["first_page"]))


def nearest_title(cited: str, article: dict[str, Any]) -> str:
    """The one of a record's titles that a cited title is nearest to, as PubMed has it."""
    titles = [record_value(article, "title"), str(article.get("original_title") or "")]
    return max(filter(None, titles), key=lambda title: title_similarity(cited, title), default="")


def article_title_similarity(cited: str, article: dict[str, Any]) -> float:
    return max(title_similarity(cited, title) for title in record_titles(article))


def fits_title(parsed: ParsedReference, article: dict[str, Any]) -> bool:
    """Whether a cited title is at least nearly one of the record's (:func:`is_strong_title_match`), or lacks the subtitle or the year."""
    return (
        any(is_strong_title_match(parsed.title, title) for title in record_titles(article))
        or bool(omitted_subtitle(parsed, article))
        or lacks_only_the_year(parsed, article)
    )


def is_translated(article: dict[str, Any]) -> bool:
    """Whether PubMed has the title in brackets, as an English translation."""
    return plain_title(article.get("title")).startswith("[")


def title_tokens(title: object) -> list[str]:
    """Tokenize a title into letter/digit runs of any script, folding British/American spelling.

    Non-Latin titles keep their own words (a CJK run is one token), so two
    different Chinese or Cyrillic titles no longer both reduce to ``[]``.
    """
    # "CO(2)" and "CO2" are one word.
    words = _TITLE_WORD_RE.findall(fold_letters(fold_title_scripts(_bare_title(title))))
    return [_folded_spelling(word) for word in words]


def _folded_spelling(word: str) -> str:
    word = _IZE_RE.sub(r"iz\1", word.replace("ae", "e").replace("oe", "e"))
    return _LONGER_SPELLING_RE.sub("", word)


def folded_word(word: str) -> str:
    """One word or sign of a text in the spelling that :func:`title_tokens` has."""
    return _folded_spelling(fold_letters(word.translate(_SPELLED_SIGNS).strip()))


def same_words(cited: object, candidate: object) -> bool:
    """Whether two titles differ at most in punctuation, spacing, spelling variant and the notation of scripts.

    Without word breaks ``sclerosis(ALS)`` equals ``sclerosis (ALS)``, and ``T(reg)`` equals ``Treg``.
    Between two digits the break stays, because 2.5 mg is not 25 mg. ``12.500`` is 12,500 only when the other
    title writes it so.
    """
    signs = [_COMPARISON_RE.findall(plain_title(title)) for title in (cited, candidate)]
    if len(signs[0]) == len(signs[1]) and signs[0] != signs[1]:
        # ``c.336T>G`` is not ``c.336T<G``.
        return False
    cited_letters, candidate_letters = _title_letters(cited), _title_letters(candidate)
    if not cited_letters or cited_letters == candidate_letters:
        return bool(cited_letters)
    return any(
        _DOTTED_THOUSANDS_RE.search(str(dotted)) is not None and _title_letters(dotted, dotted_thousands=True) == other
        for dotted, other in ((cited, candidate_letters), (candidate, cited_letters))
    )


def _title_letters(title: object, *, dotted_thousands: bool = False) -> str:
    words = title_tokens(_with_number_breaks(title, dotted_thousands=dotted_thousands))
    return "".join(words).replace("ae", "e").replace("oe", "e")


def _with_number_breaks(title: object, *, dotted_thousands: bool = False) -> str:
    """A title with a letter-like mark wherever two numbers meet: ``2.5``, ``2,5`` and ``2·5`` alike, but not ``25``."""
    text = fold_title_scripts(_bare_title(title)).translate(_SPELLED_SIGNS)
    text = _FRACTION_RE.sub(lambda sign: f" {unicodedata.normalize('NFKC', sign[0])}", text)
    if dotted_thousands:
        text = _DOTTED_THOUSANDS_RE.sub(lambda number: number[0].replace(".", ""), text)
    text = _THOUSANDS_RE.sub(lambda number: re.sub(r"\D", "", number[0]), text)
    return _NUMBER_BREAK_RE.sub(_NUMBER_BREAK, _BARE_DECIMAL_RE.sub(f"0{_NUMBER_BREAK}", text))


def title_similarity(cited: object, candidate: object) -> float:
    """Return the Dice coefficient of the two titles' token multisets; 1 for the same words."""
    if same_words(cited, candidate):
        return 1.0
    cited_tokens = Counter(title_tokens(cited))
    candidate_tokens = Counter(title_tokens(candidate))
    total = sum(cited_tokens.values()) + sum(candidate_tokens.values())
    if not total:
        return 0.0
    return 2.0 * sum((cited_tokens & candidate_tokens).values()) / total


def is_strong_title_match(cited: object, candidate: object) -> bool:
    """Accept near-identical titles, or a long cited title fully contained in the record title."""
    cited_tokens = Counter(title_tokens(cited))
    candidate_tokens = Counter(title_tokens(candidate))
    cited_count = sum(cited_tokens.values())
    if not cited_count or not candidate_tokens:
        return False
    if title_similarity(cited, candidate) >= TITLE_DICE_THRESHOLD:
        return True
    containment = sum((cited_tokens & candidate_tokens).values()) / cited_count
    return cited_count >= MIN_CONTAINMENT_TOKENS and containment >= TITLE_CONTAINMENT_THRESHOLD


def is_common_title(cited: str) -> bool:
    """Whether a title has so few words, as ``Editorial Comment``, that works of many authors have it."""
    return len(title_tokens(cited)) < MIN_CONTAINMENT_TOKENS


def article_first_author(article: dict[str, Any]) -> str:
    """Return the first author surname from a fetched article payload."""
    surnames = article_surnames(article)
    return surnames[0] if surnames else ""


def author_order_agreement(cited_authors: Sequence[str], article: dict[str, Any]) -> float:
    """Fraction of cited authors found at the same position in the PubMed author list."""
    if not cited_authors:
        return 0.0
    pairs = zip(cited_authors, article_surnames(article), strict=False)
    return sum(normalize_field(cited) == normalize_field(name) for cited, name in pairs) / len(cited_authors)


def build_comparison(parsed: ParsedReference, article: dict[str, Any] | None) -> dict[str, bool | None]:
    """Compare each cited field with a candidate record.

    ``None`` means there was nothing to compare: the field was not cited, the
    record has no value for it, or there is no record.
    """
    comparisons: dict[str, bool | None] = dict.fromkeys(COMPARED_FIELDS)
    if article is None:
        return comparisons
    for field in COMPARED_FIELDS:
        if field == "authors":
            comparisons[field] = check_co_authors(parsed.authors_text, article).agree
        elif field == "year" and (_is_earlier_edition(parsed, article) or _is_later_version(parsed, article)):
            continue
        elif (
            field == "last_page"
            and parsed.last_page
            and parsed.last_page in {part[2] for part in page_parts(article.get("pages"))}
        ):
            comparisons[field] = True
        else:
            comparisons[field] = _agrees(parsed, article, field)
    if parsed.book:
        comparisons["journal"] = _is_in_book(parsed.book, article)
    return comparisons


def _is_in_book(cited: str, article: dict[str, Any]) -> bool | None:
    """Whether a record is a part of the cited book; ``None`` while no source has named its book.

    PubMed has the series of a book as the journal: a chapter of ``Hypoxia: Translation in Progress`` stands in
    ``Adv Exp Med Biol`` 903. What the book is, or that the work is an article after all, ``container`` says, which
    comes from Crossref. The year or the number of a meeting is no part of the name of its proceedings. A book whose
    title shares most words with the cited one may be that book or not, so it decides nothing.
    """
    if is_journal_name(cited, article) or is_journal_name(_MEETING_COUNT_RE.sub("", cited), article):
        return True
    container = article.get("container") or {}
    books = container.get("books") or ()
    if any(is_same_book(cited, title) for title in books):
        return True
    # Crossref may name only the series (``Lecture Notes in Computer Science``), and PubMed the meeting.
    names = _journal_keys(str(article.get("journal") or ""), str(article.get("journal_abbrev") or ""))[0]
    if books and any(_is_nearly_named(cited, title) for title in (*books, *names)):
        return None
    return False if books or container.get("is_article") else None


def _is_nearly_named(cited: str, title: str) -> bool:
    """Whether two titles share most words, or the cited one is a short form.

    ``2023 IEEE EMBC``, ``CVPR``, ``Proc. IEEE Int. Conf. Robot. Autom.``
    """
    small = _JOURNAL_SMALL_WORDS | {"proceedings", "proc"}
    words, others = ([word for word in _book_words(name) if word not in small] for name in (cited, title))
    initials = "".join(word[0] for word in others)
    if words and all(
        word.isdecimal()
        or word in others
        or (len(word) >= _MIN_ACRONYM_LENGTH and (word in initials or any(other.startswith(word) for other in others)))
        for word in words
    ):
        return True
    shared = (Counter(words) & Counter(others)).total()
    return 2 * shared >= _NEAR_BOOK_THRESHOLD * (len(words) + len(others)) > 0


def is_same_book(cited: str, title: str) -> bool:
    """Whether two titles of a book are the same but for an edition, a subtitle or another ending that one leaves out.

    Crossref often has the main title only: ``Hypoxia`` for ``Hypoxia: Translation in Progress``.
    """
    names = [_book_words(name) for name in (cited, title)]
    main = [_book_words(name.split(":")[0]) for name in (cited, title)]
    if names[0] in (names[1], main[1]) or names[1] == main[0]:
        return bool(names[0])
    shorter, longer = sorted(names, key=len)
    within = len(shorter) >= _MIN_BOOK_WORDS and f" {' '.join(shorter)} " in f" {' '.join(longer)} "
    return within or is_journal_name(cited, {"journal": title})


def _book_words(title: str) -> list[str]:
    return [word for word in title_tokens(title) if word != "and"]


def online_year(article: dict[str, Any]) -> str:
    """The year an article came out ahead of its issue, when that has another year; else ``""``.

    Many references have it: styles ask for the version that was read, and Crossref, from which citation managers
    import, dates an article by whatever came first. A year long behind the issue is that of an archive. PubMed has
    no date for some of them, and ``crossref_online_date`` is the one that Crossref gave then.
    """
    online, issue = (
        str(article.get("epub_date") or article.get("crossref_online_date") or "")[:4],
        str(article.get("year") or ""),
    )
    if online == issue or not (online.isdigit() and issue.isdigit()):
        return ""
    return online if int(online) <= int(issue) + NEAR_YEAR_TOLERANCE else ""


def may_cite_online_year(parsed: ParsedReference, article: dict[str, Any]) -> bool:
    """Whether only the year of a reading differs, and could be that of an online publication."""
    wrong = [field for field, agrees in build_comparison(parsed, article).items() if agrees is False]
    return wrong == ["year"] and bool(online_year(article | {"epub_date": parsed.year}))


def _is_earlier_edition(parsed: ParsedReference, article: dict[str, Any]) -> bool:
    """Whether a chapter is cited with a year before its last revision, the only date that PubMed has for it."""
    gap = year_gap(parsed.year, article.get("year", ""))
    return bool(article.get("year_of_revision") and gap and parsed.year < str(article["year"]))


def _is_later_version(parsed: ParsedReference, article: dict[str, Any]) -> bool:
    """Whether a preprint is cited with a year behind that of its first version, which Crossref dates it by."""
    gap = year_gap(parsed.year, article.get("year", ""))
    return bool(article.get("first_version") and gap and parsed.year > str(article["year"]))


def _agrees(parsed: ParsedReference, article: dict[str, Any], field: str) -> bool | None:
    """Whether a cited field equals the record's value; ``None`` when one side has none."""
    if not (getattr(parsed, field) and record_value(article, field)):
        return None
    return _field_matches(parsed, article, field)


def _field_matches(parsed: ParsedReference, article: dict[str, Any], field: str) -> bool:
    """Whether one cited field equals the record's value, ignoring differences of notation only."""
    cited = str(getattr(parsed, field))
    if field == "pmid":
        return cited == str(article.get("pmid", ""))
    if field == "doi":
        return cited == normalize_article_doi(article.get("doi", ""))
    if field == "year" and cited in {article.get("electronic_year"), online_year(article)}:
        return True
    if field == "journal":
        # PubMed also knows names that share no wording with its own: ``CVPR``.
        container = article.get("container") or {}
        return not container.get("other_journal") and (
            is_journal_name(cited, article) or bool(container.get("journal"))
        )
    if field == "first_author":
        # PubMed may list a study group before the first person ("CRASH-2 trial collaborators, Shakur H").
        people = (author.get("last_name") for author in article.get("authors_full") or () if isinstance(author, dict))
        names = (article_first_author(article), str(next(filter(None, people), "")))
        # Some old records keep the initials in the surname ("RAO BS").
        return _surname_key(cited) in {
            _surname_key(name) for record_name in names for name in (record_name, *parse_author_surnames(record_name))
        } or (is_full_name(cited, article) or is_same_group(cited, article))
    if field == "issue":
        return issue_key(cited) == issue_key(record_value(article, "issue"))
    if field == "title":
        # Same words in the same order; punctuation, hyphenation, diacritics and
        # British/American spelling are not citation errors, nor is a subtitle left out.
        return _is_cited_title(cited, article) or bool(omitted_subtitle(parsed, article))
    return normalize_field(cited) == normalize_field(record_value(article, field))


def fields_not_checked(
    parsed: ParsedReference, article: dict[str, Any], comparison: dict[str, bool | None]
) -> dict[str, str]:
    """Name the fields that could not be compared although one side has a value, and why."""
    reasons: dict[str, str] = {}
    for field, matched in comparison.items():
        if matched is not None:
            continue
        if field == "authors":
            if not check_co_authors(parsed.authors_text, article).judged:
                reasons[field] = NOT_JUDGED
        elif field == "year" and _is_earlier_edition(parsed, article):
            reasons[field] = LAST_REVISION_ONLY
        elif field == "year" and _is_later_version(parsed, article):
            reasons[field] = FIRST_VERSION_ONLY
        elif field == "journal" and parsed.book:
            container = article.get("container") or {}
            if any(_is_nearly_named(parsed.book, title) for title in container.get("books", ())):
                reasons[field] = BOOK_NEARLY_NAMED
            else:
                unnamed = SERIES_ONLY if parsed.series else BOOK_UNKNOWN
                reasons[field] = BOOK_LOOKUP_FAILED if container.get("failed") else unnamed
        elif (
            field == "journal"
            and article.get("is_preprint")
            and comparison["doi"]
            and PREPRINT_RE.search(parsed.cleaned_text)
        ):
            reasons[field] = SERVER_NOT_NAMED
        elif getattr(parsed, field):
            is_label = field == "first_page" and parsed.first_page[:3].isalpha()
            reasons[field] = NO_PAGES if is_label else NOT_IN_RECORD
        elif field == "volume" and parsed.other_volume:
            continue
        elif field in BIBLIOGRAPHIC_FIELDS and record_value(article, field):
            reasons[field] = NOT_IN_CITATION
    if parsed.original_title:
        original = str(article.get("original_title") or "").strip("[]")
        if not original:
            reasons["original_title"] = TRANSLATION_ONLY
        elif not same_words(parsed.original_title, original):
            reasons["original_title"] = OTHER_ORIGINAL
    return reasons


def score_candidate(parsed: ParsedReference, article: dict[str, Any], comparison: dict[str, bool | None]) -> float:
    """Rank one candidate; a mis-cited year still earns credit for being close."""
    score = sum(weight for field, weight in _FIELD_WEIGHTS.items() if comparison.get(field) is True)
    if parsed.title:
        score += _TITLE_SIMILARITY_WEIGHT * article_title_similarity(parsed.title, article)
        if comparison.get("title") is True:
            score += _EXACT_TITLE_WEIGHT
    gap = year_gap(parsed.year, article.get("year", ""))
    if gap == 0:
        score += _EXACT_YEAR_WEIGHT
    elif gap is not None:
        score += max(0.0, _NEAR_YEAR_WEIGHT - _NEAR_YEAR_PENALTY_PER_YEAR * gap)
    if len(parsed.authors) > 1:
        score += _AUTHOR_ORDER_WEIGHT * author_order_agreement(parsed.authors, article)
    if comparison.get("issue") is True:
        score += _ISSUE_WEIGHT
    return score


def has_exact_title(parsed: ParsedReference, article: dict[str, Any], comparison: dict[str, bool | None]) -> bool:
    """Whether a record has the cited title, and no subtitle that the text leaves out."""
    return comparison["title"] is True and not omitted_subtitle(parsed, article)


def has_cited_title(parsed: ParsedReference, article: dict[str, Any], comparison: dict[str, bool | None]) -> bool:
    """Whether a record has exactly the cited title and nothing about its authors, journal and year speaks against it."""
    gap = year_gap(parsed.year, article.get("year", ""))
    return (
        has_exact_title(parsed, article, comparison)
        and comparison["first_author"] is not False
        and comparison["journal"] is not False
        and (gap is None or gap <= NEAR_YEAR_TOLERANCE or comparison["year"] is True)
    )


def rests_on_weak_evidence(
    parsed: ParsedReference, article: dict[str, Any], comparison: dict[str, bool | None]
) -> bool:
    """Whether a record agrees only in a way in which other records may agree as well.

    The parts of a series share the main title, and a paper that comes out every year has the title and the online
    year of one issue in common with the year of another. For a paper cited ahead of print it is the year or the date
    of the online publication that counts, and the year of an issue is the weak evidence.
    """
    if comparison["title"] is True and omitted_subtitle(parsed, article):
        return True
    if comparison["year"] is not True:
        return False
    if parsed.online:
        return not str(article.get("epub_date") or "").startswith(parsed.online)
    return parsed.year not in {str(article.get("year") or ""), article.get("electronic_year")}


def leaves_version_open(parsed: ParsedReference, article: dict[str, Any], comparison: dict[str, bool | None]) -> bool:
    """Whether the place may be that of another version of a Cochrane review, which came out in the same year.

    The versions share their title and their page, and only the issue tells them apart: the year as the volume,
    ``2015;2015:CD007830``, fits them all, and an issue that is not the one of the record may be that of another.
    """
    if comparison["year"] is not True or not is_cochrane_review(article):
        return False
    if (parsed.volume or parsed.other_volume) == str(article.get("year")):
        return not (comparison["volume"] and comparison["issue"])
    return comparison["issue"] is False and comparison["volume"] is None


def opens_with_cited_title(parsed: ParsedReference, article: dict[str, Any]) -> bool:
    """Whether a record has the cited title, or one that goes on behind it in whatever way: ``Title (Part 2)``."""
    return (
        not parsed.title
        or _is_cited_title(parsed.title, article)
        or bool(words_behind_cited_title(parsed, article))
        or lacks_only_the_year(parsed, article)
    )


def words_behind_cited_title(parsed: ParsedReference, article: dict[str, Any]) -> str:
    """What the title of a record has behind the cited one, or ``""``."""
    if not parsed.title or _is_cited_title(parsed.title, article):
        return ""
    return next(filter(None, (_divided_title(parsed.title, title)[1] for title in record_titles(article))), "")


def lacks_only_the_year(parsed: ParsedReference, article: dict[str, Any]) -> bool:
    """Whether the title has the year of the cited issue in front of the cited title or behind it.

    ``Cancer statistics, 2018.`` of 2018 cited as ``Cancer statistics``: the year says which of the yearly papers it is.
    """
    year = parsed.year
    if not (parsed.title and year) or year != str(article.get("year") or "") or _is_cited_title(parsed.title, article):
        return False
    return bool(re.match(rf"(?:in )?{year}\b", words_behind_cited_title(parsed, article))) or any(
        same_words(f"{year} {parsed.title}", title) for title in record_titles(article)
    )


def search_candidate_rejection(
    parsed: ParsedReference,
    article: dict[str, Any],
    comparison: dict[str, bool | None],
) -> str | None:
    """Return why a year-tolerant search hit is not the cited work, or ``None`` to accept it."""
    if parsed.title:
        if not fits_title(parsed, article):
            return "its title does not match the cited title"
        if parsed.book and comparison.get("journal") is not True:
            return _not_the_chapter(parsed, article, comparison)
        # A record without an author or journal cannot vouch for the cited one either.
        if all(getattr(parsed, field) and comparison.get(field) is not True for field in ("first_author", "journal")):
            return "its title is close, but neither its first author nor its journal agrees"
        if not any(comparison.values()):
            return "its title is close, but no field agrees"
        return None
    # ``Georgian Med News. 2013;(222):69-72.``: the issue stands for the volume that the journal does not count.
    if all(comparison.get(field) is True for field in _LOCATOR_FIELDS if field != "volume") and (
        comparison.get("volume") is True or (not parsed.volume and comparison.get("issue") is True)
    ):
        return None
    return "the cited first author, journal, volume and first page do not all agree"


def _not_the_chapter(
    parsed: ParsedReference, article: dict[str, Any], comparison: dict[str, bool | None]
) -> str | None:
    """Why a record that is not known to be in the cited book is not the cited chapter, or ``None``.

    Many books have a chapter of the same title, and an author writes several. A text that names no editors may cite
    an article, and the first author vouches for that one as in any other reference.
    """
    if comparison["first_author"] and not (parsed.chapter and parsed.chapter.named):
        return None
    gap = year_gap(parsed.year, article.get("year", ""))
    dated = comparison["title"] is True and gap is not None and gap <= NEAR_YEAR_TOLERANCE
    if comparison["first_author"] and (comparison["first_page"] or comparison["volume"] or dated):
        return None
    if dated and comparison["first_page"]:
        # The book, when it is known, tells whether only the author is cited wrongly: many have a preface on page vii.
        return None
    return f"{where_it_is(article)}, and too little else agrees"


def where_it_is(article: dict[str, Any]) -> str:
    """Where a record stands that is not known to be in the cited book, in words."""
    container = article.get("container") or {}
    if container.get("books"):
        return f'Crossref has it in "{container["books"][0]}"'
    journal = record_value(article, "journal")
    return f"it is an article in {journal}" if container.get("is_article") else f"PubMed has it in {journal}"


@dataclass(frozen=True, slots=True)
class IdentityEvidence:
    """Cited fields that agree or conflict with a record, excluding the lookup key that found it.

    Attributes:
        lookup_fields: Fields the resolution strategy matched by construction.
        agreeing: Independent cited fields that agree (a strong title match and
            a year within ``NEAR_YEAR_TOLERANCE`` count as agreeing).
        conflicting: Independent cited fields whose PubMed value differs. A
            field the record lacks is unconfirmed, not conflicting.
    """

    lookup_fields: frozenset[str]
    agreeing: tuple[str, ...]
    conflicting: tuple[str, ...]

    @property
    def corroborated(self) -> bool:
        """Whether enough independent fields agree to propose corrections."""
        return len(self.agreeing) >= MIN_CORROBORATING_FIELDS

    @property
    def different_work(self) -> bool:
        """Whether the record is another paper: nothing agrees, or title, first author and first page all differ.

        A mistyped PMID often lands in the same journal volume, so that much agreeing proves little.
        """
        return not self.agreeing or {"title", "first_author", "first_page"} <= set(self.conflicting)


def lookup_key_fields(method: str | None, comparison: dict[str, bool | None]) -> frozenset[str]:
    """Return the fields a resolution strategy matched by construction."""
    fields = _LOOKUP_KEY_FIELDS.get(method or "", frozenset())
    if method == "metadata_search":
        # The query also required the volume or the first page to match.
        fields |= {"volume" if comparison.get("volume") is True else "first_page"}
    if method == "locator_search":
        # Two of the three were enough to be found; a third one that agrees is evidence of its own.
        fields |= set([field for field in ("volume", "first_page", "year") if comparison.get(field) is True][:2])
    return fields


def record_value(article: dict[str, Any], field: str) -> str:
    """Return the PubMed value of one compared field in citation form."""
    if field in {"first_page", "last_page"}:
        pages = article.get("pages") or article.get("article_number")
        # ``EXDU``: pages without any number are one label.
        first = first_page_token(pages) or str(pages or "").strip()
        return first if field == "first_page" else last_page_token(pages)
    if field in {"volume", "issue"}:
        volume, issue = split_supplement(str(article.get("volume") or ""), str(article.get("issue") or ""))
        return volume if field == "volume" else issue
    if field == "journal":
        return str(article.get("journal_abbrev", "") or article.get("journal", "") or "")
    if field == "first_author":
        return article_first_author(article)
    if field == "authors":
        return listed_authors(article)
    value = str(article.get(field, "") or "")
    if field == "title":
        # What PubMed prints when it has neither the original title nor a translation.
        return "" if value.strip(" .") == "[Not Available]" else value.strip()
    return value


def identity_evidence(
    parsed: ParsedReference,
    article: dict[str, Any],
    comparison: dict[str, bool | None],
    *,
    method: str | None,
) -> IdentityEvidence:
    """Collect the independent cited fields that corroborate or contradict a record."""
    lookup_fields = lookup_key_fields(method, comparison)
    agreeing: list[str] = []
    conflicting: list[str] = []
    for field in _EVIDENCE_FIELDS:
        if field in lookup_fields or not record_value(article, field):
            continue
        agreement = _field_agreement(parsed, article, comparison, field)
        if agreement is True:
            agreeing.append(field)
        elif agreement is False:
            conflicting.append(field)
    return IdentityEvidence(lookup_fields, tuple(agreeing), tuple(conflicting))


def correction_blocker(
    parsed: ParsedReference,
    article: dict[str, Any],
    comparison: dict[str, bool | None],
    *,
    evidence: IdentityEvidence,
) -> CorrectionBlocker | None:
    """Return why the record is not anchored strongly enough to correct the citation, or ``None``."""
    if parsed.title and not fits_title(parsed, article):
        return "title_conflict"
    anchored_by_identifier = comparison.get("doi") is True or comparison.get("pmid") is True
    if (
        not parsed.title
        and not anchored_by_identifier
        and sum(1 for field in _LOCATOR_FIELDS if comparison.get(field) is True) < MIN_IDENTITY_LOCATOR_MATCHES
    ):
        return "few_locators"
    if not evidence.corroborated:
        return "weak_corroboration"
    return "other_place" if _is_elsewhere(parsed, article, comparison) else None


def _is_elsewhere(parsed: ParsedReference, article: dict[str, Any], comparison: dict[str, bool | None]) -> bool:
    """Whether the title of a record agrees in part only and its place does not.

    Its author may have written another paper of that name: the copy of a guideline in the cited journal, or the same
    chapter of another year.
    """
    if comparison["doi"] or comparison["pmid"] or comparison["first_page"] or not parsed.title:
        return False
    if comparison["journal"] is False and is_common_title(parsed.title) and words_behind_cited_title(parsed, article):
        return True
    if comparison["title"] or comparison["year"] is not False:
        return False
    if comparison["volume"] is not None:
        return not comparison["volume"]
    # ``2016 Alzheimer's disease facts and figures`` is not the paper of 2019.
    own_year = str(article.get("year"))
    return own_year in title_tokens(article.get("title")) and own_year not in title_tokens(parsed.title)


def build_corrections(
    parsed: ParsedReference,
    article: dict[str, Any],
    comparison: dict[str, bool | None],
    *,
    source: str = "pubmed",
) -> list[dict[str, str]]:
    """List the cited value and the ``source`` value of every mismatched field.

    A cited title that only stops early also names the ``omitted`` words. The title of a book is always Crossref's.
    """
    corrections: list[dict[str, str]] = []
    for field in CORRECTABLE_FIELDS:
        if comparison.get(field) is False:
            if field == "authors":
                corrections.append(_co_author_correction(parsed, article, source))
                continue
            if field == "journal" and parsed.book and (books := (article.get("container") or {}).get("books")):
                corrections.append({"field": "book", "cited": parsed.book, "crossref": books[0]})
                continue
            cited = str(getattr(parsed, field))
            value = nearest_title(cited, article) if field == "title" else record_value(article, field)
            correction = {"field": field, "cited": cited, source: value}
            if field == "title" and (omitted := _divided_title(cited, value)[1]):
                correction["omitted"] = omitted
            if field == "journal" and (article.get("container") or {}).get("other_journal"):
                correction["cited_is"] = "another journal"
            corrections.append(correction)
    return corrections


def _co_author_correction(parsed: ParsedReference, article: dict[str, Any], source: str) -> dict[str, str]:
    """The cited co-authors a record does not have, and its similar names or, without any, all its authors."""
    check = check_co_authors(parsed.authors_text, article)
    similar = all(check.nearest)
    value = ", ".join(check.nearest) if similar else record_value(article, "authors")
    correction = {"field": "authors", "cited": ", ".join(check.missing), source: value}
    return correction if similar else correction | {"listed": "all"}


def _divided_title(cited: str, record: str) -> tuple[str, str]:
    """A record title whose opening words are exactly the cited title, divided behind them; else two empty strings."""
    # The brackets around a translated title belong to no word of it.
    title = _TRANSLATION_BRACKETS_RE.sub(r"\1\2", _bare_title(record))
    cited_tokens, words = title_tokens(cited), list(_TITLE_WORD_RE.finditer(title))
    count = len(cited_tokens)
    if not count or len(words) <= count or title_tokens(title[: words[count].start()]) != cited_tokens:
        return "", ""
    return title[: words[count].start()], title[words[count].start() :]


def _field_agreement(
    parsed: ParsedReference,
    article: dict[str, Any],
    comparison: dict[str, bool | None],
    field: str,
) -> bool | None:
    """Whether one cited field agrees with the record; ``None`` when it was not cited."""
    if field == "title":
        return fits_title(parsed, article) if parsed.title else None
    if field == "year":
        gap = year_gap(parsed.year, article.get("year", ""))
        if gap is not None:
            return gap <= NEAR_YEAR_TOLERANCE or comparison["year"] is True
    return comparison.get(field)


def year_gap(cited: str, record: object) -> int | None:
    """Absolute year difference, or ``None`` when either side is not a year."""
    record_text = str(record or "")
    if not (cited.isdigit() and record_text.isdigit()):
        return None
    return abs(int(cited) - int(record_text))
