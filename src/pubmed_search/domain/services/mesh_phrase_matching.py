"""Deterministic MeSH phrase candidates and exact-term acceptance.

Design:
    Topic text is split into phrase candidates that never start or end with a
    function word or preposition and that keep hyphenated compounds intact.
    A lone comma may sit inside a candidate so inverted headings such as
    "Diabetes Mellitus, Type 2" stay whole; such a candidate only matches a
    term with a comma at the same place, so a comma list never merges into
    one concept. Candidates are tried longest first, and a vocabulary record
    is accepted only when the normalized phrase equals its preferred term or
    one of its entry terms. Normalization covers case, Unicode dashes,
    punctuation/hyphen spacing and a simple plural of the last word (exactly
    the forms the lookup searches); it never widens a phrase into a related
    concept. Anything weaker is a candidate for review, not a mapping.

Maintenance:
    Keep this module free of network access and provider payload shapes. NCBI
    adapters translate their responses into ``MeshRecord`` before matching.
    Lookup variants must normalize to the same key as their source phrase so a
    record found through a variant can still be verified by ``match_term``.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Literal

from .pubmed_boolean import boolean_operator

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

MAX_PHRASE_TOKENS = 6
MAX_TOPIC_TOKENS = 48
# Inverted headings: at most two commas ("Leukemia, Myeloid, Acute"), each followed by a
# short modifier ("Type 2", "Low Birth Weight").
MAX_INVERTED_COMMAS = 2
MAX_INVERTED_PART_TOKENS = 3
_MIN_SINGLE_TOKEN_CHARS = 2
# Plural folding needs both the singular and the plural to have at least this many letters
# ("gas", "bus" and "news" stay intact, so "new" never shares a key with "news").
_MIN_PLURAL_CHARS = 4
#: Shorter words begin too many others to be searched as the beginning of one.
MIN_TRUNCATED_CHARS = 4
# Shorter joined phrases turn up inside unrelated words.
_MIN_JOINED_CHARS = 8

RecordType = Literal["descriptor", "supplementary_concept", "publication_type"]
MatchedOn = Literal["preferred", "entry_term"]

# Words that may occur inside a MeSH term ("Length of Stay", "Head and Neck
# Neoplasms") but never begin or end one.
PHRASE_EDGE_STOPWORDS = frozenset(
    {
        "a",
        "about",
        "across",
        "after",
        "against",
        "among",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "before",
        "between",
        "but",
        "by",
        "during",
        "for",
        "from",
        "in",
        "into",
        "is",
        "its",
        "nor",
        "not",
        "of",
        "on",
        "onto",
        "or",
        "over",
        "per",
        "than",
        "that",
        "the",
        "their",
        "these",
        "this",
        "those",
        "through",
        "to",
        "toward",
        "towards",
        "under",
        "upon",
        "versus",
        "via",
        "vs",
        "was",
        "were",
        "with",
        "within",
        "without",
    }
)

_FIELD_TAG = re.compile(r"\[[^\]]*\]")
_TOKEN = re.compile(r"[^\W_]+(?:['’.\-][^\W_]+)*")
_KEY_TOKEN = re.compile(r"[^\W_]+")
_POSSESSIVE = re.compile(r"'s\b")
_OPTICAL_SIGN = re.compile(r"^\([^\w()]+\)|\([^\w()]+\)-?$")
_SEARCH_FIELDS: dict[RecordType, str] = {
    "descriptor": "MeSH Terms",
    "supplementary_concept": "Supplementary Concept",
    "publication_type": "Publication Type",
}

# Hyphen-like characters that join a compound (pre-eclampsia pasted with U+2011, Guillain-Barre
# typeset with an en dash): hyphen, non-breaking hyphen, figure dash, en dash, hyphen bullet,
# minus sign, small and full-width hyphen-minus. A soft hyphen (U+00AD) is an invisible break.
_HYPHENS = "\u2010\u2011\u2012\u2013\u2043\u2212\ufe63\uff0d"
_HYPHEN_TABLE = {**dict.fromkeys(map(ord, _HYPHENS), "-"), 0x00AD: None}
# Long dashes (em dash, horizontal bar, two/three-em dash, small and vertical em dashes) separate
# clauses in running text, but inside a single heading or lookup phrase they stand for a hyphen.
_LONG_DASHES = "\u2014\u2015\u2e3a\u2e3b\ufe31\ufe32\ufe58"
_TERM_DASH_TABLE = {**_HYPHEN_TABLE, **dict.fromkeys(map(ord, _LONG_DASHES), "-")}


def normalize_hyphens(text: str) -> str:
    """Unicode compatibility form with hyphen-like characters as ``-``; long dashes still separate."""
    return unicodedata.normalize("NFKC", text).translate(_HYPHEN_TABLE)


def normalize_term(text: str) -> str:
    """Unicode compatibility form of one heading or phrase, with every dash variant as ``-``."""
    return unicodedata.normalize("NFKC", text).translate(_TERM_DASH_TABLE)


#: Letters that have no decomposition into a plain letter and a mark.
_PLAIN_LETTERS = {"ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "æ": "ae", "œ": "oe", "ß": "ss", "ı": "i"}
_GREEK_NAME = re.compile(r"GREEK (SMALL|CAPITAL) LETTER (?:FINAL )?([A-Z]+)")


def plain_spelling(text: str) -> str:
    """*text* without diacritics and with Greek letters spelled out, as PubMed reads ``TNF-α`` and ``Sjögren``.

    Text without such letters is returned unchanged.
    """
    if text.isascii():
        return text
    letters = []
    for character in "".join(
        letter for letter in unicodedata.normalize("NFD", text) if not unicodedata.combining(letter)
    ):
        # The micro sign is a compatibility form of mu.
        greek = _GREEK_NAME.fullmatch(unicodedata.name(unicodedata.normalize("NFKC", character)[:1], ""))
        if greek:
            letters.append(greek[2].lower().replace("lamda", "lambda"))
        else:
            plain = _PLAIN_LETTERS.get(character.lower(), character)
            letters.append(plain.capitalize() if character.isupper() and plain != character else plain)
    return unicodedata.normalize("NFC", "".join(letters))


@dataclass(frozen=True)
class PhraseCandidate:
    """A contiguous topic phrase identified by its token span."""

    text: str
    start: int
    end: int

    @property
    def size(self) -> int:
        return self.end - self.start

    def overlaps(self, covered: set[int]) -> bool:
        return any(index in covered for index in range(self.start, self.end))


@dataclass(frozen=True)
class TopicPhrases:
    """Topic tokens, their segment membership and longest-first candidates."""

    tokens: tuple[str, ...]
    segment_ids: tuple[int, ...]
    candidates: tuple[PhraseCandidate, ...]
    truncated: bool = False


def _natural_key(term: str) -> str:
    """Comparison key of a term in natural word order: "Infarctions, Myocardial" is "myocardial infarction"."""
    return term_key(" ".join(reversed(term.split(", "))))


@dataclass(frozen=True)
class MeshRecord:
    """Vocabulary record reduced to the fields needed for exact matching.

    ``allowed_qualifiers`` are the subheadings MeSH allows with the heading
    (ESummary ``DS_Subheading``, written with ``and`` for ``&``); empty means
    unknown, not "none allowed".

    ``uid`` identifies the record within the vocabulary source that produced
    it (an E-utilities UID or a MeSH Unique ID). ``mesh_ui`` is the stable
    MeSH Unique ID (``D003693``, ``C000657744``) when known; compare records
    from different sources by it.
    """

    uid: str
    preferred: str
    entry_terms: tuple[str, ...] = ()
    tree_numbers: tuple[str, ...] = ()
    record_type: RecordType = "descriptor"
    allowed_qualifiers: tuple[str, ...] = ()
    mesh_ui: str | None = None

    @property
    def terms(self) -> tuple[str, ...]:
        return (self.preferred, *self.entry_terms)

    @property
    def term_keys(self) -> frozenset[str]:
        return frozenset(term_key(term) for term in self.terms)

    @property
    def search_field(self) -> str:
        return _SEARCH_FIELDS[self.record_type]

    @cached_property
    def distinct_entry_terms(self) -> tuple[str, ...]:
        """Entry terms that differ from the heading and each other by more than a plural or an inversion.

        "Room, Recovery" and "Recovery Rooms" are both "Recovery Room"; the
        form in natural word order is kept. Terms told apart only by an optical
        sign are left out: PubMed drops the sign, so "(-)-Ketamine"
        (esketamine) would search all ketamine.
        """
        # An inverted heading ("Diabetes Mellitus, Type 2") is not a phrase authors write; its natural form is.
        kept: dict[str, str] = {
            term_key(self.preferred): "",
            **({} if ", " in self.preferred else {_natural_key(self.preferred): ""}),
        }
        for term in sorted(self.entry_terms, key=lambda term: "," in term):
            if not _OPTICAL_SIGN.search(term):
                kept.setdefault(_natural_key(term), term)
        return tuple(term for term in kept.values() if term)

    def text_synonyms(self, limit: int) -> list[str]:
        """The first ``limit`` distinct entry terms."""
        return list(self.distinct_entry_terms[:limit])


@dataclass(frozen=True)
class TermMatch:
    """Evidence that a phrase equals one term of a record."""

    record: MeshRecord
    matched_on: MatchedOn
    matched_term: str


@dataclass(frozen=True)
class PhraseMapping:
    phrase: PhraseCandidate
    match: TermMatch


@dataclass(frozen=True)
class AmbiguousPhrase:
    phrase: PhraseCandidate
    matches: tuple[TermMatch, ...]


@dataclass(frozen=True)
class MappingSelection:
    """Confirmed mappings, ambiguous exact matches and topic text left unmapped."""

    confirmed: tuple[PhraseMapping, ...]
    ambiguous: tuple[AmbiguousPhrase, ...]
    unmapped: tuple[str, ...]


def _is_edge_word(token: str) -> bool:
    return token.casefold() in PHRASE_EDGE_STOPWORDS


def _has_letter(token: str) -> bool:
    return any(character.isalpha() for character in token)


def _segments(topic: str) -> list[tuple[list[str], bool]]:
    """Split on punctuation, quotes, field tags and PubMed operators; keep hyphenated words.

    Each segment says whether a lone comma separates it from the previous
    one (a possible inverted heading). PubMed operators include lowercase
    ``or``/``not`` but not ``and``, which may occur inside a heading ("Head
    and Neck Neoplasms"). Unicode hyphens join a compound like ``-`` does;
    long dashes separate.
    """
    text = _FIELD_TAG.sub(" | ", normalize_hyphens(topic))
    segments: list[tuple[list[str], bool]] = [([], False)]
    last_end = 0
    for match in _TOKEN.finditer(text):
        gap = text[last_end : match.start()]
        last_end = match.end()
        token = match.group()
        operator = boolean_operator(token) is not None
        if (gap.strip() or operator) and segments[-1][0]:
            segments.append(([], not operator and gap.strip() == ","))
        if not operator:
            segments[-1][0].append(token)
    return [(segment, comma) for segment, comma in segments if segment]


def parse_topic(
    topic: str,
    *,
    max_phrase_tokens: int = MAX_PHRASE_TOKENS,
    max_topic_tokens: int = MAX_TOPIC_TOKENS,
) -> TopicPhrases:
    """Return stopword-bounded phrase candidates ordered longest first, then left to right.

    A candidate may cross up to ``MAX_INVERTED_COMMAS`` lone commas, each
    followed by at most ``MAX_INVERTED_PART_TOKENS`` words, and keeps the
    commas in its text ("diabetes mellitus, type 2").
    """
    tokens: list[str] = []
    segment_ids: list[int] = []
    comma_starts: set[int] = set()
    truncated = False
    for segment_id, (segment, comma) in enumerate(_segments(topic)):
        for position, token in enumerate(segment):
            if len(tokens) >= max_topic_tokens:
                truncated = True
                break
            if comma and position == 0 and tokens:
                comma_starts.add(len(tokens))
            tokens.append(token)
            segment_ids.append(segment_id)

    candidates: list[PhraseCandidate] = []
    for start, first in enumerate(tokens):
        if _is_edge_word(first):
            continue
        commas = part = 0
        for end in range(start + 1, min(start + max_phrase_tokens, len(tokens)) + 1):
            last = end - 1
            if last > start and segment_ids[last] != segment_ids[last - 1]:
                inverted = last in comma_starts and commas < MAX_INVERTED_COMMAS
                if not inverted or _is_edge_word(tokens[last - 1]) or _is_edge_word(tokens[last]):
                    break
                commas, part = commas + 1, 0
            part += 1
            if commas and part > MAX_INVERTED_PART_TOKENS:
                break
            span = tokens[start:end]
            if _is_edge_word(span[-1]) or not any(_has_letter(token) for token in span):
                continue
            if len(span) == 1 and len(first) < _MIN_SINGLE_TOKEN_CHARS:
                continue
            text = "".join(
                (", " if index in comma_starts else " ") + token if index > start else token
                for index, token in enumerate(span, start=start)
            )
            candidates.append(PhraseCandidate(text, start, end))
    candidates.sort(key=lambda candidate: (-candidate.size, candidate.start))
    return TopicPhrases(tuple(tokens), tuple(segment_ids), tuple(candidates), truncated)


def _singular(token: str) -> str:
    """Singular of a simple plural when both forms have ``_MIN_PLURAL_CHARS`` letters ("news" stays).

    Exactly the pairs :func:`_toggle_plural` produces, so a phrase never
    shares a key with a form its own lookup would not search.
    """
    if not token.isalpha():
        return token
    if token.endswith("ies"):
        return token[:-3] + "y" if len(token) - 2 >= _MIN_PLURAL_CHARS else token
    if token.endswith("s") and not token.endswith(("ss", "us", "is")) and len(token) - 1 >= _MIN_PLURAL_CHARS:
        return token[:-1]
    return token


def _words(text: str) -> list[str]:
    folded = normalize_term(text).casefold().replace("’", "'")
    return _KEY_TOKEN.findall(_POSSESSIVE.sub("", folded))


def _key_tokens(text: str) -> tuple[str, ...]:
    return tuple(_singular(token) for token in _words(text))


def _surface_key(text: str) -> str:
    """Like :func:`term_key` but without plural folding (case, punctuation and hyphen spacing only)."""
    return "".join(_words(text))


def term_key(text: str) -> str:
    """Comparison key ignoring case, punctuation/hyphen spacing and simple plurals."""
    return "".join(_key_tokens(text))


def contains_phrase(container: str, phrase: str) -> bool:
    """Whether ``phrase`` is a contiguous word sequence of ``container`` under term normalization."""
    outer, inner = _key_tokens(container), _key_tokens(phrase)
    if not inner:
        return False
    return any(outer[index : index + len(inner)] == inner for index in range(len(outer) - len(inner) + 1))


def content_words(phrase: str) -> tuple[str, ...]:
    """The singular words of a phrase without prepositions and other words a term never begins with."""
    return tuple(word for word in _key_tokens(phrase) if word not in PHRASE_EDGE_STOPWORDS)


def word_stem(word: str) -> str:
    """The beginning a singular word shares with its plural ("therapy", "therapies")."""
    return word[:-1] if word.endswith("y") and len(word) > _MIN_PLURAL_CHARS else word


def word_distance(phrase: str, term: str) -> tuple[bool, int] | None:
    """How far *term* is from *phrase* when it holds all its words, in any order; else ``None``.

    The first value says whether a word is held only as the beginning of a longer one, the second how
    many more words *term* has. "C difficile infection" is held by "Clostridioides difficile
    Infection" in this way, and "postanesthesia care" by "Post-Anesthesia Care". A phrase of short
    words only ("flu", "MS") has to be held as whole words, since nearly any letters begin some term.
    This finds candidates; it is no evidence that the two mean the same.
    """
    wanted, held = content_words(phrase), content_words(term)
    if not wanted:
        return None
    more = max(0, len(held) - len(wanted))
    if set(wanted) <= set(held):
        return False, more
    if not any(len(word) >= MIN_TRUNCATED_CHARS for word in wanted):
        return None
    key = "".join(wanted)
    if all(any(word.startswith(word_stem(part)) for word in held) for part in wanted) or (
        len(key) >= _MIN_JOINED_CHARS and key in "".join(held)
    ):
        return True, more
    return None


def _toggle_plural(word: str) -> str | None:
    """Inverse of ``_singular`` for the last word, so both forms share one term key."""
    if not word.isalpha() or len(word) < _MIN_PLURAL_CHARS:
        return None
    lower = word.casefold()
    if lower.endswith("ies"):
        return word[:-3] + "y" if len(word) - 2 >= _MIN_PLURAL_CHARS else None
    if lower.endswith(("ss", "us", "is")):
        return None
    if lower.endswith("s"):
        return word[:-1] if len(word) - 1 >= _MIN_PLURAL_CHARS else None
    if lower.endswith("y") and lower[-2] not in "aeiou":
        return word[:-1] + "ies"
    return word + "s"


def lookup_variants(phrase: str) -> tuple[str, ...]:
    """Surface forms to search exactly: as written, hyphen spaced/closed, last-word plural toggled.

    A slash between words is also searched as a hyphen: MeSH spells such
    compounds with hyphens ("Ischemia-Reperfusion Injury"), and db=mesh finds
    no record for the slashed form. Every Unicode dash variant is searched as
    an ASCII hyphen.
    """
    phrase = normalize_term(phrase)
    forms = [phrase]
    if "/" in phrase:
        forms.append(phrase.replace("/", "-"))
    for form in list(forms):
        if "-" in form:
            forms.extend([form.replace("-", " "), form.replace("-", "")])
    variants: list[str] = []
    for form in forms:
        variants.append(form)
        head, _, last = form.rpartition(" ")
        toggled = _toggle_plural(last)
        if toggled:
            variants.append(f"{head} {toggled}" if head else toggled)
    key = term_key(phrase)
    unique: dict[str, str] = {}
    for variant in variants:
        if term_key(variant) == key:
            unique.setdefault(variant.casefold(), variant)
    return tuple(unique.values())


def exact_form(text: str) -> str:
    """Literal comparison form: Unicode compatibility, dash variants, case and whitespace folded."""
    return " ".join(normalize_term(text).casefold().split())


def _comma_parts(text: str) -> tuple[str, ...]:
    return tuple(key for part in text.split(",") if (key := term_key(part)))


def match_term(phrase: str, record: MeshRecord) -> TermMatch | None:
    """Accept only a preferred-term or entry-term equality; literal equality wins over normalization.

    A plural is folded only where :func:`lookup_variants` searches it (the
    last word), so a record found through another phrase can never confirm
    a form this phrase would not have searched ("patients care" never
    matches "Patient Care"). A phrase containing a comma only matches a term
    with commas at the same word boundaries ("diabetes mellitus, type 2" =
    "Diabetes Mellitus, Type 2"), so "anxiety, depression" never matches
    "Anxiety Depression".
    """
    terms = record.terms
    literal = exact_form(phrase)
    for index, term in enumerate(terms):
        if exact_form(term) == literal:
            return TermMatch(record, "preferred" if index == 0 else "entry_term", term)
    key = term_key(phrase)
    if not key:
        return None
    searched = {_surface_key(variant) for variant in lookup_variants(phrase)}
    parts = _comma_parts(phrase) if "," in phrase else None
    for index, term in enumerate(terms):
        if term_key(term) != key or _surface_key(term) not in searched:
            continue
        if parts is None or _comma_parts(term) == parts:
            return TermMatch(record, "preferred" if index == 0 else "entry_term", term)
    return None


def resolve_matches(matches: Sequence[TermMatch]) -> TermMatch | None:
    """Return the single defensible match, or None when several records claim the phrase."""
    unique = list({match.record.uid: match for match in matches}.values())
    if len(unique) == 1:
        return unique[0]
    preferred = [match for match in unique if match.matched_on == "preferred"]
    if len(preferred) > 1:
        # A pharmacological-action shadow can repeat a descriptor heading.
        preferred = [match for match in preferred if match.record.tree_numbers] or preferred
    return preferred[0] if len(preferred) == 1 else None


def is_literal(phrase: str, match: TermMatch) -> bool:
    """Whether the vocabulary spells the phrase as written, but for case, spacing and dashes."""
    return exact_form(match.matched_term) == exact_form(phrase)


def matches_for(phrase: str, records: Iterable[MeshRecord]) -> list[TermMatch]:
    """The records that hold the phrase: those that spell it as written, or else those that hold a folded form.

    MeSH keeps apart what folding joins: "Insulin" and "Insulins" are two headings, and "Retin-A" is an
    entry term of Tretinoin that only without its hyphen is a plural of "Retina".
    """
    matches = [match for record in records if (match := match_term(phrase, record)) is not None]
    return [match for match in matches if is_literal(phrase, match)] or matches


def _unmapped(topic: TopicPhrases, covered: set[int]) -> tuple[str, ...]:
    phrases: list[str] = []
    run: list[str] = []

    def flush() -> None:
        if run and any(_has_letter(token) for token in run):
            phrases.append(" ".join(run))
        run.clear()

    for index, token in enumerate(topic.tokens):
        if index and topic.segment_ids[index] != topic.segment_ids[index - 1]:
            flush()
        if index in covered or _is_edge_word(token):
            flush()
            continue
        run.append(token)
    flush()
    return tuple(dict.fromkeys(phrases))


def select_mappings(topic: TopicPhrases, records_by_key: Mapping[str, Sequence[MeshRecord]]) -> MappingSelection:
    """Greedy longest-first cover: a confirmed or ambiguous phrase hides overlapping shorter ones."""
    covered: set[int] = set()
    confirmed: list[PhraseMapping] = []
    ambiguous: list[AmbiguousPhrase] = []
    for candidate in topic.candidates:
        if candidate.overlaps(covered):
            continue
        matches = matches_for(candidate.text, records_by_key.get(term_key(candidate.text), ()))
        if not matches:
            continue
        chosen = resolve_matches(matches)
        if chosen is None:
            unique = tuple({match.record.uid: match for match in matches}.values())
            ambiguous.append(AmbiguousPhrase(candidate, unique))
        else:
            confirmed.append(PhraseMapping(candidate, chosen))
        covered.update(range(candidate.start, candidate.end))
    confirmed.sort(key=lambda mapping: mapping.phrase.start)
    ambiguous.sort(key=lambda item: item.phrase.start)
    return MappingSelection(tuple(confirmed), tuple(ambiguous), _unmapped(topic, covered))
