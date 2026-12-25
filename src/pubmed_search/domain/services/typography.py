"""What typesetting adds to a text without a reader seeing it.

Publishers write one word in several ways that look the same: with a non-breaking hyphen, an en
dash, a ligature or a curly apostrophe, or with a soft hyphen in it. A search for the word as typed
on a keyboard has to find them all.
"""

from __future__ import annotations

from .mesh_phrase_matching import normalize_hyphens

#: Soft hyphen, zero-width space, word joiner and byte order mark: they only tell where a line may break.
_INVISIBLE = dict.fromkeys((0x00AD, 0x200B, 0x2060, 0xFEFF))
_QUOTES = {ord("‘"): "'", ord("’"): "'", ord("“"): '"', ord("”"): '"'}


def drop_invisible(text: str) -> str:
    """*text* without the characters that only mark where a line may break."""
    return text.translate(_INVISIBLE)


def as_typed(text: str) -> str:
    """*text* as a keyboard writes it, to compare two spellings; what is shown stays as published."""
    return normalize_hyphens(drop_invisible(text)).translate(_QUOTES)


__all__ = ["as_typed", "drop_invisible"]
