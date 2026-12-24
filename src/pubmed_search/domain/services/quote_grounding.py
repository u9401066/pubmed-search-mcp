"""Deterministic checks that a quote and a reported number come from a source text.

Design:
    One rule set for the product and for its evaluation: ``evidence_check``
    applies it to an agent's answer before delivery, and the Claude Code
    harness grades evidence tables with it. A quote counts when every
    ellipsis-separated fragment appears verbatim, in order, after Unicode,
    dash, quote-mark, case and whitespace normalization; a leading section
    label ("RESULTS:") is ignored. Inline markup (``α<sub>2</sub>``) and HTML
    entities are folded first, and so is the mark of a superscript or an index: the
    server writes ``10^6`` where E-utilities XML text reads ``106``, and a quote
    copied from either must match. A number counts when it appears as a whole number,
    thousands separators allowed.

Maintenance:
    Keep this module pure (no I/O); the source text is the caller's.
"""

from __future__ import annotations

import html
import re
import unicodedata

_DASHES = dict.fromkeys(map(ord, "‐‑‒–—−"), "-")
_QUOTES = {ord("‘"): "'", ord("’"): "'", ord("“"): '"', ord("”"): '"'}
_SECTION_LABEL = re.compile(r"^(?:[A-Z][A-Za-z /&]{2,40}):\s+")
_ELLIPSIS = re.compile(r"\[\.\.\.\]|\.\.\.|…")
# Inline formatting PubMed keeps in titles and abstracts; never a bare "<" as in "p<0.05".
_INLINE_TAG = re.compile(r"</?(?:sub|sup|i|b|u|em|strong|sc|span|br)\b[^<>]*>", re.IGNORECASE)
# "10^6", and "x^2" or "D_max" from a formula.
_SCRIPT_MARK = re.compile(r"(?:(?<=\d)\s?|(?<=\w))\^(?=[-+]?\w)|(?<=[^\W_])_(?=[^\W_])")
_THOUSANDS = re.compile(r"(?<=\d)[ ,  ](?=\d{3}\b)")


def normalize_text(text: str) -> str:
    """Case-, whitespace-, dash- and quote-insensitive form used for verbatim matching."""
    plain = _INLINE_TAG.sub("", html.unescape(text))
    folded = unicodedata.normalize("NFKC", plain).translate(_DASHES).translate(_QUOTES).lower()
    folded = _SCRIPT_MARK.sub("", folded)
    return re.sub(r"\s+", " ", folded).strip()


def quote_in_source(quote: str, source: str) -> bool:
    """Whether every ellipsis-separated fragment of ``quote`` appears verbatim, in order, in ``source``."""
    cleaned = _SECTION_LABEL.sub("", quote.strip())
    # Normalize before stripping, so curly quotes around the quote are removed too.
    fragments = [normalize_text(part).strip(" .;,\"'") for part in _ELLIPSIS.split(cleaned)]
    fragments = [fragment for fragment in fragments if fragment]
    if not fragments:
        return False
    haystack, position = normalize_text(source), 0
    for fragment in fragments:
        found = haystack.find(fragment, position)
        if found < 0:
            return False
        position = found + len(fragment)
    return True


def number_in_text(number: object, text: str) -> bool:
    """Whether a positive whole ``number`` appears in ``text`` as a whole number."""
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        return False
    joined = _THOUSANDS.sub("", text)
    return re.search(rf"(?<![\d.]){number}(?![\d.])", joined) is not None


__all__ = ["normalize_text", "number_in_text", "quote_in_source"]
