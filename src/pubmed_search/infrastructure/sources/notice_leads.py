"""The words of a correction notice above a table or figure that it prints.

A correction can print an item as it was and as it should be, both under one number, and only the
text says which is which ("Table 1 should read:" ... "instead of:"). What the words mean is not judged
here: the reader gets them as they stand, with the place where they stand. They are left out when they
name another table or figure, or when they introduced an earlier item of the same number.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from pubmed_search.application.fulltext.sections import VERSION_WORDS
from pubmed_search.domain.services.sentences import sentence_spans

if TYPE_CHECKING:
    from collections.abc import Sequence

_VERSION_RE = re.compile(rf"\b(?:{VERSION_WORDS})\b", re.IGNORECASE)
_KINDS = {"fig": r"fig\w*", "table": r"tab(?:le\w*|s?(?=\.))"}
# "The corrected Table 2", "Table 2 was published as": {} is what the words speak of.
_NAMED_VERSION = rf"\b(?:(?:{VERSION_WORDS})\b(?:\W+\w+){{{{0,4}}}}?\W+{{0}}|{{0}}s?\b.*\b(?:{VERSION_WORDS})\b)"
# What follows the sentence is what it speaks of: "... appears below", "... is provided in this correction."
_ANNOUNCES_RE = re.compile(
    r"\b(?:below|here(?:in)?|the following|as follows)\b"
    r"|\b(?:is|are)\s+(?:shown|displayed|provided|presented)(?:\s+(?:in|with)\s+this\s+\w+)?\W*$",
    re.IGNORECASE,
)
# "... the previous incorrect version shown here."
_VERSION_SHOWN_RE = re.compile(
    rf"\b(?:{VERSION_WORDS})\s+versions?\b.*\b(?:shown|displayed|printed|given|presented|provided|appears?)\s+(?:below|here)\W*$",
    re.IGNORECASE,
)
# "but should have appeared as shown below."
_AS_RE = re.compile(r"\bas(?:\s+(?:shown|follows))?(?:\s+below)?\W*$", re.IGNORECASE)
_PROSE_RE = re.compile(r"\b(?:appears?|are|can|had|has|have|is|reads?|should|was|were)\b", re.IGNORECASE)
# "Two values in Table 4 were incorrect:" introduces a list of errors.
_FAULT_RE = re.compile(rf"\b(?:be|been|is|are|was|were)\s+(?:\w+\s+)?(?:{VERSION_WORDS})\W*$", re.IGNORECASE)
# "Incorrect versions of Tables 1 and 2.", "Correct Table 3. Mean scores", "Corrected version:", "Table 1, corrected"
_VERSION_HEADING = (
    rf"\W*(?:(?:the|of|versions?|{VERSION_WORDS})\W+)*(?:{VERSION_WORDS}|versions?)(?:\W+(?:of\W+)?{{0}}\b.*|\W*)"
    rf"|\W*{{0}}\W*\w{{{{1,4}}}}\W+(?:{VERSION_WORDS})\W*(?:\w+\W*)?|\W*(?:before|after|errors?)\W*"
)
_NUMBER = r"(?-i:\b[A-Z]{1,2}\s?)?\d+[A-Za-z]?\b|(?-i:\b[IVX]+\b)"
_MENTION_RE = re.compile(
    rf"\b(?:(?P<fig>{_KINDS['fig']})|(?P<table>{_KINDS['table']}))\W{{0,3}}"
    rf"(?P<numbers>(?:{_NUMBER})(?:\s*(?:,\s*and|,|and|&|or|to|[-\u2013])\s*(?:{_NUMBER}))*)?",
    re.IGNORECASE,
)
_LABEL_NUMBER_RE = re.compile(rf"(?:(?<=\s)|^)(?:{_NUMBER})", re.IGNORECASE)
_RANGE_RE = re.compile(rf"({_NUMBER})\s*(?:to|[-\u2013])\s*({_NUMBER})", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class PrintedItem:
    """A table or figure as its label names it; ``number`` is empty when the source gives it none."""

    kind: Literal["fig", "table"]
    number: str = ""

    @classmethod
    def of(cls, kind: Literal["fig", "table"], label: str) -> PrintedItem:
        found = _LABEL_NUMBER_RE.search(label)
        return cls(kind, _key(found[0]) if found else "")


def lead_of(lines: Sequence[str], item: PrintedItem, earlier: Sequence[PrintedItem] = ()) -> str:
    """The words among *lines* that introduce *item*, with its caption when it has no label; empty without any.

    *lines* are the paragraphs since another item was printed, and *earlier* the items printed between them and
    this one. The nearest paragraph that names a version counts. One further up can be about anything, so it must
    name the item. The caption of a figure alone is left out: it can be that of the image above it.
    """
    caption = ""
    if lines and not (item.number or earlier) and (captioned := _captioned(lines[-1])):
        item, (*lines, caption) = captioned, lines
    for distance, line in enumerate(reversed(lines)):
        lead, names_version = _introduction(line, _KINDS[item.kind]), _VERSION_RE.search(line)
        if lead and _speaks_of(lead, item, earlier) and (not distance or (_names(lead, item) and names_version)):
            return f"{lead} {caption}".strip()
        if names_version:
            break
    return caption if item.kind == "table" or _VERSION_RE.search(caption) else ""


def _captioned(line: str) -> PrintedItem | None:
    """What *line* is the caption or heading of, for an item without a label of its own."""
    mention = None if _PROSE_RE.search(line) or _VERSION_RE.match(line) else _MENTION_RE.search(line)
    if mention is None or not (mention.start() == 0 or line[-1].isalnum()):
        return None
    return PrintedItem.of("fig" if mention["fig"] else "table", mention["numbers"] or "")


def _introduction(paragraph: str, kind: str) -> str:
    sentences = [" ".join(paragraph[start:end].split()) for start, end in sentence_spans(paragraph)][-2:]
    if not sentences:
        return ""
    if re.fullmatch(_VERSION_HEADING.format(kind), paragraph, re.IGNORECASE) and not _PROSE_RE.search(paragraph):
        return " ".join(paragraph.split())
    last = sentences[-1].rstrip("]")
    is_open = last.endswith(":") or ((last[-1].isalnum() or _AS_RE.search(last)) and _VERSION_RE.search(last))
    if is_open and re.search(r"\w", last) and not _FAULT_RE.search(last):
        return sentences[-1]
    named = re.compile(_NAMED_VERSION.format(kind), re.IGNORECASE)
    return next(
        (
            text
            for text in reversed(sentences)
            if (named.search(text) and _ANNOUNCES_RE.search(text)) or _VERSION_SHOWN_RE.search(text)
        ),
        "",
    )


def _names(sentence: str, item: PrintedItem) -> bool:
    numbers = [mention["numbers"] or "" for mention in _MENTION_RE.finditer(sentence) if mention[item.kind]]
    return bool(item.number) and any(_same(item.number, number) for text in numbers for number in _numbers(text))


def _speaks_of(sentence: str, item: PrintedItem, earlier: Sequence[PrintedItem]) -> bool:
    mentions = list(_MENTION_RE.finditer(sentence))
    if not earlier and not (mentions and item.number):
        return True  # Nothing names another item; an image without a number can be that of a table.
    own = [mention for mention in mentions if mention[item.kind]]
    numbers = {number for mention in own for number in _numbers(mention["numbers"] or "")}
    is_plural = any(mention[item.kind].lower().endswith("s") for mention in own)
    if item.number and item in earlier:
        return False
    if item.number and numbers:
        return any(_same(item.number, number) for number in numbers)
    return bool(own) and (not earlier or is_plural)


def _numbers(text: str) -> set[str]:
    found = {_key(number) for number in re.findall(_NUMBER, text, re.IGNORECASE)}
    for first, last in _RANGE_RE.findall(text):
        start, end = (re.fullmatch(r"(\D*)(\d+)\D?", _key(number)) for number in (first, last))
        if start and end:
            found.update(f"{start[1]}{number}" for number in range(int(start[2]), min(int(end[2]), 99)))
    return found


def _key(number: str) -> str:
    return re.sub(r"\s", "", number).lower()


def _same(number: str, other: str) -> bool:
    """Whether two numbers name one item, or one of them a panel of the other ("3" and "3k")."""
    shorter, longer = sorted((number, other), key=len)
    return longer == shorter or (longer[:-1] == shorter and longer[-1].isalpha() and shorter[-1].isdigit())


__all__ = ["PrintedItem", "lead_of"]
