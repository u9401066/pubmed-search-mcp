"""Who the authors of a cited reference are, and whether a record has them too.

A list of names is cited in many forms: ``Lubis LD``, ``Lubis, L. D.``,
``Lokot Donna Lubis``, only the first ones before ``et al.``, or the first
nineteen, an ellipsis and the last. The same person is also spelled in several
ways: one of two surnames, another transliteration, no diacritics. So a cited
name counts as missing from the record only when nothing about it fits, and
only when the text is plainly a personal name and PubMed's list is complete.
Whatever stays open is reported as not checked, never as an error. The surname
decides; initials that fit nobody of that surname are only mentioned, because
people sign with one name here and another there.

This module performs no I/O.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import get_close_matches
from functools import lru_cache
from itertools import pairwise
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

MAX_PARSED_AUTHORS = 12
#: Names of a record that a correction lists before it only counts them.
_MAX_LISTED_AUTHORS = 12

NAME_WORD_RE = re.compile(r"[^\W\d_][\w'’-]*")
NAME_PARTICLES = frozenset(
    """
    a al and af av bin d da dal das de degli del della den der des di do dos du e el et for ibn in l la las le
    lo los of on s t te ten ter the to und v van vom von y zu zum zur
    """.split()  # noqa: SIM905 - a word list reads better as text
)
_INITIALS_ONLY_RE = re.compile(r"^(?:(?:[A-Z]\.?\s*-?\s*){1,4}|(?:[^\W\d_]\.[\s-]*){0,5}[^\W\d_]\.?)$")
ET_AL_RE = re.compile(r"\bet\s*al\b\.?", re.IGNORECASE)
_AUTHOR_SPLIT_RE = re.compile(r"\s*(?:[,;&]|\band\b|\s/\s)\s*")
# ``Smith JR Jr`` and ``Smith, J. R., III`` are Smith.
# But ``Hutchinson IV`` has the initials I. V.: only ``Smith J IV`` and ``John Smith IV`` are the fourth.
_GENERATION_RE = re.compile(
    r"(?<=\w)[.,]*\s+(?:Jr|Sr|2nd|3rd|4th|III)\b\.?|(?P<name>[A-Z]|\w\s+[^\W\d_]{2,})[.,]*\s+IV\b\.?"
)
# A given name in the place of the initials: ``Smith, John A.`` and ``Smith, J. Alan``.
_GIVEN_NAME_RE = re.compile(r"(?:[^\W\d_a-z]\.?\s){0,3}[^\W\d_a-z][^\W\d_]*[a-zß-öø-ÿ]")
_FIRST_NAME_COMMA_RE = re.compile(r"[^,;&]+,")
_LEADING_INITIALS_RE = re.compile(r"^(?:[^\W\d_]\.[\s-]*)+(?=\S)")
_NON_NAME_CHARS_RE = re.compile(r"[^\w\s'’-]|[\d_]")
# The number of a trial is a part of the name of its group: ``CRASH-2 Collaborators``.
_NON_GROUP_CHARS_RE = re.compile(r"[^\w\s'’-]|_")
# So is the year in the first half of ``GBD 2019 Diseases and Injuries Collaborators``; ``Smith J1`` is a footnote.
_NUMBERED_NAME_RE = re.compile(r"[^\W\d_].*\d\s+[^\W\d_]{3,}")
_MAX_INITIALS_TOKEN_LENGTH = 4
_MAX_UNDOTTED_INITIALS = 2
# ``K LEE``: a surname in capitals behind its initials; ``O JH`` is the surname O.
_MIN_CAPITAL_SURNAME = 3

# ``Goley ED`` has these initials, and ``Smith, Ed`` this name.
_EDITOR_RE = re.compile(
    r"\(\s*(?i:eds?|trans|hrsg)\b|,\s*(?:eds?|trans|hrsg)\b|\b(?i:editors?|edited|translators?|herausgeber)\b"
)
_GROUP_WORDS = frozenset(
    """
    academy association authors behalf board center centers centre centres clinic club collaboration
    collaborative collaborators college commission committee community company consortium cooperative
    corporation council department directorate federation force foundation group groups hospital initiative
    institute institutes institution investigators laboratory league ministry network office organisation
    organization panel participants partnership program programme project registry school section service
    services society study surveillance taskforce team trial trialists union unit university workgroup writing
    """.split()  # noqa: SIM905 - a word list reads better as text
)
# What else says nothing about which group it is.
_NO_NAME_WORDS = frozenset({"in", "members", "research", "task", "trials", "work", "working"})
_SMALL_WORDS = NAME_PARTICLES | {"an", "and", "in", "with"}

# The last sentence of a title, without what leads to the name of a group.
_TITLE_GROUP_RE = re.compile(
    r"(?<=[.?!]) (?P<group>(?:(?i:for|by|on behalf of|from) (?i:the )?|(?i:the ))?(?P<name>[A-Z][^.?!:]{3,150}?)\W*)$"
)
_VERSUS_RE = re.compile(r"\b(?:versus|vs)\b")
_GROUP_ENDINGS = frozenset(
    "collaboration collaborators consortium group groups investigators network team trialists workgroup".split()  # noqa: SIM905
)
# ``Results of the ABC Study Group`` is part of a title.
_REPORT_WORDS = frozenset(
    "analysis consensus guideline guidelines position recommendations report results statement update".split()  # noqa: SIM905
)

# Letters without a diacritic to strip.
_PLAIN_LETTERS = str.maketrans({"ø": "o", "æ": "a", "œ": "o", "ß": "ss", "ł": "l", "đ": "d", "ı": "i"})
# The same letters in PubMed's index of title words: ``prædiktor`` is ``praediktor``.
_INDEXED_LETTERS = _PLAIN_LETTERS | str.maketrans({"æ": "ae", "œ": "oe", "ð": "d", "þ": "th"})
_UMLAUT_E_RE = re.compile(r"(?<=[aou])e")
# What one name becomes in another transliteration: Yurov, Jurov, Iurov; Åkesson, Aakesson; Tchekhov, Chekhov.
_TRANSLITERATIONS = tuple(
    (re.compile(pattern), plain)
    for pattern, plain in (
        (r"shch|sch|sh", "s"),
        (r"tch|tsch|cz", "ch"),
        (r"kh", "h"),
        (r"ts|tz", "c"),
        (r"ck", "k"),
        (r"ph", "f"),
        (r"x", "ks"),
        (r"w", "v"),
        # Before "j" and "y" become "i": Jiang is not Yang.
        (r"(.)\1+", r"\1"),
        (r"[jy]", "i"),
    )
)
_MIN_NAME_PART = 3
_DOUBLED_LETTER_RE = re.compile(r"(\w)\1")
_DEGREES = frozenset(["PhD", "Ph.D", "PharmD", "MSc", "BSc", "DSc", "MPH", "DrPH", "DPhil", "MBBS", "FACS", "FRCP"])
# First letters that change with the transliteration or the language: Yuri, Juri, Iuri; Carl, Karl.
_SAME_INITIALS = str.maketrans("jykhw", "iicgv")

_BEHALF_RE = re.compile(r"\W*(?:and|for|with|(?:on|in)\s+(?:behalf|representation)\s+of)\s+the\b", re.IGNORECASE)
# ``Collett JJr``
_BLOCK_WORD_RE = re.compile(r"[^\W_]+?(?=Jr\b)|[^\W_]+")
_TRAILING_AND_RE = re.compile(r"(?:[\s,;&/]|(?<=\W)(?:and|et|und|y)\s)+$")
# ``WU, Z.Q.``: the surname looks like initials.
_CAPITAL_SURNAME_RE = re.compile(
    r"\b[^\W\d_a-z]{2,4}(?=,\s*(?:[^\W\d_a-z]$|(?:[^\W\d_a-z]\.[\s-]?)+(?:[^\W\d_a-z]?$|[.,;&/]|and\b)))"
)
_INITIALS_WORD_RE = re.compile(r"[^\W\d_a-z]{1,4}")
_BETWEEN_NAMES = frozenset({"and", "And", "AND", "et", "al", "with", "others", "und", "y"})
_GENERATIONS = frozenset({"Jr", "Sr", "II", "III", "IV", "2nd", "3rd", "4th"})
_MAX_GIVEN_NAMES = 5
_MAX_SURNAME_WORDS = 6
#: How far a name that is not the record's may reach among names that are.
_MAX_STRANGE_WORDS = 10

NameForm = Literal["initials", "given", "bare"]


@dataclass(frozen=True, slots=True)
class CitedName:
    """One name of an author block; ``text`` is the name as cited without its initials."""

    surname: str
    text: str
    form: NameForm
    initials: str = ""


@dataclass(frozen=True, slots=True)
class CoAuthorCheck:
    """The cited authors after the first, held against a record.

    Attributes:
        missing: Names that are not among the record's authors.
        nearest: For each of them the record's author with a similar name, or ``""``.
        judged: False when a name fits nobody and may still be right, so that nothing can be said about it.
        reordered: Whether real authors stand in another order than in the record.
        compared: How many cited names were looked for.
        other_initials: Names, the first one included, with a surname of the record and initials that fit nobody who
            has it; each with the names of the record.
    """

    missing: tuple[str, ...] = ()
    nearest: tuple[str, ...] = ()
    judged: bool = True
    reordered: bool = False
    compared: int = 0
    other_initials: tuple[tuple[str, str], ...] = ()

    @property
    def agree(self) -> bool | None:
        """The comparison in the terms of the other fields; ``None`` when there is nothing to say."""
        if self.missing:
            return False
        return True if self.compared and self.judged else None


@lru_cache(maxsize=8192)
def fold_text(value: object) -> str:
    """Lowercase and strip diacritics so ``Müller`` and ``Muller`` compare equal."""
    decomposed = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(char for char in decomposed if not unicodedata.combining(char)).lower()


@lru_cache(maxsize=8192)
def fold_letters(value: str) -> str:
    """:func:`fold_text`, and the letters without a diacritic as PubMed's index has them: ``ß``, ``æ``, ``ø``, ``ł``."""
    return fold_text(value).translate(_INDEXED_LETTERS)


def fold_name(name: str) -> str:
    """The letters of a normalized name: ``muller`` for ``mueller``, ``ostergaard`` for ``østergaard``."""
    return _UMLAUT_E_RE.sub("", name.translate(_PLAIN_LETTERS))


def is_initials(text: str) -> bool:
    """Whether a fragment is only author initials (``A``, ``J.A``, ``D. S.``).

    Undotted runs longer than two letters (``JAMA``, ``BMJ``) are journal
    abbreviations, not initials.
    """
    stripped = text.strip()
    if not _INITIALS_ONLY_RE.match(stripped):
        return False
    letters = [part for part in re.split(r"[\s.-]+", stripped) if part]
    return "." in stripped or max(map(len, letters)) == 1 or len("".join(letters)) <= _MAX_UNDOTTED_INITIALS


def reads_like_names(text: str) -> bool:
    """Whether every word that is no name particle starts with a capital."""
    return not any(
        len(word) > 1 and word.islower() and word not in NAME_PARTICLES for word in NAME_WORD_RE.findall(text)
    )


def cited_names(authors_text: str) -> list[CitedName]:
    """The names of an author block in cited order, without initials and ``et al.``."""
    text = _GENERATION_RE.sub(lambda match: match["name"] or "", ET_AL_RE.sub(" ", authors_text or ""))
    text = _CAPITAL_SURNAME_RE.sub(lambda surname: surname[0].title(), text)
    chunks = _AUTHOR_SPLIT_RE.split(text)
    # MLA and Chicago write names out: ``Frank, Vibeke A., and Maria Herold``.
    opens_with_group = _has_group_word(re.split("[,;]", text, maxsplit=1)[0])
    written_out = (
        not opens_with_group
        and len(chunks) > 1
        and _FIRST_NAME_COMMA_RE.match(text) is not None
        and _GIVEN_NAME_RE.match(chunks[1]) is not None
        and (first := _name(chunks[0])) is not None
        and first.surname == chunks[0].strip(" '’-")
    )
    if written_out:
        del chunks[1]
    names: list[CitedName] = []
    for position, chunk in enumerate(chunks):
        if names and chunk.strip(" .") in _DEGREES:
            continue
        in_a_group = position == 0 and opens_with_group and _NUMBERED_NAME_RE.match(chunk) is not None
        if (name := _name(chunk, in_a_group=in_a_group)) is not None:
            if written_out and position == 0:
                name = CitedName(name.surname, name.text, "given")
            elif written_out and name.form == "given":
                *given, surname = name.surname.split()
                name = CitedName(surname, name.text, "given", _first_letters(" ".join(given)))
            names.append(name)
        elif names and is_initials(chunk):
            # ``Lubis, L. D.``; behind a whole name it is a degree or another short name.
            last = names[-1]
            letters = last.initials if last.form == "initials" else _first_letters(chunk)
            names[-1] = CitedName(last.surname, last.text, "initials", letters)
    return names


def parse_author_surnames(authors_text: str) -> tuple[str, ...]:
    """Return cited author surnames in order, ignoring initials and ``et al.``."""
    return tuple(name.surname for name in cited_names(authors_text)[:MAX_PARSED_AUTHORS])


def _first_letters(text: str) -> str:
    """The initials in a text: ``LD`` for ``L. D.``, ``LD`` and ``Lokot Donna``."""
    words = re.findall(r"[^\W\d_]+", text)
    return "".join(word if word.isupper() and len(word) <= _MAX_INITIALS_TOKEN_LENGTH else word[0] for word in words)


def _name(chunk: str, *, in_a_group: bool = False) -> CitedName | None:
    """Read one ``Surname AB``, ``A. B. Surname`` or ``Given Surname`` chunk; ``None`` for initials alone.

    The numbers in the name of a group stay, also in a part of it that has no word for a group itself.
    """
    stripped = chunk.strip()
    if not stripped or is_initials(stripped):
        return None
    bare = _LEADING_INITIALS_RE.sub("", stripped)
    # A lone quotation mark is no initial: ``Corrigendum to '``.
    strange = _NON_GROUP_CHARS_RE if in_a_group or _has_group_word(bare) else _NON_NAME_CHARS_RE
    tokens = [token for token in strange.sub(" ", bare).split() if token.strip("'’-")]
    count = len(tokens)
    last = tokens[-1] if tokens else ""
    letters = _first_letters(stripped.removesuffix(bare))
    if count > 1 and len(tokens[0]) == 1 < len(last) and (len(last) >= _MIN_CAPITAL_SURNAME or not last.isupper()):
        while len(tokens) > 1 and len(tokens[0]) == 1:
            letters += tokens.pop(0)
    else:
        in_capitals = tokens and len(tokens[0]) > 1 and tokens[0].isupper()
        while len(tokens) > 1 and (
            len(tokens[-1]) == 1 or (tokens[-1][:2].isupper() and len(tokens[-1]) <= _MAX_INITIALS_TOKEN_LENGTH)
        ):
            if in_capitals and len(tokens) < count and len(tokens[-1]) > 1 and len(letters) <= _MAX_UNDOTTED_INITIALS:
                # ``DE SOET JJ`` and ``GARCIA DIAZ M``: what stands before the initials is the surname.
                break
            letters = tokens.pop() + letters
    surname = " ".join(tokens).strip(" '’-")
    if not surname:
        return None
    form: NameForm
    if len(tokens) < count or bare != stripped:
        form = "initials"
    else:
        form = "given" if sum(token not in NAME_PARTICLES for token in tokens) > 1 else "bare"
    return CitedName(surname, surname, form, letters if form == "initials" else "")


def article_surnames(article: dict[str, Any]) -> list[str]:
    """Return PubMed author surnames (or collective names) in record order."""
    details = article.get("authors_full")
    people = [author for author in details if isinstance(author, dict)] if isinstance(details, list) else []
    if names := [str(name) for author in people if (name := author.get("last_name") or author.get("collective_name"))]:
        return names
    authors = article.get("authors")
    listed = map(str, authors if isinstance(authors, list) else ())
    return [author.split(" ", 1)[0] for author in listed if author.strip()]


def listed_authors(article: dict[str, Any]) -> str:
    """The surnames of a record in one line; a long list ends with the number left out."""
    names = article_surnames(article)
    rest = len(names) - _MAX_LISTED_AUTHORS
    return ", ".join(names[:_MAX_LISTED_AUTHORS]) + (f" and {rest} more" if rest > 0 else "")


@dataclass(frozen=True, slots=True)
class _RecordName:
    """One author of a record.

    ``parts`` are the words of the surname, ``fore_names`` those of the given names and ``letters`` their first letters,
    ``given`` holds the ones that tell a person, and ``whole`` is the full name in both orders.
    """

    name: str
    keys: frozenset[str]
    parts: frozenset[str]
    given: frozenset[str]
    whole: frozenset[str]
    letters: frozenset[str]
    initials: str
    fore_names: frozenset[str]
    is_group: bool

    @property
    def shown(self) -> str:
        """The name with its initials."""
        return f"{self.name} {self.initials}".strip()


def check_co_authors(authors_text: str, article: dict[str, Any]) -> CoAuthorCheck:
    """Look for every cited author after the first in a record.

    An author the citation leaves out is no error: every style shortens long lists.
    """
    cited = cited_names(authors_text)
    recorded = _recorded_names(article)
    if not cited or not recorded:
        return CoAuthorCheck()
    # PubMed may have cut the list, name only a study group, or print the editors of a book elsewhere.
    whole = (
        article.get("authors_complete") is not False
        and any(not author.is_group for author in recorded)
        and not _EDITOR_RE.search(authors_text)
    )
    groups = [author.parts for author in recorded if author.is_group]
    forms = {name.form for name in cited}
    # A group is divided at its commas too: "National Heart, Lung, and Blood Institute".
    names_a_group = _has_group_word(authors_text)
    missing: list[CitedName] = []
    places: list[list[int]] = [_places(cited[0], recorded)]
    judged = True
    for name in cited[1:]:
        if found := _places(name, recorded, written_out=cited[0].form == "given"):
            places.append(found)
        elif not _in_a_group(name, groups):
            if (
                whole
                and not (names_a_group and not groups and name.form == "given")
                and _is_person(name, recorded, forms)
            ):
                missing.append(name)
            else:
                judged = False
    people = {fold_text(author.name): author.name for author in recorded if not author.is_group}
    nearest = [
        people[close[0]] if (close := get_close_matches(fold_text(name.surname), people, n=1, cutoff=0.7)) else ""
        for name in missing
    ]
    return CoAuthorCheck(
        missing=tuple(name.text for name in missing),
        nearest=tuple(nearest),
        judged=judged,
        reordered=_out_of_order(places),
        compared=len(cited) - 1,
        other_initials=tuple(_other_initials(cited, recorded)),
    )


def _other_initials(cited: list[CitedName], recorded: list[_RecordName]) -> list[tuple[str, str]]:
    """The cited names whose initials fit no author of that surname, each with the names that the record has."""
    found = []
    for name in cited:
        key = _key(name.text if name.form == "initials" else name.surname)
        same = [author for author in recorded if key in author.keys and not author.is_group]
        letters = _letters(name.initials)
        if letters and same and all(author.letters and letters[0] not in author.letters for author in same):
            found.append((f"{name.surname} {name.initials}", ", ".join(author.shown for author in same)))
    return found


@lru_cache(maxsize=8192)
def _letters(initials: str) -> str:
    return fold_text(initials).translate(_PLAIN_LETTERS).translate(_SAME_INITIALS)


def is_full_name(name: str, article: dict[str, Any]) -> bool:
    """Whether a name is the full one of a record's first person: ``Aly Rasha`` for Rasha Aly."""
    people = [author for author in _recorded_names(article) if not author.is_group]
    return bool(people) and _key(name) in people[0].whole


def is_same_group(cited: str, article: dict[str, Any]) -> bool:
    """Whether a cited group is the one that a record names first: ``CRASH-2 Collaborators``, ``CRASH-2 trial collaborators``.

    The words for a group tell nothing. An acronym may stand for a name that has it, ``SEARCH``, or that it is made of:
    ``ACCORD Study Group`` for ``Action to Control Cardiovascular Risk in Diabetes Study Group``.
    """
    first = next(iter(_recorded_names(article)), None)
    if first is None or not first.is_group or not _has_group_word(cited):
        return False
    here, there = _telling_group_words(cited), _telling_group_words(first.name)
    if not (here and there):
        return False
    if {fold_text(word) for word in here} == {fold_text(word) for word in there}:
        return True
    return _is_acronym_of(here, there, first.name) or _is_acronym_of(there, here, cited)


def _is_acronym_of(short: list[str], words: list[str], name: str) -> bool:
    """Whether a group known by its acronym is that of a name with the telling *words*."""
    left, own = [word for word in short if word not in words], [word for word in words if word not in short]
    if not left:
        # ``CRASH`` is not ``CRASH-2``, nor ``HIP`` ``HIP ATTACK``, but ``UKPDS`` is ``UK Prospective Diabetes Study (UKPDS)``.
        return all(map(_is_label, short)) and not any(_is_label(word) and word not in short[0] for word in own)
    return len(left) == 1 < len(own) and all(map(_is_label, short)) and _stands_for_words(fold_text(left[0]), name, own)


def _is_label(word: str) -> bool:
    return word.isupper() or word.isdecimal()


def _telling_group_words(name: str) -> list[str]:
    words = dict.fromkeys(re.findall(r"[^\W_]+", name))
    return [word for word in words if fold_text(word) not in _GROUP_WORDS | NAME_PARTICLES | _NO_NAME_WORDS]


def _stands_for_words(acronym: str, name: str, telling: list[str]) -> bool:
    """Whether an acronym is made of the opening letters of a name's words, as SPRINT: Systolic blood PRessure INtervention Trial.

    A word up to the last *telling* one may lack its letter only when the acronym has many others: EAS does not stand for
    ``European Association for the Study of the Liver``. A label may not lack it, as ``II``. One behind *and* may (CDC).
    """
    words = re.findall(r"[^\W_]+", name)
    last = max(place for place, word in enumerate(words) if word in telling)
    # By the number of letters used: the fewest words that lack theirs, negative, and the most that have them but the small ones.
    best = {0: (0, 0)}
    for place, word in enumerate(words):
        folded = fold_text(word)
        is_small = folded in _SMALL_WORDS
        is_optional = is_small or place > last or words[place - 1] == "and"
        is_own_label = word in telling and _is_label(word) and not name.isupper()
        found = {} if is_own_label else {used: (lack - (not is_optional), met) for used, (lack, met) in best.items()}
        for used, (lack, met) in best.items():
            for end in range(used + 1, len(acronym) + 1):
                if is_short_for(acronym[used:end], folded):
                    found[end] = max((lack, met + (not is_small)), found.get(end, (lack, 0)))
        best = found
    lack, met = best.get(len(acronym), (0, 0))
    return met + 2 * lack > 1 and 2 * met > len(acronym) + 1


def is_short_for(short: str, word: str) -> bool:
    """``Natl`` for ``National``: the letters of a word in their order, the first one included."""
    letters = iter(word)
    return short[0] == word[0] and all(letter in letters for letter in short)


def _has_group_word(text: str) -> bool:
    return any(fold_text(word) in _GROUP_WORDS for word in NAME_WORD_RE.findall(text))


def names_group(text: str, *, alone: bool = False) -> bool:
    """Whether a text goes on a list of authors with a group: ``on behalf of the ABC Investigators``.

    Of words that are known to be no title the name *alone* is enough: ``ABC Investigators``.
    """
    return (_BEHALF_RE.match(text) is not None or (alone and reads_like_names(text))) and _has_group_word(text)


def trailing_group(title: str, article: dict[str, Any]) -> str:
    """The group that a title names behind its last period, as MEDLINE printed some: ``The ABC Study Group.``, or ``""``.

    Either the record has the group among its authors, or the words end like the name of one.
    """
    if (match := _TITLE_GROUP_RE.search(title)) is None:
        return ""
    words = fold_text(match["name"]).split()
    recorded = (fold_text(author.name).removeprefix("the ") for author in _recorded_names(article) if author.is_group)
    if " ".join(words) in recorded:
        return match["group"]
    is_name = len(words) > 1 and words[-1] in _GROUP_ENDINGS and _REPORT_WORDS.isdisjoint(words)
    return match["group"] if is_name and reads_like_names(_VERSUS_RE.sub("", match["name"])) else ""


def read_names(text: str, article: dict[str, Any], *, block: int = 0) -> tuple[tuple[str, ...], int]:
    """Read the authors of a record off the start of a text, whatever stands between the names.

    Returns the names as ``Surname AB``, and where the text goes on that is no name of the record. Each author
    counts once. Persons between two of them stay in the list as cited (``Afzali B Quuxberg Z Noris M``), as does
    whatever stands between them in the first *block* characters, which are known to hold authors.
    """
    words = list(_BLOCK_WORD_RE.finditer(text))
    people: dict[str, list[int]] = {}
    recorded = _recorded_names(article)
    for index, author in enumerate(recorded):
        people.setdefault(_word_keys(_BLOCK_WORD_RE.findall(author.name)), []).append(index)
    found: list[str] = []
    used: set[int] = set()

    def named_at(position: int) -> tuple[int, int, str] | None:
        """Where the longest name ends that opens at a word, whose it is, and its initials."""
        names = (name for name in _named_at(words, position, people, recorded) if name[1] not in used)
        name = max(names, key=lambda name: (name[0], -name[1]), default=None)
        if name and name[0] < len(words) and _INITIALS_WORD_RE.fullmatch(words[name[0]][0]):
            between = text[words[name[0] - 1].end() : words[name[0]].start()]
            if not between.strip(" " if name[2] else " ,"):
                # ``Brown AMC`` is not Brown AM.
                return None
        return name

    position = end = 0
    while position < len(words) and position - end <= _MAX_STRANGE_WORDS:
        if name := named_at(position):
            if end < position:
                strangers = _TRAILING_AND_RE.sub("", text[words[end].start() : words[position].start()])
                if found and all(_INITIALS_WORD_RE.fullmatch(word[0]) for word in words[end:position]):
                    # ``Lun, A. T. L.``: initials that the record does not have.
                    found[-1] += f" {strangers}"
                elif words[position].start() < block or are_persons(strangers):
                    found.append(strangers)
                else:
                    break
            position, index, letters = name
            used.add(index)
            found.append(f"{recorded[index].name} {letters}".strip())
            end = position
        else:
            position += 1
            if found and end == position - 1 and words[end][0] in _BETWEEN_NAMES:
                end = position
    if not found:
        return (), 0
    return tuple(found), words[end].start() if end < len(words) else len(text)


def are_persons(text: str) -> bool:
    """Whether a text is nothing but surnames with their initials."""
    names = cited_names(text) if reads_like_names(text) else []
    return bool(names) and all(
        name.form == "initials" and len(name.text.split()) <= _MAX_SURNAME_WORDS for name in names
    )


def _named_at(
    words: list[re.Match[str]],
    start: int,
    people: dict[str, list[int]],
    recorded: list[_RecordName],
) -> Iterator[tuple[int, int, str]]:
    """The authors whose name opens at a word, each with the end of the name and the initials it is cited with."""
    for first in range(start, min(start + _MAX_GIVEN_NAMES, len(words)) + 1):
        for end in range(first + 1, min(first + _MAX_SURNAME_WORDS, len(words)) + 1):
            for index in people.get(_word_keys(word[0] for word in words[first:end]), ()):
                initials, given = recorded[index].initials, recorded[index].fore_names
                in_front, reached = _given_names(words, start, first, initials, given)
                if reached != first or (
                    # ``Okonkwo, M. & Kovács, M.``
                    in_front and re.search("[,;&]", words[first].string[words[first - 1].end() : words[first].start()])
                ):
                    continue
                letters, after = _given_names(words, end, len(words), initials, given) if first == start else ("", end)
                while after < len(words) and words[after][0].strip(".") in _GENERATIONS:
                    after += 1
                yield after, index, in_front or letters


def _word_keys(words: Iterable[str]) -> str:
    """The key of each word, so that ``C Cassader`` is not Cassader for its doubled letter."""
    return "".join(map(_key, words))


def _given_names(
    words: list[re.Match[str]], start: int, stop: int, initials: str, given: frozenset[str]
) -> tuple[str, int]:
    """The initials that the words from *start* on give an author, and where they end to fit."""
    letters = joined = ""
    for position in range(start, min(start + _MAX_GIVEN_NAMES, stop)):
        joined += words[position][0]
        if joined == initials.replace(" ", ""):
            # ``Moura Sde P`` and ``Gushchina I.uI.u``
            return "".join(filter(str.isupper, joined)), position + 1
    position = start
    while position < stop:
        if stop == len(words) and letters and len(_letters(letters)) == len(_letters(initials)):
            # ``Deng, L., Lin, J.``: Lin is an author, although Deng's given name is Lin.
            break
        word = words[position][0]
        named = len(word) > 1 and _key(word) in given
        if not named and not (len(word) == 1 or _INITIALS_WORD_RE.fullmatch(word)):
            break
        cited = letters + (word[0] if named else word)
        if _fits(_letters(cited), _letters(initials)):
            letters = cited
        elif not named:
            break
        position += 1
    return letters.upper(), position


def _fits(cited: str, initials: str) -> bool:
    """Whether initials are those of an author, or some of them from the first one on."""
    rest = iter(initials)
    return cited[:1] == initials[:1] and all(letter in rest for letter in cited)


def is_author(name: str, article: dict[str, Any]) -> bool:
    """Whether the first name in a text is an author of a record."""
    names = cited_names(name)[:1]
    return bool(names and _places(names[0], _recorded_names(article)))


def _recorded_names(article: dict[str, Any]) -> list[_RecordName]:
    details = article.get("authors_full")
    people = [author for author in details if isinstance(author, dict)] if isinstance(details, list) else []
    if not people:
        people = [{"last_name": name} for name in article_surnames(article)]
    names = []
    for author in people:
        group = str(author.get("collective_name") or "")
        name = str(author.get("last_name") or "") or group
        if name:
            # ``Jae-Seong`` is one name; its half is another person's.
            fore_name = str(author.get("fore_name") or "")
            given = frozenset(_key(word) for word in (fore_name, *fore_name.split()) if len(word) >= _MIN_NAME_PART)
            # ``Reis Só`` is also cited as ``Só``.
            keys = frozenset((_key(name), _key(name.split()[-1])))
            whole = frozenset(map(_key, (f"{name} {fore_name}", f"{fore_name} {name}")) if fore_name else ())
            words = re.findall(r"[^\W\d_]+", fore_name)
            initials, firsts = str(author.get("initials") or ""), "".join(word[0] for word in words)
            # PubMed leaves some out: ``Alvin P L`` is ``AP`` there.
            initials = firsts if _fits(initials, firsts) else initials
            letters = frozenset(_letters(initials + firsts))
            parts = _parts(name) | _parts(re.sub("['’]", " ", name))
            names.append(
                _RecordName(
                    name, keys, parts, given, whole, letters, initials, frozenset(map(_key, words)), name == group
                )
            )
    return names


def _places(name: CitedName, recorded: list[_RecordName], *, written_out: bool = False) -> list[int]:
    """Where the record has a cited name: the same surname, one part of a double name, or a swapped given name.

    ``written_out`` says that the names of the block open with a given name, which is no evidence.
    """
    words = name.text.split()
    keys = {_key(name.surname), _key(name.text), _key(f"{name.text} {name.initials[:1]}")}
    surnames = keys.union(_key(" ".join(words[start:])) for start in range(1, len(words)))
    parts = _parts(words[-1] if written_out and name.form == "given" else name.text)
    letter = _letters(name.initials[:1])
    whole_keys = {_key(name.surname), _key(name.text)}
    found = []
    for index, author in enumerate(recorded):
        # ``Yang M`` may be Meng Yang the wrong way round, ``Yang K`` may not.
        swapped = not letter or any(_letters(word[0]) == letter for word in author.name.split())
        given = author.given if swapped else frozenset()
        # ``Garcia`` may be Garcia Horton, but Garcia Lopez is not.
        in_part = bool(parts) and (parts <= author.parts | given or (author.parts and author.parts <= parts))
        if author.is_group:
            continue
        same = whole_keys & author.keys or keys & (given | author.whole)
        # ``Garcia Lopez ZQ`` is not Lopez AD, nor Perez Lopez AD: a further word needs the initials to agree.
        further = letter and author.letters and letter not in author.letters and parts - author.parts - given
        if same or ((surnames & author.keys or in_part) and not further):
            found.append(index)
    return found


@lru_cache(maxsize=8192)
def _key(name: str) -> str:
    """A name without its spaces, marks and transliteration."""
    letters = re.sub(r"[^\w]", "", fold_name(fold_text(name)))
    if len(letters) <= _MIN_NAME_PART:
        # Le is not Lee, and Ho is not Hoo.
        letters = _DOUBLED_LETTER_RE.sub(r"\1_", letters)
    for pattern, plain in _TRANSLITERATIONS:
        letters = pattern.sub(plain, letters)
    return letters


@lru_cache(maxsize=8192)
def _parts(name: str) -> frozenset[str]:
    """The words of a name that identify it: ``Garcia`` and ``Lopez``, but no ``de``, ``van`` or initial."""
    words = [word for word in re.split(r"[^\w'’]+|[\d_]", name) if len(word) >= _MIN_NAME_PART]
    return frozenset(_key(word) for word in words if word.lower() not in NAME_PARTICLES)


def _in_a_group(name: CitedName, groups: list[frozenset[str]]) -> bool:
    """Whether a cited name is, or is a part of, the study group a record lists.

    ``Centers for Disease Control and Prevention`` is divided at its ``and`` like two authors.
    """
    parts = _parts(name.text)
    telling = parts - {_key(word) for word in _GROUP_WORDS}
    return bool(parts) and any(parts <= group or telling & group for group in groups)


def _is_person(name: CitedName, recorded: list[_RecordName], forms: set[NameForm]) -> bool:
    """Whether a cited name is certainly a person's.

    A group, a title word or half a name that was divided at its comma does not have the form the other names have.
    """
    words = NAME_WORD_RE.findall(name.text)
    if not reads_like_names(name.text) or _has_group_word(name.text):
        return False
    if words[-1].islower() and words[-1] in NAME_PARTICLES:
        return False
    if all(word.lower() in NAME_PARTICLES for word in words) and (
        name.form != "initials"
        or (
            name.surname.isupper()
            and any(fold_text(name.surname) in fold_text(author.name).split() for author in recorded)
        )
    ):
        # Half a name: ``DE`` of ``DE SOET``. But ``Du KQ`` and ``Le T`` are persons.
        return False
    if name.form == "initials":
        # One letter is what is left of ``J LI``.
        return len(name.surname) > 1
    return name.form == "given" or "initials" not in forms


def _out_of_order(places: list[list[int]]) -> bool:
    """Whether no choice among the places of each name goes through the record from top to bottom."""
    chosen: list[int] = []
    for found in places:
        if not found:
            continue
        later = [index for index in found if not chosen or index > chosen[-1]]
        chosen.append(min(later) if later else max(found))
    return any(second < first for first, second in pairwise(chosen))
