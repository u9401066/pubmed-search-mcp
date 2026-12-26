"""What typesetting adds to a text without a reader seeing it.

Publishers write one word in several ways that look the same: with a non-breaking hyphen, an en
dash, a ligature or a curly apostrophe, or with a soft hyphen in it. A search for the word as typed
on a keyboard has to find them all.
"""

from __future__ import annotations

import re

from .mesh_phrase_matching import normalize_hyphens

#: Soft hyphen, zero-width space, word joiner and byte order mark: they only tell where a line may break.
_INVISIBLE = dict.fromkeys((0x00AD, 0x200B, 0x2060, 0xFEFF))
_QUOTES = {ord("‘"): "'", ord("’"): "'", ord("“"): '"', ord("”"): '"'}

#: Groups of three digits with one separator between them. A number that starts with 0 is a fraction, and one
#: tied to a word belongs to it: "COVID-19 100 patients".
_THOUSANDS = re.compile(r"(?<![\d.,\u00b7])(?<![^\W\d_]-)[1-9]\d{0,2}([,\s'\u00b7])\d{3}(?:\1\d{3})*(?![\d\u00b7])")
_RAISED_POINT = re.compile(r"(?<=\d)\u00b7(?=\d)")


def drop_invisible(text: str) -> str:
    """*text* without the characters that only mark where a line may break."""
    return text.translate(_INVISIBLE)


def as_digits(text: str) -> tuple[str, list[int]]:
    """*text* with numbers as a keyboard writes them, and the place of each character in *text*.

    ``12,579``, ``12 579`` and ``12\u00b7579`` become ``12579``.
    """
    places = list(range(len(text)))
    for match in reversed(list(_THOUSANDS.finditer(text))):
        for place in reversed(range(*match.span())):
            if not text[place].isdigit():
                del places[place]
    return "".join(text[place] for place in places), places


def with_decimal_points(text: str) -> str:
    """*text* with the raised point some journals print, ``0\u00b765``, as ``0.65``."""
    return _RAISED_POINT.sub(".", text)


def as_typed(text: str) -> str:
    """*text* as a keyboard writes it, to compare two spellings; what is shown stays as published."""
    return normalize_hyphens(drop_invisible(text)).translate(_QUOTES)


__all__ = ["as_digits", "as_typed", "drop_invisible", "with_decimal_points"]
