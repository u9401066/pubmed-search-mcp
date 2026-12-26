"""The one check between a caller's text and PubMed: what PubMed would drop, or read as something else.

Live ESearch (2026-12-24) drops an operator that opens or closes a bracket and
searches the rest: ``ketamine[tiab] AND (NOT review[pt])`` returns the reviews.
:func:`pubmed_query` writes such a NOT as ``all[sb] NOT`` and refuses what has
no single reading. :func:`unread_operators` finds, in PubMed's reply, the
operators it still did not run, and :func:`reread_query` what to run
instead where it took plain words for an author, or only the initials of one.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from pubmed_search.application.reference_verification.queries import PUBMED_STOPWORDS
from pubmed_search.application.search.query_validator import validate_query
from pubmed_search.application.search.question_wording import has_search_operators, plain_question
from pubmed_search.domain.services.pubmed_boolean import boolean_operator
from pubmed_search.shared.exceptions import PublicRequestError

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pubmed_search.domain.value_objects.query_diagnostics import PubMedQueryDiagnostics

OPERATOR_HELP = (
    "Put AND, OR and NOT in capitals between two terms; to exclude records write all[sb] NOT (terms), "
    "and A NOT B instead of A AND NOT B"
)
_TOKEN = re.compile(r'"[^"]*"|\[[^\]]*\]|[()]|[^\s()"\[\]]+')
_QUOTED = re.compile(r'"[^"]*"')
#: "a[tiab] and not b[tiab]": PubMed drops the "and" and finds nothing. Between plain words it runs NOT.
_AND_THEN_OPERATOR = re.compile(r'(?<![^\s()"])and\s+(?:or|not)(?=[\s("])', re.IGNORECASE)
_BRACKET_AND_THEN_OPERATOR = re.compile(r'[)"]\s*and\s+(?:or|not)(?=[\s("])', re.IGNORECASE)
#: "operating room (OR)": an abbreviation, which PubMed skips.
_BRACKETED_ABBREVIATION = re.compile(r'\s*\((?:AND|OR|NOT)\)(?=([^"]*"[^"]*")*[^"]*$)')
#: A translated term that starts with an operator, which PubMed searched as text: "Not"[All Fields].
_OPERATOR_AS_TEXT = re.compile(r'"((?:and|or|not)(?: [^"]*)?)"\[', re.IGNORECASE)
#: Two plain words PubMed searched as a surname and initials: young, in[Author].
_NAME = re.compile(r"(?<![\w'-])(\w+),? (\w+)\[(?:Author|Investigator)\]")
_NOT_THEN_WORD = re.compile(r"(?<=[^\s()])\s+not\s+([^\s()]+)")


def _refusal(problem: str, query: str) -> PublicRequestError:
    return PublicRequestError(f"{problem} in {query.strip()}. {OPERATOR_HELP}")


def _spell_out_opening_not(query: str) -> str:
    """Put ``all[sb]`` before every NOT that opens the query or a bracket; refuse a misplaced operator."""
    inserts: list[int] = []
    excluding = [False]  # per open bracket: it began with NOT
    before = "("
    for match in _TOKEN.finditer(query):
        part = match[0]
        operator = boolean_operator(part)
        if part == "(":
            excluding.append(False)
        elif part == ")":
            if boolean_operator(before):
                raise _refusal(f"PubMed drops the {before} before a closing bracket", query)
            if len(excluding) > 1:
                excluding.pop()
        elif operator and before == "(":
            if operator != "NOT":
                raise _refusal(f"PubMed drops the {part} after an opening bracket", query)
            inserts.append(match.start())
            excluding[-1] = True
        elif operator == "OR" and excluding[-1]:
            raise PublicRequestError(
                f"The NOT of a bracket with OR can exclude its first term alone or all of them in {query.strip()}. "
                "Write all[sb] NOT (a OR b), or (all[sb] NOT a) OR b"
            )
        before = part
    for position in reversed(inserts):
        query = f"{query[:position]}all[sb] {query[position:]}"
    return query


def pubmed_query(query: str) -> str:
    """``query`` as PubMed has to be given it to search what it says.

    Plain wording loses the words that only make it a question. In a query with
    field tags or capital operators, a NOT that opens a bracket is spelled out.

    Raises:
        PublicRequestError: PubMed could not read the query as one meaning; says what to write.
    """
    text = plain_question(_BRACKETED_ABBREVIATION.sub("", query))
    checked = validate_query(text)
    if not checked.is_valid:
        errors = "; ".join(checked.errors)
        raise PublicRequestError(f"PubMed query syntax: {errors}{f'. {OPERATOR_HELP}' if 'operator' in errors else ''}")
    boolean = has_search_operators(text)
    if (_AND_THEN_OPERATOR if boolean else _BRACKET_AND_THEN_OPERATOR).search(_QUOTED.sub('""', text)):
        raise _refusal("Two operators follow each other", text)
    if not boolean and not re.match(r'\s*not\s*["(]', text):
        return text
    return _spell_out_opening_not(text)


def without_misread_names(query: str, translation: str | None) -> str | None:
    """A query to run instead of one without matches, whose words PubMed took for an author's name.

    "stroke in young adults" is searched as ``young, in[Author]``. PubMed skips the
    function word of such a pair ("in") everywhere else, so it is left out. ``None``
    when the translation names no such pair.
    """
    text = _QUOTED.sub(lambda match: '"' * len(match[0]), query)
    for pair in _NAME.findall(translation or ""):
        for first, second in (pair, pair[::-1]):
            for match in re.finditer(rf"(?<![\w-]){first}\s+{second}(?![\w-])(?!\s*\[)", text, re.IGNORECASE):
                words = match[0].split()
                kept = [word for word in words if word not in PUBMED_STOPWORDS]
                if len(kept) < len(words):
                    return " ".join(f"{query[: match.start()]}{' '.join(kept)}{query[match.end() :]}".split())
    return None


def reread_query(query: str, count: int, diagnostics: PubMedQueryDiagnostics) -> str | None:
    """A query to run instead of one in which PubMed read an author's name otherwise than it is written.

    An unknown surname is dropped and the initials are searched alone, so the name is
    quoted. A known name stays as it is: in quotes PubMed no longer adds its other initials.
    """
    whole = query
    for clause, named in diagnostics.names_cut(query):
        whole = whole.replace(clause, named)
    if whole != query:
        return whole
    return None if count else without_misread_names(query, diagnostics.query_translation)


def _follows_a_term(term: str, query: str) -> bool:
    """Whether the words of ``term`` stand in ``query`` after another term, where only an operator can."""
    words = r"\s+".join(map(re.escape, term.split()))
    return any(
        not boolean_operator(query[: match.start()].split()[-1])
        for match in re.finditer(rf"(?<=[^\s(])\s+{words}(?![\w-])", query, re.IGNORECASE)
    )


def unread_operators(query: str, ignored: Iterable[str], translation: str) -> list[str]:
    """The operators of ``query`` PubMed dropped (``ignored``) or searched as words (``translation``).

    PubMed reads "or" and "not" as operators too, so one it ignored changes the
    set. An ignored lowercase "and" changes nothing: PubMed ANDs the terms anyway.
    """
    dropped = [word for word in ignored if word == "AND" or word.upper() in {"OR", "NOT"}]
    unquoted = _QUOTED.sub('""', query)
    as_text = [
        term
        for term in _OPERATOR_AS_TEXT.findall(translation)
        if (" " not in term and re.search(rf'(?<![^\s()"]){term}(?![^\s()"])', unquoted, re.IGNORECASE))
        or _follows_a_term(term, unquoted)
    ]
    return sorted({*dropped, *as_text})


def require_operators_read(query: str, ignored: Iterable[str], translation: str) -> None:
    """Refuse a Boolean query whose reply answers another question than the one it asks.

    Raises:
        PublicRequestError: PubMed ignored one of its operators or searched it as a word.
    """
    if has_search_operators(query) and (unread := unread_operators(query, ignored, translation)):
        raise PublicRequestError(
            f"PubMed ignored an operator or searched it as a word ({', '.join(unread)}) in {query}, "
            f"so its counts would answer another question. {OPERATOR_HELP}"
        )


def operator_note(query: str, diagnostics: PubMedQueryDiagnostics) -> str | None:
    """What PubMed made of a "not" in plain wording, where it may not have been meant as an operator."""
    if has_search_operators(query):
        return None
    if unread := unread_operators(query, diagnostics.output_messages, diagnostics.query_translation or ""):
        return f"PubMed did not search {', '.join(map(repr, unread))}"
    if match := _NOT_THEN_WORD.search(_QUOTED.sub('""', query)):
        return f"PubMed runs 'not' as NOT: records with {match[1]!r} are left out. Without the 'not' they are included"
    return None


__all__ = [
    "OPERATOR_HELP",
    "operator_note",
    "pubmed_query",
    "require_operators_read",
    "reread_query",
    "unread_operators",
    "without_misread_names",
]
