"""PubMed's own report on how it interpreted a query.

ESearch returns, alongside the count, the translation PubMed actually ran and
two diagnostic lists. ``WarningList`` names quoted phrases absent from the
phrase/MeSH index (``QuotedPhraseNotFound``), stopwords it dropped
(``PhraseIgnored``) and free-text output messages such as "No items found.".
``ErrorList`` names unquoted terms it could not find (``PhraseNotFound``) and
unknown field tags (``FieldNotFound``). A clause named in either list matched
nothing, so a single misspelled MeSH heading can silently zero an AND query.

This value object keeps those signals in a provider-neutral, JSON-safe shape
so search results, query correction and agents can see them instead of a log
line. Parsing of the Biopython payload lives in the NCBI infrastructure layer.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from itertools import groupby
from typing import TYPE_CHECKING, Any

from pubmed_search.domain.services.mesh_correction import subheading_problems
from pubmed_search.domain.services.pubmed_boolean import boolean_operator

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence


#: A term of a translation in a field that PubMed itself chooses for words without a field tag.
_MAPPED_TERM = re.compile(
    r'("[^"]*"|[^"()\[\]]*)\[(?:All Fields|MeSH|Supplementary Concept|Author|Investigator|Journal)[^\]]*\]',
    re.IGNORECASE,
)
#: Tags that PubMed runs as an author's or investigator's name, one line for each of its fields. EInfo lists only
#: the names FULL, FAUT, LAUT and FINV with their titles; the others were read from translations (2026-12-26).
#: PubMed takes more aliases (``Author - Full``): the field in its translation tells those, see _NAME_FIELDS.
_AUTHOR_FIELDS = frozenset(
    [
        *("au", "auth", "author", "author name", "fau", "full", "full author name"),
        *("1au", "faut", "author - first", "first author", "first author name"),
        *("lastau", "laut", "author - last", "last author", "last author name"),
        *("ir", "invr", "finv", "fir", "investigator", "full investigator name"),
    ]
)
#: The fields of a translation that hold a person's name, without the signs between their words.
_NAME_FIELDS = frozenset(["author", "author first", "author last", "investigator"])
_NAME_PARTICLES = frozenset(
    ["van", "von", "der", "den", "de", "del", "della", "di", "da", "dos", "du", "la", "le", "ter"]
)
#: Words PubMed skips; in a translation they belong to the name of something else, or join its clauses.
_SKIPPED_WORDS = frozenset(
    ["a", "an", "and", "as", "at", "by", "for", "from", "in", "is", "not", "of", "on", "or", "the", "to", "with"]
)
#: A term without quotes and the field tag behind it; words before an operator belong to another term.
_TAGGED_WORDS = re.compile(r"([^()\[\]\"]+)\[([^\]]+)\]")
#: What PubMed searched in all fields. A word it does not find is left out, or stays as typed: ``"zzqtrex"[all]``.
_IN_ALL_FIELDS = re.compile(r'"([^"]*)"\[All Fields\]', re.IGNORECASE)
_NAMED_TERM = re.compile(r'(?:"([^"]+)"|([^"()\[\]]+))\[')
#: Fields PubMed can search for words near each other, which needs no phrase of its index.
NEAR_FIELDS = frozenset(["ti", "title", "tiab", "title/abstract", "ad", "affiliation"])
_TEXT_FIELDS = NEAR_FIELDS | {"", "all", "all fields", "ot", "tw", "text word", "text words"}
_TERM_AND_TAG = re.compile(r'("[^"]*"|[^\s()"\[\]]+)(?:\s*\[([^\]]*)\])?')
_DECIMAL = re.compile(r"(?<![\w./])\d+[.\u00b7]\d+(?![./\u00b7]?\w)")
#: What is searched near each other: ``"barking cough"[tiab:~3]``.
_DISTANCE = re.compile(r'"([^"]+)"\s*\[([^\]:]+):\s*~\s*\d+\s*\]')
_QUOTED_AND_TAG = re.compile(r'"([^"]*)"\[([^\]]*)\]')
#: Signs that are wildcards elsewhere, between letters ("wom?n", "p#ediatric") or, for ``$``, at the end of a word.
_FOREIGN_WILDCARD = re.compile(r"[^\W\d_]([?#$]+)(?=[^\W\d_])|[^\W\d_]{3}(\$)$")
#: Characters PubMed wants before the first * of a term, spaces included; with fewer it drops every * of the term.
_STEM_LENGTH = 4
_SUBHEADING_CLAUSE = re.compile(
    r"""("[^"]*"|[^()"\[\]]+?)\s*\[\s*(?:sh|subheading|mesh\s+subheading)\s*\]""", re.IGNORECASE
)
_VOCABULARY_TARGET = re.compile(r'"([^"]+)"\[(?:MeSH Terms|Supplementary Concept)(?::noexp)?\]', re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class TranslationEntry:
    """One automatic-term-mapping step: the text PubMed saw and what it ran."""

    source: str
    target: str

    @property
    def cut(self) -> bool:
        """Whether PubMed names the text only up to the bracket of a name: ``Lancet (London, England``."""
        return self.source.count("(") > self.source.count(")")

    def tagged(self, query: str) -> bool:
        """Whether the text has a field tag in *query*; PubMed names it with the tag unless it is cut."""
        if not self.cut:
            return self.source.rstrip().endswith("]")
        words = r"\s+".join(map(re.escape, self.source.split()))
        return re.search(rf"{words}\s*\)(?!\s*\[)", query, re.IGNORECASE) is None


def _plain(text: str) -> str:
    """Words as they compare between a query and its translation, which drops hyphens and capitals."""
    return " ".join(re.findall(r"[\w*]+", text.casefold()))


def _written_as(text: str) -> str:
    """A pattern for *text* as PubMed writes it back, where one letter can become several: "\u0142\u00f8\u00e6" is "loae"."""
    return re.sub(r"[^\x00-\x7f]", r"\\w+", re.escape(_plain(unicodedata.normalize("NFC", text))))


def _without_star(text: str) -> str | None:
    """*text* as PubMed runs it when too few characters stand before its first *; None when there are enough or no *."""
    stem, star, _rest = _plain(text).partition("*")
    return text.replace("*", " ") if star and len(stem) < _STEM_LENGTH else None


def _name_key(text: str) -> tuple[str, ...]:
    """A name without its order, plural and capitals: "Failure, Renal" is "renal failures"."""
    words = re.findall(r"\w+", re.sub(r"['\u2019]s\b", "", text.casefold()))
    return tuple(sorted(word.removesuffix("s") for word in words if word not in _SKIPPED_WORDS))


def _ends_in_initials(words: Sequence[str]) -> bool:
    """Whether *words* are written as a surname and initials; the end of "SOUZA DA" can be a part of the surname."""
    last = re.sub(r"\W", "", words[-1])
    longest = 1 if words[0].isupper() else 2
    return bool(words[1:]) and last.isupper() and len(last) <= longest


def _placed_tags(query: str) -> Iterator[tuple[str, str]]:
    """What stands in square brackets, each with what is before it: ``)``, ``]``, ``"term"`` or nothing to tag."""
    text = query if query.count('"') % 2 else re.sub(r'"[^"]*"', '""', query)
    for match in re.finditer(r"\[([^\[\]]*)\]", text):
        before = text[: match.start()].split()
        last = before[-1] if before else "("
        place = last[-1] if last[-1] in ")]" else "" if last[-1] in "([" or boolean_operator(last) else "term"
        if tag := match[1].strip():
            yield tag, place


def _unreadable(query: str) -> tuple[dict[str, str], str]:
    """The clauses PubMed cannot read, each with what to write instead, and *query* without them."""
    problems = subheading_problems(query)
    for clause in problems:
        query = query.replace(clause, " ")
    return problems, query


def _decimals(query: str) -> list[tuple[str, str, str]]:
    """The decimal numbers among the text terms of a query, each with its two parts."""
    found = {
        match[0]: (match[0], *re.split(r"[.\u00b7]", match[0]))
        for term, tag in _TERM_AND_TAG.findall(query)
        if tag.strip().casefold() in _TEXT_FIELDS
        for match in _DECIMAL.finditer(term)
    }
    return [(number, left, right) for number, left, right in found.values()]


@dataclass(frozen=True, slots=True)
class ShortTag:
    """A field tag that PubMed applied only to the last of the words before it."""

    field: str
    tagged: str
    untagged: str
    name: str = ""
    """The words as one author's name, when they can be one: PubMed does not know the word before the tagged ones."""
    unfound: tuple[str, ...] = ()
    """Those of the untagged words that PubMed did not find, and so did not search either."""

    @property
    def advice(self) -> str:
        """What to write for the reading that was meant."""
        if self.name:
            return f'If "{self.name}" is one name, write "{self.name}"[{self.field}]'
        if self.field.casefold() in NEAR_FIELDS:
            return f'Tag every term, or write a whole title or phrase as "WORDS"[{self.field}:~0]'
        return "Tag every term, or quote a phrase"

    def __str__(self) -> str:
        said = []
        runs = [(left, " ".join(run)) for left, run in groupby(self.untagged.split(), self.unfound.__contains__)]
        if searched := ", ".join(f'"{run}"' for left, run in runs if not left):
            said.append(f"searched {searched} without a field")
        if left_out := ", ".join(f'"{run}"' for left, run in runs if left):
            said.append(f"did not find {left_out} and left it out")
        any_author = f', so every "{self.tagged}" counts' if self.name else ""
        return f'[{self.field}] applies only to "{self.tagged}"; PubMed {" and ".join(said)}{any_author}. {self.advice}'


@dataclass(frozen=True, slots=True)
class QueryIssue:
    """One thing PubMed did not search as written.

    Attributes:
        text: What it is, with every term concerned.
        together: The same for several queries at once, whose numbers follow; empty when the terms have to be named.
    """

    text: str
    together: str = ""


def issues_of_many(issues: Mapping[str, Sequence[QueryIssue]]) -> list[str]:
    """The issues of the queries named by the keys; one that several of them have is said once, with their names."""
    names: dict[str, list[str]] = {}
    for name, found in issues.items():
        for together in dict.fromkeys(issue.together for issue in found if issue.together):
            names.setdefault(together, []).append(name)
    shared = {together: which for together, which in names.items() if len(which) > 1}
    notes = [
        f"line {name}: {issue.text}"
        for name, found in issues.items()
        for issue in found
        if issue.together not in shared
    ]
    return notes + [f"{together}: line {', '.join(which)}" for together, which in shared.items()]


@dataclass(frozen=True, slots=True)
class PubMedQueryDiagnostics:
    """Structured ESearch diagnostics for one executed PubMed query."""

    query_translation: str | None = None
    translation_set: tuple[TranslationEntry, ...] = ()
    quoted_phrases_not_found: tuple[str, ...] = ()
    phrases_ignored: tuple[str, ...] = ()
    output_messages: tuple[str, ...] = ()
    phrases_not_found: tuple[str, ...] = ()
    fields_not_found: tuple[str, ...] = ()
    provider_error: str | None = None

    def vocabulary_mappings(self) -> tuple[tuple[str, tuple[str, ...]], ...]:
        """``(phrase, vocabulary names)`` for each ATM step that reached MeSH.

        Only ``"Name"[MeSH Terms]`` and ``"Name"[Supplementary Concept]``
        targets count; text-word expansions do not.
        """
        mappings: list[tuple[str, tuple[str, ...]]] = []
        for entry in self.translation_set:
            names = tuple(dict.fromkeys(_VOCABULARY_TARGET.findall(entry.target)))
            if entry.source.strip() and names:
                mappings.append((entry.source.strip(), names))
        return tuple(mappings)

    def untagged_expansions(self, query: str) -> list[str]:
        """The words of *query* without a field tag that PubMed expanded with its automatic term mapping."""
        # PubMed takes a clause it cannot read apart, and tag_notes says so.
        problems, rest = _unreadable(query)
        unread = " ".join(problems).casefold()
        return [
            f"{entry.source})" if entry.cut else entry.source
            for entry in self.translation_set
            if not entry.tagged(query) and (entry.source.casefold() not in unread or entry.source in rest)
        ]

    @property
    def renamed_terms(self) -> list[tuple[str, str]]:
        """Tagged terms PubMed searched under another name: ``("metamizole[nm]", "dipyrone")``.

        PubMed lists every tagged heading, substance, author and journal among its mappings; most keep their name.
        """
        renamed = []
        for entry in self.translation_set:
            words, bracket, _field = entry.source.rpartition("[")
            if not bracket or not entry.source.rstrip().endswith("]"):
                continue
            names = [
                quoted or re.sub(r"^\s*(?:OR|AND)\s+", "", bare) for quoted, bare in _NAMED_TERM.findall(entry.target)
            ]
            if any(_name_key(name) != _name_key(words) for name in names):
                renamed.append((entry.source, " or ".join(dict.fromkeys(name.strip() for name in names))))
        return renamed

    def short_tags(self, query: str) -> list[ShortTag]:
        """Tags in *query* that a reader takes for the whole phrase and PubMed gave to its last words only.

        ``kangaroo mother care stress[ti]`` runs as kangaroo, mother and "care stress"[Title]: a phrase without
        quotes has its tag only as far back as PubMed knows the words as one phrase.
        """
        # Punctuation and the spaces around it, as in "failure, chronic/therapy", are one space, as in _plain.
        # An operator ends a term as a bracket does; an author's name has no quotes that would show it.
        terms = re.sub(r"\b(?:AND|OR|NOT)\b", "(", self.query_translation or "")
        translation = re.sub(r"[^\w*\"\[\]()]+", " ", terms.casefold())
        ignored = {word.casefold() for word in self.phrases_ignored}
        mapped = {_plain(entry.source.rpartition("[")[0]) for entry in self.translation_set if "[" in entry.source}

        def fields(text: str) -> set[str]:
            found = re.findall(rf'(?:" ?|(?<![\w*"] )(?<![\w*])){text} ?"?\[([^\]]*)', translation)
            return {" ".join(name.split()) for name in found}

        def written(words: Sequence[str]) -> str:
            text = " ".join(words)
            return "|".join(f"(?:{_written_as(form)})" for form in (text, _without_star(text)) if form is not None)

        def ran(words: Sequence[str]) -> bool:
            text = f"(?:{written(words)})"
            return any(re.fullmatch(text, name) for name in mapped) or not fields(text) <= {"all fields"}

        found = []
        for text, tag in _TAGGED_WORDS.findall(query):
            words = text.split()
            operators = [index for index, word in enumerate(words) if boolean_operator(word)]
            words = words[operators[-1] + 1 :] if operators else words
            if not words[1:] or ran(words):
                continue
            start = next((index for index in range(1, len(words)) if ran(words[index:])), None)
            if start is not None and not ignored.issuperset(map(str.casefold, words[:start])):
                tagged, untagged = (" ".join(part).strip("& ") for part in (words[start:], words[:start]))
                unfound = tuple(filter(self._not_found, untagged.split()))
                # The words can stand in several clauses; where all are names, so is this one, whatever its tag.
                ran_in = fields(f"(?:{written(tagged.split())})")
                is_name = " ".join(tag.casefold().split()) in _AUTHOR_FIELDS or (ran_in and ran_in <= _NAME_FIELDS)
                name = self._name_of(tagged, untagged.split()) if is_name else ""
                found.append(ShortTag(tag, tagged, untagged, name, unfound))
        return found

    def _not_found(self, word: str) -> bool:
        """Whether PubMed left out *word*, which has no field tag.

        PubMed names a missing term without its tag: beside ``sarcopenic[mh]`` it can have searched the word itself.
        """
        text = re.compile(_written_as(word))
        searched = map(_plain, _IN_ALL_FIELDS.findall(self.query_translation or ""))
        return any(text.fullmatch(_plain(phrase)) for phrase in self.phrases_not_found) and not any(
            map(text.fullmatch, searched)
        )

    def _name_of(self, tagged: str, before: Sequence[str]) -> str:
        """The author's name that ends in the *tagged* words; empty when PubMed knows the word before them."""
        if not before or not self._not_found(before[-1]):
            return ""
        # What stands before the name is a term of its own, and so is a word PubMed took for a heading:
        # "sepsis van der Berg J[au]", "COVID Berg J[au]".
        headings = {
            word
            for source, _names in self.vocabulary_mappings()
            if not source.endswith("]")
            for word in _plain(source).split()
        }
        authors = {
            _plain(entry.source)
            for entry in self.translation_set
            if not entry.source.rstrip().endswith("]")
            and re.search(r"\[(?:Full )?(?:Author|Investigator)", entry.target)
        }

        def ends_a_term(words: Sequence[str]) -> bool:
            """A comma does, and so do the initials of another author; two surnames can belong to this one."""
            return words[-1].endswith((",", ";")) or any(
                _ends_in_initials(words[index:])
                and any(re.fullmatch(_written_as(" ".join(words[index:])), author) for author in authors)
                for index in range(len(words))
            )

        start = len(before) - 1
        while (
            start
            and not ends_a_term(before[:start])
            and (
                before[start - 1] in _NAME_PARTICLES
                or (before[start - 1][0].isupper() and headings.isdisjoint(_plain(before[start - 1]).split()))
            )
        ):
            start -= 1
        return " ".join([*before[start:], tagged])

    def _tags_not_applied(self, query: str) -> list[QueryIssue]:
        """The tags PubMed names as not found, and those behind a parenthesis or another tag that it read as words.

        Behind a term it names a tag that it does not have. Behind a parenthesis or another tag it skips and names one
        that it has; the letters of any other it searches, which it says only with "[" among its messages.
        """
        places: dict[str, set[str]] = {}
        tags: dict[str, str] = {}
        for tag, place in _placed_tags(query):
            tags.setdefault(tag.casefold(), tag)
            places.setdefault(tag.casefold(), set()).add(place)
        named = {field.strip().casefold(): field.strip() for field in self.fields_not_found}
        behind = {
            key: "a parenthesis" if ")" in found else "another tag"
            for key, found in places.items()
            if not found.isdisjoint(")]")
        }
        as_words: set[str] = set()
        unclear: set[str] = set()
        if "[" in self.output_messages:
            as_words = behind.keys() - named.keys()
            # What it names can be the same tag behind a term.
            unclear = {key for key in behind.keys() & named.keys() if "term" in places[key]}
            if len(unclear) == 1 and not as_words and not any("" in found for found in places.values()):
                as_words, unclear = unclear, set()
        found = []
        for key in [*named, *(key for key in tags if key in as_words and key not in named)]:
            field = named.get(key) or tags[key]
            if key in as_words:
                text = (
                    f"[{field}] is not a PubMed field tag; behind {behind[key]} PubMed searched it as "
                    f"{'words' if ' ' in field else 'a word'}, joined with AND, which can remove hits"
                )
            elif key in unclear:
                text = f"PubMed did not apply [{field}] behind {behind[key]}; tag every term"
            elif behind.get(key) == "a parenthesis":
                text = (
                    f"PubMed ignored [{field}] behind a parenthesis: terms inside it without a tag of their own were "
                    "searched without a field. Tag every term"
                )
            elif key in behind:
                text = f"PubMed ignored [{field}] behind another tag; a term takes one"
            else:
                text = f"[{field}] is not a PubMed field tag, so PubMed ignored it"
            found.append(QueryIssue(text, text))
        return found

    def _signs_not_applied(self, query: str) -> list[QueryIssue]:
        """Distances and wildcards of *query* that PubMed did not search with."""
        if not self.query_translation:
            return []
        found = []
        ran: dict[str, set[str]] = {}
        for words, field in _QUOTED_AND_TAG.findall(self.query_translation):
            ran.setdefault(_plain(words), set()).add(field)
        for match in _DISTANCE.finditer(query):
            words, field = match[1], match[2].strip()
            fields = ran.get(_plain(words))
            unknown = match[0].rpartition("[")[2].rstrip("] ") in self.fields_not_found
            if unknown or not fields or any(":~" in name for name in fields):
                continue
            # One word and a person's name lose nothing without it.
            is_name = field.casefold() in _AUTHOR_FIELDS or {_plain(name) for name in fields} <= _NAME_FIELDS
            if is_name or " " not in _plain(words):
                continue
            why = ""
            if "*" in words:
                why = ", as it does for words with *,"
            elif field.casefold() not in NEAR_FIELDS:
                why = ", which only [ti], [tiab] and [ad] take,"
            found.append(
                QueryIssue(
                    f"PubMed ignored the distance in {match[0]}{why} and searched the words as a phrase",
                    "PubMed ignored the distance of a phrase and searched the words side by side",
                )
            )
        if stems := self._stars_not_applied(query):
            why = "a term needs 4 characters before its first *"
            found.append(
                QueryIssue(
                    f"PubMed ignored the * in {', '.join(stems)} ({why}) and searched {', '.join(stems.values())}. "
                    "Write the word forms with OR",
                    f"PubMed ignored a * ({why}) and searched the letters as a word. Write the word forms with OR",
                )
            )
        signs: dict[str, None] = {}
        words_with: dict[str, None] = {}
        for word in re.sub(r'"[^"]*"|\[[^\]]*\]|[(),;]', " ", query).split():
            if (marks := _FOREIGN_WILDCARD.findall(word)) and word.casefold() not in self.query_translation.casefold():
                signs.update(dict.fromkeys(sign for pair in marks for sign in "".join(pair)))
                words_with[word] = None
        if signs:
            text = f"PubMed has no wildcard {' or '.join(signs)} and read a space instead"
            advice = "Write each spelling with OR, or end a word with *"
            found.append(QueryIssue(f"{text}: {', '.join(words_with)}. {advice}", f"{text}. {advice}"))
        return found

    def _stars_not_applied(self, query: str) -> dict[str, str]:
        """The terms of *query* whose * PubMed dropped, each with what it searched instead.

        Live ESearch (2026-12-26): ``fat*``, ``"a b*"``, ``"fat* mass"``, ``il6*`` and ``*itis`` run without it in the
        usual fields, and ``fatt*``, ``"in ra*"``, ``il-6*`` and ``\u03b22*`` ("beta2*") with it. ``m*n`` and ``nih*[gr]`` keep it
        also behind fewer than four characters, so the translation decides.
        """
        if "*" not in query:
            return {}
        terms = re.sub(r"\b(?:AND|OR|NOT)\b", "(", self.query_translation or "")
        ran = {_plain(quoted or bare) for quoted, bare in _NAMED_TERM.findall(terms)}
        # No run of more words can be one of them.
        longest = max((len(term.split()) for term in ran), default=0)

        def searched(text: str) -> str | None:
            return next((term for term in ran if re.fullmatch(_written_as(text), term)), None)

        dropped = {}
        written = re.sub(r"\[[^\]]*\]|\b(?:AND|OR|NOT)\b", "(", query)
        for quoted, words in re.findall(r'"([^"]*)"|([^()"]+)', written):
            # PubMed can split words without quotes. "fat*" alone loses its *, and in "body fat*" it runs with it.
            parts = [quoted] if quoted else [word for word in words.split() if _plain(word)]
            size = len(parts)
            named: list[tuple[int, int]] = []
            lengths = range(min(size, longest), 0, -1)
            for start, end in ((a, a + length) for length in lengths for a in range(size - length + 1)):
                term = " ".join(parts[start:end])
                form = _without_star(term) if "*" in term else None
                if form is None or any(a <= start and end <= b for a, b in named) or not (without := searched(form)):
                    continue
                around = (
                    (a, b)
                    for a in range(max(0, end - longest), start + 1)
                    for b in range(end, min(size, a + longest) + 1)
                )
                if not any(searched(" ".join(parts[a:b])) for a, b in around):
                    dropped[f'"{term}"' if quoted else term] = without
                    named.append((start, end))
        return dropped

    def _not_subheadings(self, query: str) -> list[QueryIssue]:
        """The terms of *query* that PubMed did not find among the subheadings: ``"Rib Fractures"[sh]`` is a heading."""
        missing = {
            _plain(phrase.rpartition("[")[0] or phrase)
            for phrase in (*self.quoted_phrases_not_found, *self.phrases_not_found)
        }
        terms = [re.split(r"\b(?:AND|OR|NOT)\b", text)[-1].strip() for text in _SUBHEADING_CLAUSE.findall(query)]
        # Of words without quotes PubMed names only the last one.
        wrong = [term for term in terms if term and not missing.isdisjoint({_plain(term), _plain(term.split()[-1])})]
        text = "[sh] takes only a subheading such as therapy; a heading takes [mh]"
        return [QueryIssue(f"{text}: {', '.join(dict.fromkeys(wrong))}", text)] if wrong else []

    def tag_issues(self, query: str) -> list[QueryIssue]:
        """Where PubMed did not read a tag, a distance or a wildcard of *query* as it is written."""
        problems, rest = _unreadable(query)
        notes = list(problems.values())
        if not notes and "()" in (self.query_translation or ""):
            notes = ["PubMed dropped part of the query and searched an empty () for it, which finds nothing"]
        return [
            *self._tags_not_applied(query),
            *map(QueryIssue, notes),
            *(
                QueryIssue(
                    str(short),
                    ""
                    if short.name or short.unfound
                    else f"[{short.field}] applies only to the last words before it, and PubMed searched the others "
                    f"without a field. {short.advice}",
                )
                for short in self.short_tags(rest)
            ),
            *self._signs_not_applied(rest),
            *self._not_subheadings(rest),
        ]

    def tag_notes(self, query: str) -> list[str]:
        """The same as text."""
        return [issue.text for issue in self.tag_issues(query)]

    def names_cut(self, query: str) -> list[tuple[str, str]]:
        """Author names of which PubMed searched only the initials, each as ``(clause, clause with the whole name)``.

        ``Katzenbacher U[au]`` runs as every author with the initial U when PubMed knows no Katzenbacher, which it
        then says. A word it does know stays a term of its own: ``acupuncture LI[au]``. Before a name with initials
        (``Zzqtrex Smith J[au]``) the unknown word can be either, so :attr:`ShortTag.advice` says what to write.
        """
        cut = []
        for short in self.short_tags(query):
            initials = all(len(part) == 1 for part in _plain(short.tagged).split())
            if not short.name or (" " in short.tagged and not initials):
                continue
            words = r"\s+".join(map(re.escape, short.name.split()))
            if match := re.search(rf"(?<![\w-]){words}\s*\[{re.escape(short.field)}\]", query):
                cut.append((match[0], f'"{short.name}"[{short.field}]'))
        return cut

    def with_unfound(self, earlier: PubMedQueryDiagnostics) -> PubMedQueryDiagnostics:
        """These diagnostics with the terms PubMed did not find in the *earlier* wording of the query."""
        return replace(
            self, phrases_not_found=tuple(dict.fromkeys((*earlier.phrases_not_found, *self.phrases_not_found)))
        )

    @property
    def has_issues(self) -> bool:
        """Whether PubMed dropped or failed to resolve part of the query.

        Output messages are informational ("No items found.") and do not count.
        """
        return bool(
            self.quoted_phrases_not_found
            or self.phrases_ignored
            or self.phrases_not_found
            or self.fields_not_found
            or self.provider_error
        )

    def _searched_as_words(self, phrase: str) -> bool:
        """Whether PubMed ran the words of an unindexed *phrase* instead of it.

        It does so for a phrase without a field tag when it knows some of the words. A single word, or a
        phrase of unknown words, stays in quotes in the translation or is dropped from it: it found nothing.
        """
        words = re.findall(r"\w+", phrase.casefold())
        if phrase.rstrip().endswith("]") or not words[1:]:
            return False
        if self.query_translation is None:
            return True
        if phrase.casefold() in self.query_translation.casefold():
            return False
        ran = {
            word
            for term in _MAPPED_TERM.findall(self.query_translation)
            for word in re.findall(r"\w+", term.casefold())
        }
        return not ran.isdisjoint(set(words) - _SKIPPED_WORDS)

    def issue_messages(self, query: str = "") -> list[str]:
        """Short human-readable warnings, one per kind of issue."""
        return [issue.text for issue in self.issues(query)]

    def issues(self, query: str = "", *, stopwords: bool = True) -> list[QueryIssue]:
        """What PubMed did not search as written, one per kind, with every term concerned.

        A missing heading that ``query`` also searches in All Fields is not
        reported: its concept was searched, and PubMed lists the All Fields
        phrase separately when that is missing too. Without ``stopwords`` the
        plain words PubMed skipped are left to the caller; a skipped clause
        with a field tag is still named.
        """
        phrases = [
            phrase
            for phrase in self.quoted_phrases_not_found
            if f"({phrase} OR {phrase.rpartition('[')[0]}[All Fields])" not in query
        ]

        def missing(kind: str, named: Sequence[str]) -> str:
            if len(named) == 1:
                return f"PubMed did not find {kind} {named[0]}; that clause matched nothing."
            return f"PubMed did not find {len(named)} {kind}s, whose clauses matched nothing: {', '.join(named)}"

        split = [phrase for phrase in phrases if self._searched_as_words(phrase)]
        # PubMed also lists an unknown code or name here, whether or not the query quoted it.
        single = [phrase for phrase in phrases if re.fullmatch(r'"?\w+"?', phrase.strip())]
        phrases = [phrase for phrase in phrases if phrase not in split and phrase not in single]
        fields = dict.fromkeys(phrase.rpartition("[")[2].rstrip("] ") for phrase in phrases if phrase.endswith("]"))
        near = next((name for name in fields if name.casefold() in NEAR_FIELDS), "" if fields else "tiab")
        hint = f'. Its index lacks many phrases; "WORDS"[{near}:~0] finds them without it' if near else ""
        found = []
        if phrases:
            text = missing("quoted phrase", phrases).removesuffix(".")
            together = f"PubMed did not find a quoted phrase, whose clause matched nothing{hint}"
            found.append(QueryIssue(f"{text}{hint}.", together))
        if single:
            found.append(QueryIssue(missing("term", single)))
        if split:
            this, it = ("this phrase", "it") if len(split) == 1 else ("these phrases", "them")
            hits = "" if "No items found." in self.output_messages else f", so a hit need not contain {it}"
            found.append(
                QueryIssue(
                    f"PubMed does not index {this} and searched the words separately{hits}: {', '.join(split)}",
                    "PubMed does not index a quoted phrase and searched the words separately, so a hit need not "
                    'contain it; "WORDS"[tiab:~0] finds them side by side',
                )
            )
        # Between words without an operator, and in an OR, PubMed leaves out a term it does not find.
        translation = f" {_plain(self.query_translation or '')} "
        searched: list[str] = []
        left_out: list[str] = []
        for phrase in self.phrases_not_found:
            dropped = self.query_translation and f" {_plain(phrase)} " not in translation
            (left_out if dropped else searched).append(repr(phrase))
        if searched:
            found.append(QueryIssue(missing("term", searched)))
        if left_out:
            named, them = ("a term", "it") if len(left_out) == 1 else (f"{len(left_out)} terms", "them")
            found.append(
                QueryIssue(f"PubMed did not find {named} and searched the rest without {them}: {', '.join(left_out)}")
            )
        found += [replace(issue, text=f"{issue.text}.") for issue in self.tag_issues(query)]
        if numbers := _decimals(query):
            found.append(
                QueryIssue(
                    f"PubMed searches {', '.join(f'{number} as {left} beside {right}' for number, left, right in numbers)}"
                    ", so a hit need not contain the number",
                    "PubMed searches a decimal number as two numbers beside each other, so a hit need not contain it",
                )
            )
        if ignored := [phrase for phrase in self.phrases_ignored if stopwords or "[" in phrase]:
            found.append(QueryIssue(f"PubMed ignored {', '.join(map(repr, ignored))} (stopword)."))
        if self.provider_error:
            found.append(QueryIssue(f"PubMed reported an error: {self.provider_error}"))
        return found

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe form that mirrors NCBI's WarningList/ErrorList grouping."""
        return {
            "query_translation": self.query_translation,
            "translation_set": [{"from": item.source, "to": item.target} for item in self.translation_set],
            "warning_list": {
                "quoted_phrases_not_found": list(self.quoted_phrases_not_found),
                "phrases_ignored": list(self.phrases_ignored),
                "output_messages": list(self.output_messages),
            },
            "error_list": {
                "phrases_not_found": list(self.phrases_not_found),
                "fields_not_found": list(self.fields_not_found),
            },
            "provider_error": self.provider_error,
            "has_issues": self.has_issues,
        }

    @classmethod
    def from_snapshot(cls, snapshot: Mapping[str, Any]) -> PubMedQueryDiagnostics:
        """Read the diagnostics of an ESearch snapshot, which names NCBI's groups ``provider_*``."""
        return cls.from_dict(
            {
                **snapshot,
                "warning_list": snapshot.get("provider_warnings"),
                "error_list": snapshot.get("provider_errors"),
            }
        )

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PubMedQueryDiagnostics:
        """Rebuild diagnostics from :meth:`to_dict` output; unknown or malformed parts are dropped."""
        raw_warnings, raw_errors = data.get("warning_list"), data.get("error_list")
        warning_list: Mapping[str, Any] = raw_warnings if isinstance(raw_warnings, dict) else {}
        error_list: Mapping[str, Any] = raw_errors if isinstance(raw_errors, dict) else {}
        translation = data.get("query_translation")
        provider_error = data.get("provider_error")
        raw_set = data.get("translation_set")
        entries = tuple(
            TranslationEntry(str(item["from"]), str(item["to"]))
            for item in (raw_set if isinstance(raw_set, list) else [])
            if isinstance(item, dict) and "from" in item and "to" in item
        )
        return cls(
            query_translation=translation if isinstance(translation, str) else None,
            translation_set=entries,
            quoted_phrases_not_found=_strings(warning_list.get("quoted_phrases_not_found")),
            phrases_ignored=_strings(warning_list.get("phrases_ignored")),
            output_messages=_strings(warning_list.get("output_messages")),
            phrases_not_found=_strings(error_list.get("phrases_not_found")),
            fields_not_found=_strings(error_list.get("fields_not_found")),
            provider_error=provider_error if isinstance(provider_error, str) and provider_error else None,
        )


@dataclass(frozen=True, slots=True)
class QueryProbe:
    """A count-only PubMed ESearch and what PubMed said about the query."""

    query: str
    count: int
    diagnostics: PubMedQueryDiagnostics


def _strings(values: Iterable[Any] | None) -> tuple[str, ...]:
    if not isinstance(values, (list, tuple)):
        return ()
    return tuple(str(value) for value in values if isinstance(value, str) and value.strip())


__all__ = [
    "NEAR_FIELDS",
    "PubMedQueryDiagnostics",
    "QueryIssue",
    "QueryProbe",
    "ShortTag",
    "TranslationEntry",
    "issues_of_many",
]
