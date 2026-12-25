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
    fold_name,
    fold_text,
    is_full_name,
    listed_authors,
    parse_author_surnames,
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
NOT_IN_RECORD = "PubMed has no value"
NO_PAGES = "PubMed has no pages, and the cited label is no page number"
NOT_IN_CITATION = "not found in the cited text"
NOT_JUDGED = "a cited name fits no author of the record, but the names or the list of the record are incomplete"
LAST_REVISION_ONLY = "the record has only the year of the last revision"
TRANSLATION_ONLY = "the record has only the translated title"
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
_LOCATOR_FIELDS = ("first_author", "journal", "volume", "first_page")
_EVIDENCE_FIELDS = ("title", "first_author", "journal", "year", "volume", "first_page", "doi", "pmid")
# Fields each resolution strategy matched by construction: they cannot corroborate its own hit.
_LOOKUP_KEY_FIELDS: dict[str, frozenset[str]] = {
    "pmid": frozenset({"pmid"}),
    "doi_search": frozenset({"doi"}),
    "ecitmatch": frozenset({"journal", "year"}),
    "title_search": frozenset({"title"}),
    "metadata_search": frozenset({"first_author", "journal"}),
    "clause_search": frozenset({"title"}),
    "locator_search": frozenset({"first_author"}),
    "text_search": frozenset({"title"}),
}
CorrectionBlocker = Literal["title_conflict", "few_locators", "weak_corroboration"]
_IZE_RE = re.compile(r"(?<=[a-z])is(ation|ations|e|ed|es|ing)$")
# The letters that ``colour``, ``signalling`` and ``analogue`` have more than ``color``, ``signaling`` and ``analog``.
_LONGER_SPELLING_RE = re.compile(r"(?<=[a-z]{2}o)u(?=r)|(?<=l)l(?=(?:ed|ing|ers?)$)|(?<=og)ue(?=s?$)")
_TITLE_WORD_RE = re.compile(r"[^\W_]+")
# PubMed's marker on the title of a retracted or withdrawn article; ``integrity`` reports it.
_WITHDRAWAL_MARKER_RE = re.compile(r"^\W*(?:retracted|withdrawn)(?: article)?\s*:\s*", re.IGNORECASE)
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
_JOURNAL_PLACE_RE = re.compile(r"\s*\([^()]*\)\s*$")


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


def _stand_for(cited: list[str], name: list[str], known: list[str]) -> bool:
    """Whether each cited word is the word of a name, its opening, or what it is short for: ``Natl``, ``EFSA Journal``."""
    if len(cited) != len(name):
        return _TRAILING_COUNTRY.issuperset(cited[len(name) :] + name[len(cited) :]) and (
            min(len(cited), len(name)) >= _MIN_ACRONYM_LENGTH
            and _stand_for(cited[: len(name)], name[: len(cited)], known)
        )
    return all(
        full.startswith(word) or (word in known and _is_short_for(*sorted((word, full), key=len)))
        for word, full in zip(cited, name, strict=True)
    )


def _is_short_for(short: str, word: str) -> bool:
    """``Natl`` for ``National``: the letters of a word in their order, the first one included."""
    letters = iter(word)
    return short[0] == word[0] and all(letter in letters for letter in short)


def _telling_words(name: str) -> list[str]:
    return [word for word in name.split() if word not in _JOURNAL_SMALL_WORDS]


@lru_cache(maxsize=1024)
def _journal_keys(title: str, abbreviation: str) -> tuple[tuple[str, ...], frozenset[str], frozenset[str]]:
    """The normalized names of a journal, the abbreviation first; the full title and these without spaces; their initials.

    The names are the abbreviation, also up to the letter of a section (``Acta Crystallogr D Struct Biol``), and the
    title without its subtitle or ending, in each of its languages.
    """
    found = [abbreviation, *_SECTION_LETTER_RE.findall(abbreviation), *title.split(" = "), title]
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
    """The title of a record, and without the heading of its section: ``DRUG DEVELOPMENT. Phthalimide ...``."""
    title = plain_title(article.get("title"))
    bare = _bare_title(title)
    heading = _SECTION_HEADING_RE.match(bare)
    return list(dict.fromkeys((title, bare, bare[heading.end() :] if heading and not bare.isupper() else bare)))


def is_translated(article: dict[str, Any]) -> bool:
    """Whether PubMed has the title in brackets, as an English translation."""
    return plain_title(article.get("title")).startswith("[")


def title_tokens(title: object) -> list[str]:
    """Tokenize a title into letter/digit runs of any script, folding British/American spelling.

    Non-Latin titles keep their own words (a CJK run is one token), so two
    different Chinese or Cyrillic titles no longer both reduce to ``[]``.
    """
    # "CO(2)" and "CO2" are one word.
    words = _TITLE_WORD_RE.findall(fold_text(fold_title_scripts(_bare_title(title))))
    return [_folded_spelling(word) for word in words]


def _folded_spelling(word: str) -> str:
    word = _IZE_RE.sub(r"iz\1", word.replace("ae", "e").replace("oe", "e"))
    return _LONGER_SPELLING_RE.sub("", word)


def folded_word(word: str) -> str:
    """One word or sign of a text in the spelling that :func:`title_tokens` has."""
    return _folded_spelling(fold_text(word.translate(_SPELLED_SIGNS).strip()))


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
        elif field == "year" and _is_earlier_edition(parsed, article):
            continue
        elif (
            field == "last_page"
            and parsed.last_page
            and parsed.last_page in {part[2] for part in page_parts(article.get("pages"))}
        ):
            comparisons[field] = True
        elif getattr(parsed, field) and record_value(article, field):
            comparisons[field] = _field_matches(parsed, article, field)
    return comparisons


def _is_earlier_edition(parsed: ParsedReference, article: dict[str, Any]) -> bool:
    """Whether a chapter is cited with a year before its last revision, the only date that PubMed has for it."""
    gap = _year_gap(parsed.year, article.get("year", ""))
    return bool(article.get("year_of_revision") and gap and parsed.year < str(article["year"]))


def _field_matches(parsed: ParsedReference, article: dict[str, Any], field: str) -> bool:
    """Whether one cited field equals the record's value, ignoring differences of notation only."""
    cited = str(getattr(parsed, field))
    if field == "pmid":
        return cited == str(article.get("pmid", ""))
    if field == "doi":
        return cited == normalize_article_doi(article.get("doi", ""))
    if field == "year" and cited == article.get("electronic_year"):
        return True
    if field == "journal":
        return is_journal_name(cited, article)
    if field == "first_author":
        # PubMed may list a study group before the first person ("CRASH-2 trial collaborators, Shakur H").
        people = (author.get("last_name") for author in article.get("authors_full") or () if isinstance(author, dict))
        names = (article_first_author(article), str(next(filter(None, people), "")))
        # Some old records keep the initials in the surname ("RAO BS").
        return _surname_key(cited) in {
            _surname_key(name) for record_name in names for name in (record_name, *parse_author_surnames(record_name))
        } or is_full_name(cited, article)
    if field == "issue":
        return issue_key(cited) == issue_key(record_value(article, "issue"))
    if field == "title":
        # Same words in the same order; punctuation, hyphenation, diacritics and
        # British/American spelling are not citation errors.
        return any(same_words(cited, title) for title in record_titles(article))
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
        elif getattr(parsed, field):
            is_label = field == "first_page" and parsed.first_page[:3].isalpha()
            reasons[field] = NO_PAGES if is_label else NOT_IN_RECORD
        elif field in BIBLIOGRAPHIC_FIELDS and record_value(article, field):
            reasons[field] = NOT_IN_CITATION
    if parsed.original_title:
        reasons["original_title"] = TRANSLATION_ONLY
    return reasons


def score_candidate(parsed: ParsedReference, article: dict[str, Any], comparison: dict[str, bool | None]) -> float:
    """Rank one candidate; a mis-cited year still earns credit for being close."""
    score = sum(weight for field, weight in _FIELD_WEIGHTS.items() if comparison.get(field) is True)
    if parsed.title:
        score += _TITLE_SIMILARITY_WEIGHT * title_similarity(parsed.title, article.get("title", ""))
        if comparison.get("title") is True:
            score += _EXACT_TITLE_WEIGHT
    year_gap = _year_gap(parsed.year, article.get("year", ""))
    if year_gap == 0:
        score += _EXACT_YEAR_WEIGHT
    elif year_gap is not None:
        score += max(0.0, _NEAR_YEAR_WEIGHT - _NEAR_YEAR_PENALTY_PER_YEAR * year_gap)
    if len(parsed.authors) > 1:
        score += _AUTHOR_ORDER_WEIGHT * author_order_agreement(parsed.authors, article)
    if comparison.get("issue") is True:
        score += _ISSUE_WEIGHT
    return score


def search_candidate_rejection(
    parsed: ParsedReference,
    article: dict[str, Any],
    comparison: dict[str, bool | None],
) -> str | None:
    """Return why a year-tolerant search hit is not the cited work, or ``None`` to accept it."""
    if parsed.title:
        if not is_strong_title_match(parsed.title, article.get("title", "")):
            return "its title does not match the cited title"
        # A record without an author or journal cannot vouch for the cited one either.
        if all(getattr(parsed, field) and comparison.get(field) is not True for field in ("first_author", "journal")):
            return "its title is close, but neither its first author nor its journal agrees"
        return None
    # ``Georgian Med News. 2013;(222):69-72.``: the issue stands for the volume that the journal does not count.
    if all(comparison.get(field) is True for field in _LOCATOR_FIELDS if field != "volume") and (
        comparison.get("volume") is True or (not parsed.volume and comparison.get("issue") is True)
    ):
        return None
    return "the cited first author, journal, volume and first page do not all agree"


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
    if parsed.title and not is_strong_title_match(parsed.title, article.get("title", "")):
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
    return None


def build_corrections(
    parsed: ParsedReference,
    article: dict[str, Any],
    comparison: dict[str, bool | None],
    *,
    source: str = "pubmed",
) -> list[dict[str, str]]:
    """List the cited value and the ``source`` value of every mismatched field.

    A cited title that only stops early also names the ``omitted`` words.
    """
    corrections: list[dict[str, str]] = []
    for field in CORRECTABLE_FIELDS:
        if comparison.get(field) is False:
            if field == "authors":
                corrections.append(_co_author_correction(parsed, article, source))
                continue
            cited, value = str(getattr(parsed, field)), record_value(article, field)
            correction = {"field": field, "cited": cited, source: value}
            if field == "title" and (omitted := _omitted_title_words(cited, value)):
                correction["omitted"] = omitted
            corrections.append(correction)
    return corrections


def _co_author_correction(parsed: ParsedReference, article: dict[str, Any], source: str) -> dict[str, str]:
    """The cited co-authors a record does not have, and its similar names or, without any, all its authors."""
    check = check_co_authors(parsed.authors_text, article)
    similar = all(check.nearest)
    value = ", ".join(check.nearest) if similar else record_value(article, "authors")
    correction = {"field": "authors", "cited": ", ".join(check.missing), source: value}
    return correction if similar else correction | {"listed": "all"}


def _omitted_title_words(cited: str, record: str) -> str:
    """The rest of a record title whose opening words are exactly the cited title."""
    title = _bare_title(record)
    cited_tokens, words = title_tokens(cited), list(_TITLE_WORD_RE.finditer(title))
    count = len(cited_tokens)
    if not count or len(words) <= count or title_tokens(title[: words[count].start()]) != cited_tokens:
        return ""
    return title[words[count].start() :]


def _field_agreement(
    parsed: ParsedReference,
    article: dict[str, Any],
    comparison: dict[str, bool | None],
    field: str,
) -> bool | None:
    """Whether one cited field agrees with the record; ``None`` when it was not cited."""
    if field == "title":
        return is_strong_title_match(parsed.title, article.get("title", "")) if parsed.title else None
    if field == "year":
        year_gap = _year_gap(parsed.year, article.get("year", ""))
        if year_gap is not None:
            return year_gap <= NEAR_YEAR_TOLERANCE
    return comparison.get(field)


def _year_gap(cited: str, record: object) -> int | None:
    """Absolute year difference, or ``None`` when either side is not a year."""
    record_text = str(record or "")
    if not (cited.isdigit() and record_text.isdigit()):
        return None
    return abs(int(cited) - int(record_text))
