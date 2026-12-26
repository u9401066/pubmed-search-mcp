"""Keep the records whose own text or issue year fits, and say what was left out.

PubMed finds words, not patterns, and its publication date covers the print and
the electronic date alike. Both filters therefore read the records themselves.
A record that could not be read is neither kept nor dropped: it stays ``failed``
in the reading, so a caller can say that the answer is incomplete.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pubmed_search.application.fulltext.sections import search_pattern
from pubmed_search.application.records import Reading, record_values
from pubmed_search.domain.services.sentences import sentence_spans
from pubmed_search.domain.services.typography import as_digits, as_typed, with_decimal_points
from pubmed_search.shared.exceptions import PublicRequestError

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence


def text_pattern(regex: str) -> re.Pattern[str]:
    """The pattern of ``--grep``, read as `search_pattern` does.

    Raises:
        PublicRequestError: *regex* is not one.
    """
    try:
        return search_pattern(regex)
    except re.error as exc:
        raise PublicRequestError(f"--grep {regex!r} is not a regular expression: {exc}") from None


def _pieces(values: Mapping[str, Any], subheadings: bool) -> Iterator[tuple[str, str]]:
    yield "title", values.get("title") or ""
    for section in (values.get("abstract") or "").splitlines():
        yield "abstract", section
    for name in ("pubtypes", "mesh_full" if subheadings else "mesh", "keywords"):
        for entry in values.get(name) or ():
            yield name, entry


def _matches(pattern: re.Pattern[str], text: str) -> tuple[str, list[tuple[int, int]]]:
    """*text* as it is shown, and where *pattern* matches it, with its numbers as printed or as typed."""
    typed = as_typed(text)
    if len(typed) != len(text):
        text = typed
    spans = {match.span() for form in {typed, with_decimal_points(typed)} for match in pattern.finditer(form)}
    digits, places = as_digits(typed)
    if digits != typed:
        places.append(len(typed))
        for match in pattern.finditer(with_decimal_points(digits)):
            start, end = match.span()
            spans.add((places[start], places[max(end - 1, start)] + (end > start)))
    return text, sorted(spans)


def _sentences_around(section: str, matches: Sequence[tuple[int, int]]) -> list[str]:
    """The sentences each match lies in, from its first to its last one."""
    spans = list(sentence_spans(section))
    found: dict[tuple[int, int], None] = {}
    for match_start, match_end in matches:
        first = next((start for start, end in spans if match_start < end), 0)
        last = next((end for _start, end in spans if match_end <= end), len(section))
        found[first, last] = None
    return [section[start:end] for start, end in found]


def matching_text(pattern: re.Pattern[str], values: Mapping[str, Any], *, subheadings: bool = False) -> list[str]:
    """What *pattern* matches in a record, behind the field it is in.

    A match lies within the title, one labelled section of the abstract (all of it without labels), one heading,
    type or keyword. Of an abstract the sentences the match lies in are given. With *subheadings* a heading is read
    as ``mesh_full`` has it, without its ``*`` and alone.
    """
    found = []
    for where, piece in _pieces(values, subheadings):
        shown, matches = _matches(pattern, piece)
        if where == "mesh_full" and not matches:
            unmarked = piece.replace("*", "")
            matches = _matches(pattern, unmarked)[1] or _matches(pattern, unmarked.split("/")[0])[1]
        if matches:
            texts = _sentences_around(shown, matches) if where == "abstract" else [piece]
            found += [f"{where}: {text}" for text in texts]
    return found


@dataclass
class Narrowed:
    """What the filters left of a list of records.

    Attributes:
        pmids: The records that fit, in the order given.
        matches: What matched the patterns, by PMID.
        unmatched: How many records the patterns left out.
        without_abstract: How many of those have no abstract to search.
        other_years: How many the issue year left out.
        undated: How many of those have no year.
    """

    pmids: list[str] = field(default_factory=list)
    matches: dict[str, list[str]] = field(default_factory=dict)
    unmatched: int = 0
    without_abstract: int = 0
    other_years: int = 0
    undated: int = 0


def narrow(
    pmids: Sequence[str],
    articles: Reading,
    *,
    patterns: Sequence[re.Pattern[str]] = (),
    years: tuple[int | None, int | None] = (None, None),
    subheadings: bool = False,
) -> Narrowed:
    """The records of *articles* in which each of *patterns* matches somewhere and whose ``year`` lies within *years*.

    *subheadings* is that of `matching_text`.
    """
    kept = Narrowed()
    since, until = years
    for pmid in pmids:
        if pmid not in articles.rows:
            continue
        values = record_values(articles.rows[pmid])
        if since or until:
            year = values["year"]
            if year is None or year < (since or year) or year > (until or year):
                kept.other_years += 1
                kept.undated += year is None
                continue
        if patterns:
            found = [matching_text(pattern, values, subheadings=subheadings) for pattern in patterns]
            if not all(found):
                kept.unmatched += 1
                kept.without_abstract += values["abstract"] is None
                continue
            kept.matches[pmid] = list(dict.fromkeys(text for texts in found for text in texts))
        kept.pmids.append(pmid)
    return kept


__all__ = ["Narrowed", "matching_text", "narrow", "text_pattern"]
