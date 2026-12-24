"""Split biomedical prose into sentences that keep their place in the text."""

from __future__ import annotations

import re

# A boundary is terminal punctuation, optional closing quotes/brackets, then
# whitespace before something that can start a sentence: an uppercase letter
# (any script), a digit, or an opening bracket, quote or copyright sign.
_BOUNDARY = re.compile(r"[.!?][\"'”’)\]]*(?=\s+(\S))")
_SENTENCE_OPENERS = "([\"'“‘©"
# Opening brackets and quotes glued to an abbreviation, as in "(e.g." or "[i.e.".
_WORD_OPENERS = "([{\"'“‘<"
_ABBREVIATIONS = frozenset(
    {
        "approx",
        "apr",
        "aug",
        "avg",
        "ca",
        "cf",
        "chap",
        "co",
        "dec",
        "dept",
        "dr",
        "e.g",
        "eq",
        "eqs",
        "est",
        "et al",
        "excl",
        "feb",
        "fig",
        "figs",
        "i.e",
        "inc",
        "incl",
        "jan",
        "jr",
        "jul",
        "jun",
        "ltd",
        "mar",
        "max",
        "mr",
        "mrs",
        "ms",
        "no",
        "nos",
        "nov",
        "oct",
        "pp",
        "prof",
        "ref",
        "refs",
        "resp",
        "sect",
        "sep",
        "sept",
        "sp",
        "spp",
        "sr",
        "st",
        "subsp",
        "suppl",
        "u.k",
        "u.s",
        "univ",
        "viz",
        "vol",
        "vs",
    }
)


def sentence_spans(text: str, start: int = 0, end: int | None = None) -> list[tuple[int, int]]:
    """Split ``text[start:end]`` into whitespace-trimmed sentence spans.

    Offsets index *text* itself. Common biomedical abbreviations, initials and
    decimals do not end a sentence; an imperfect split still yields a verbatim,
    locatable span.
    """
    stop = len(text) if end is None else min(end, len(text))
    spans: list[tuple[int, int]] = []
    cursor = max(0, start)
    for match in _BOUNDARY.finditer(text, cursor, stop):
        opener = match.group(1)
        if not (opener.isupper() or opener.isdigit() or opener in _SENTENCE_OPENERS):
            continue
        punctuation = match.start()
        preceding = text[cursor:punctuation].rsplit(maxsplit=1)
        word = preceding[-1].lstrip(_WORD_OPENERS) if preceding else ""
        if text[punctuation] == "." and (
            word.casefold().rstrip(".") in _ABBREVIATIONS
            or text[max(cursor, punctuation - 6) : punctuation].casefold().endswith("et al")
            # An initial ("J. Smith"); lowercase single letters are units ("24 h.").
            or (len(word) == 1 and word.isalpha() and word.isupper())
        ):
            continue
        span = _trim(text, cursor, match.end())
        if span is not None:
            spans.append(span)
        cursor = match.end()
    span = _trim(text, cursor, stop)
    if span is not None:
        spans.append(span)
    return spans


def _trim(text: str, start: int, end: int) -> tuple[int, int] | None:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return (start, end) if end > start else None


__all__ = ["sentence_spans"]
