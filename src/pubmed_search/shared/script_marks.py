"""Superscripts and subscripts in plain text: how they are written, and when two spellings are the same.

Design:
    PubMed has no single plain spelling. Its web page and its abstract format
    show ``CD8<sup>+</sup>`` as ``CD8+``, its MEDLINE format as ``CD8(+)``,
    and titles have the brackets in both text formats. This server writes what
    the page shows (``CD8+``, ``A2-2``, ``kg-1``), except where two numbers
    would run together: 10<sup>5</sup> is ``10^5``, never ``105``.
    :func:`mark_scripts` is that rule, for titles and abstracts alike.

    :func:`fold_scripts` reduces every spelling a reader can copy to one:
    markup, brackets, ``^`` and ``_`` (also ``^{}``), Unicode characters and
    none at all. ``10^5`` keeps its mark there, because ``105`` is another
    number.

Maintenance:
    Pure text functions; nothing here decodes entities or MathML.
"""

from __future__ import annotations

import re
import unicodedata

_TAG_RE = re.compile(r"</?[A-Za-z][\w:-]*(?:\s[^<>]*)?/?>")
# Crossref pretty-prints many abstracts, so white space and inline tags can stand
# around a superscript: "10\n   <jats:sup><jats:italic>−</jats:italic> 5</jats:sup>".
_INLINE_GAP = (
    r"(?i:\s|</?(?:[\w-]+:)?(?:italic|bold|underline|i|b|u|em|strong|sub|span|xref|mrow|mn|mo|mi)(?:\s[^<>]*)?>)*"
)
_SUP_OPEN = r"(?i:<(?:[\w-]+:)?sup(?:\s[^<>]*)?>)"
_SUPERSCRIPT_NUMBER_RE = re.compile(
    rf"(?:(?P<base>(?<![\d.])10|\d)(?P<before>{_INLINE_GAP}))?{_SUP_OPEN}(?P<inner>{_INLINE_GAP})"
    rf"(?P<sign>[-+−–—‐‑‒]?){_INLINE_GAP}(?P<number>(?:\d|[nk]\b).*?)(?i:</(?:[\w-]+:)?m?sup>)"
    rf"(?P<after>{_INLINE_GAP})(?=(?P<next>[^\W_]?))",
    re.DOTALL,
)
# MathML writes a power as <msup><mn>10</mn><mn>6</mn></msup>; any of these tags may carry attributes.
_MATHML_POWER_RE = re.compile(
    r"<(?:[\w-]+:)?msup(?:\s[^<>]*)?>\s*(?:<(?:[\w-]+:)?(?:mrow|mstyle)(?:\s[^<>]*)?>\s*)*"
    r"<(?:[\w-]+:)?mn(?:\s[^<>]*)?>\s*([\d.]*\d)\s*</(?:[\w-]+:)?mn>"
    r"\s*(?:</?(?:[\w-]+:)?(?:mrow|mstyle)(?:\s[^<>]*)?>\s*)*",
    re.IGNORECASE,
)
_SUBSCRIPT_NUMBER_RE = re.compile(r"(?<=\d)<((?:[\w-]+:)?sub)>(?=\d)", re.IGNORECASE)
_NUMBER_AFTER_SUBSCRIPT_RE = re.compile(r"(?<=\d)</((?:[\w-]+:)?sub)>(?=\d)", re.IGNORECASE)


def _has_space(gap: str) -> bool:
    return any(char.isspace() for char in _TAG_RE.sub("", gap))


def _superscript_number(match: re.Match[str]) -> str:
    base, after, following = match.group("base", "after", "next")
    exponent = match["sign"] + match["number"]
    apart = after if _has_space(after) else f" {after}"
    if not base:
        return match["inner"] + exponent + (apart if following.isdigit() else after)
    spaced = _has_space(match["before"] + match["inner"])
    # In "10 <sup>18</sup>F-FDG scans" the superscript belongs to the next word.
    if base == "10" and not (spaced and following.isalpha() and not _has_space(after)):
        return f"10^{exponent}{apart if following else after}"
    text = f"{base} ^{exponent}" if spaced else f"{base}^{exponent}"
    return text + (apart if following.isdigit() else after)


def mark_scripts(markup: str) -> str:
    """Keep a number apart from the raised or lowered number beside it; the caller then drops the tags.

    The mark only says "superscript" (``^``) or "subscript" (``_``). White space
    before it stays, except after 10, because "3 <sup>2</sup> design" and
    "341 <sup>131</sup> I" look alike.
    """
    marked = _SUPERSCRIPT_NUMBER_RE.sub(_superscript_number, _MATHML_POWER_RE.sub(r"\1<sup>", markup))
    return _NUMBER_AFTER_SUBSCRIPT_RE.sub(r"</\1> ", _SUBSCRIPT_NUMBER_RE.sub(r"_<\1>", marked))


_RAISED = "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ"
_LOWERED = "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₒₓₕₖₗₘₙₚₛₜ"
_UNICODE_SCRIPT_RE = re.compile(f"[{_RAISED}]+|[{_LOWERED}]+")
# "\^" and "\_" are the Markdown escapes of the two marks.
_ESCAPED_MARK_RE = re.compile(r"\\(?=[\^_()+])")
_BRACED_RE = re.compile(r"[\^_]\{([^{}]*)\}")
# Brackets right after a character: "CD8(+)", "10(5)", "T(RM)", "AUC(0-24 h)"; innermost first.
_BRACKETED_RE = re.compile(r"(?<=[^\s(\[{,;:=])(?:\^|_)?\(([^()]{1,40})\)")
# Brackets before a word: "(18)F-FDG", "[(68)Ga]Ga".
_LEADING_RE = re.compile(r"(?<![^\s\[(])\((\d{1,3}m?)\)(?=[^\W\d_])")
# Brackets apart from the word, as in "Prkch (-/-)" and "I (2) = 50%".
_APART_RE = re.compile(r"(?<=\s)\((?=[^()]*[-+−–])([-+−–/\d]{1,5})\)|(?<=\b[^\W\d_]\s)\((\d)\)")
# "10- 4": publishers put white space inside a superscript.
_SPACED_SIGN_RE = re.compile(r"(?<=\d[-−–])\s(?=\d)|(?<=\d\^[-−–])\s(?=\d)")
_TEN_POWER_RE = re.compile(r"(?<![\d.])(10)\s\^(?=\d)")
_NUMBER_MARK_RE = re.compile(r"(?P<letter>[^\W\d_])?(?P<number>\d+)[\^_](?=\d)")
# A mark that does not stand between two digits.
_OTHER_MARK_RE = re.compile(r"(?<!\d)[\^_](?=\S)|[\^_](?=[^\s\d])")
_MAX_NESTING = 4


def _scripted(content: str, following: str) -> str:
    """The script behind a mark, and a space before a number that would run into it."""
    return f"^{content}" + (" " if content[-1:].isdecimal() and following.lstrip("^_")[:1].isdecimal() else "")


def _number_mark(match: re.Match[str]) -> str:
    mark = "" if match["letter"] and match["number"] != "10" else "^"
    return f"{match['letter'] or ''}{match['number']}{mark}"


# Brackets that can only be a script, not an abbreviation or a year: "CO(2)", "Ca(2+)", "10(-6)", "K(m)".
_CERTAIN_BRACKET_RE = re.compile(r"(?<=[^\W_])\(([-+−–]?\d{1,3}[-+−–]?|[-+−–]{1,2}|[^\W\d_])\)")


def fold_title_scripts(title: str) -> str:
    """Like :func:`fold_scripts` for a cited title, where a lost space ("sclerosis(ALS)") is no script."""
    marked = _CERTAIN_BRACKET_RE.sub(lambda match: _scripted(match[1], match.string[match.end() :][:2]), title)
    return fold_scripts(marked, brackets=False)


def fold_scripts(text: str, *, brackets: bool = True) -> str:
    """*text* with one spelling of its scripts: ``CD8+``, ``TRM``, ``SO42-``; ``^`` only after a number.

    A digit that belongs to a name (``SO4^2-``) loses the mark like the letters
    do. A number of its own, and any 10 (``x10^5``), keeps it.

    Every bracket that directly follows a character counts as a script, which
    is harmless when both sides of a comparison are folded; with *brackets*
    off they stay, for a text that starts or ends inside one.
    """

    def replaced(match: re.Match[str]) -> str:
        return _scripted(match[1], match.string[match.end() :][:2])

    def unicode_script(match: re.Match[str]) -> str:
        return _scripted(unicodedata.normalize("NFKC", match[0]), match.string[match.end() :][:2])

    folded = _UNICODE_SCRIPT_RE.sub(unicode_script, _ESCAPED_MARK_RE.sub("", text))
    folded = _BRACED_RE.sub(replaced, folded)
    if brackets:
        folded = _APART_RE.sub(r"\1\2", _LEADING_RE.sub(r"\1", folded))
        for _ in range(_MAX_NESTING):
            folded = _BRACKETED_RE.sub(replaced, folded)
    folded = _TEN_POWER_RE.sub(r"\1^", _SPACED_SIGN_RE.sub("", folded))
    return _NUMBER_MARK_RE.sub(_number_mark, _OTHER_MARK_RE.sub("", folded))


__all__ = ["fold_scripts", "fold_title_scripts", "mark_scripts"]
