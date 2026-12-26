"""Which references a passage cites, by the links that the source has in its text.

A citation is the place where its link ends and the reference, ``12:31452104``: the number or name in the
reference list, or the position there, and the PMID that the list has. Without a PMID it is
``12 (doi 10.1000/x)`` or ``12 (no PMID)``. A link to a study, as in Cochrane reviews, cites each of its reports under
its name, ``Lee 2019:31452104``; ``Lee 2019 (no PMID, 2 entries)`` stands for two of them.
``1-4 (only the linked ones listed)`` is a printed range whose other references are not certain. The place counts the
characters of a text before it but not the white space, so that it stays right however lines and spaces are laid out
later.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

Citations = tuple[tuple[int, str], ...]

# The number of an entry can stand in brackets or before one; in "Lee (2017)" they belong to the name.
_MARKED_LABEL_RE = re.compile(r"[\[(]?([^\[\]()]*)[\])]?")


def listed_name(label: str) -> str:
    """The number or name of an entry of the reference list, without the marks around it."""
    name = label.strip(" .")
    match = _MARKED_LABEL_RE.fullmatch(name)
    return match[1].strip(" .") if match else name


def printed_length(text: str) -> int:
    """The characters of *text* without white space, which is what the place of a citation counts."""
    return sum(map(len, text.split()))


def shifted(citations: Iterable[tuple[int, str]], by: int) -> Citations:
    """*citations* of a text that now stands behind *by* other characters."""
    return tuple((place + by, name) for place, name in citations)


def cut_out(citations: Citations, start: int, length: int) -> Citations:
    """*citations* of a text from which *length* characters after *start* were taken."""
    return tuple(
        (place if place <= start else place - length, name)
        for place, name in citations
        if not start < place <= start + length
    )


def cited_between(citations: Citations, start: int, end: int) -> tuple[str, ...]:
    """The references cited after *start* and up to *end*, each once, in the order of the text."""
    return tuple(dict.fromkeys(name for place, name in citations if start < place <= end))


__all__ = ["Citations", "cited_between", "cut_out", "listed_name", "printed_length", "shifted"]
