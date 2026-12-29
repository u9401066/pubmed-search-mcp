"""Deterministic checks that a quote and a reported number come from a source text.

Design:
    One rule set for the product and for its evaluation: ``evidence_check``
    applies it to an agent's answer before delivery, and the Claude Code
    harness grades evidence tables with it. A quote counts when every
    ellipsis-separated fragment appears verbatim, in order, after Unicode,
    dash, quote-mark, case and whitespace normalization; a leading section
    label ("RESULTS:") is ignored, but no other words before a colon are: in
    "Statins in sepsis: a systematic review" they are the claim. A label that
    stands against the next word, as in many PubMed abstracts ("MethodsWe",
    "METHODSCT scans"), is no part of that word. Superscripts and subscripts match in every
    spelling a reader can copy (``CD8+``, ``CD8(+)``, ``CD8^+``, ``CD8⁺``,
    markup; see ``shared.script_marks``), but a changed number never does:
    ``105`` is not ``10^5``, and a quote may not cut a number or a word short:
    "nonsignificant" does not hold "significant", nor "900 000" or "75,0" the
    numbers "900" and "75", nor "= - 0.24" the number "0.24". :func:`cut_word`
    names it. A raised decimal point
    ("3·5") equals a full stop.
    :func:`merged_number` names such a loss of the superscript, which a copy
    from PubMed's web page has. A number counts when it appears as a whole
    number, thousands separators allowed.

Maintenance:
    Keep this module pure (no I/O); the source text is the caller's.
"""

from __future__ import annotations

import html
import re
import unicodedata
from difflib import SequenceMatcher
from typing import TYPE_CHECKING

from pubmed_search.shared.script_marks import fold_scripts, mark_scripts

if TYPE_CHECKING:
    from collections.abc import Callable

_DASHES = dict.fromkeys(map(ord, "‐‑‒–—−"), "-")
_QUOTES = {ord("‘"): "'", ord("’"): "'", ord("“"): '"', ord("”"): '"'}
_LABEL_WORDS = (
    "Aims?|Analysis|Background|Conclusions?|Considerations?|Context|Designs?|Discussion|Evidence|Findings?|Funding|Goals?"
    "|Highlights|Hypothesis|Implications?|Importance|Interpretation|Interventions?|Introduction|Limitations?"
    "|Measurements?|Measures?|Methods?|Methodology|Objectives?|Outcomes?|Participants|Patients|Population|Procedures?"
    "|Purposes?|Rationale|Registration|Relevance|Results?|Selection|Settings?|Significance|Sources?|Subjects|Summary"
    "|Synthesis"
)
#: A section label at the start of a quote: "RESULTS:", "Main Outcomes and Measures:". Words that name a topic are none.
_SECTION_LABEL = re.compile(
    rf"^(?=[A-Z])(?i:(?:{_LABEL_WORDS}|and|data|key|main|primary|secondary|study|trial)\b[ ,/&]*)+:\s+"
)
#: The last word of a section label that PubMed has without a space before the text: "BackgroundThe", "METHODSWe",
#: "Materials and methodsIn". The label ends where the writing changes: after a label in capitals the text begins with
#: "We", "A " or a number, so "METHODOLOGY", "MEASUREMENTS" and the French "CONTEXTE" stay whole.
_GLUED_LABEL = re.compile(
    rf"\b(?:(?:{_LABEL_WORDS})(?=[^\W_a-z])|(?:{_LABEL_WORDS.upper()})(?=[^\W\d_a-z][a-z]|A\s|\d)"
    rf"|(?:{_LABEL_WORDS.lower()})(?=[^\W\d_a-z]))"
)
#: A label in capitals against more capitals: "METHODSCT scans", but also "METHODOLOGY". Which of the two it is cannot be
#: told, so the text stays whole; a quote may only begin there, and no quote begins with "OLOGY".
_LABEL_BEFORE_CAPITALS = re.compile(rf"\b(?:{_LABEL_WORDS.upper()})(?=[^\W\d_a-z](?![a-z]))(?!S\b)")
#: Stands in the source where a quote may begin but not end; a private character that normalization leaves alone.
_BEGIN = "\ue000"
_RAISED_POINT = re.compile(r"(?<=\d)[·•∙⋅](?=\d)")
#: A currency written against its amount: "ZAR13 548.72", "R12 500", "Rs25 000".
_CURRENCY = (
    r"(?<=\b(?:aud|brl|cad|chf|cny|czk|dkk|eur|gbp|hkd|huf|inr|jpy|krw|mxn|nok|nzd|pln|rub|sek|sgd|thb|twd|usd|zar))"
    r"|(?<=\brs)|(?<=\br)"
)
#: A number as a reader sees it: with its sign, its thousands ("900 000", "1,204") and its decimals ("0.12", "75,0").
#: A dash is a sign unless it stands between two numbers ("5 -10", "20 - 30", "(5%) -10") or in "+/-", also with a space
#: after it ("MD = - 0.24") or a currency ("-$62"). In "95% -0.57 to 0.17" the first number only names the interval.
#: The number of a name ("COVID-19 100 patients") begins no thousands, and a year after a comma is no decimal part.
_NUMBER = re.compile(
    r"(?:(?<![^\s(\[=<>:±~≈,;/$€£¥])(?<!\+/)"
    r"(?:(?<![\d%] )(?<![\d%][)\]] )|(?<=\b9[059]% )(?=- ?[\d.,]+%? to\b))- ?(?:[a-z]{0,3}[$€£¥] ?)?)?"
    rf"(?:(?:(?<![^\W\d_])(?<![^\W\d_]-)|{_CURRENCY})[1-9]\d{{0,2}}(?: \d{{3}})+(?!\d)"
    r"|\d{1,3}(?:,\d{3})+(?!\d)|\d+|(?<![\w)\]%.])(?=\.\d))"
    r"(?:\.\d+|,(?!(?:19|20)\d\d(?!\d))\d+(?!\d|\.\d))?"
)
#: What may stand around a quote; a point before a digit is a decimal point.
_AROUND = re.compile(r"^(?:[ ;,\"']|\.(?!\d))+|[ .;,\"']+$")
_ELLIPSIS = re.compile(r"\[(?:\.\.\.|…)\]|\((?:\.\.\.|…)\)|\.\.\.|…")
# Inline formatting PubMed keeps in titles and abstracts; never a bare "<" as in "p<0.05".
_INLINE_TAG = re.compile(r"</?(?:sub|sup|i|b|u|em|strong|sc|span|br)\b[^<>]*>", re.IGNORECASE)
# Where two numbers of the source run together in a copy without its scripts.
_SCRIPT_GAP = re.compile(r"(?<=\d)[\^ ](?=\d)")
#: Below this share of common words a passage is about something else.
_WORTH_SHOWING = 0.6
#: Fewer words in a row than this are common to unrelated texts.
_RUN_WORDS = 5
#: A letter or digit of a script that puts spaces between words; Chinese, Japanese, Thai and the like put none, and
#: Korean ties its particles to the word.
_WORD_CHARACTER = r"[^\W_\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7a3\uf900-\ufaff]"
#: A word or number as a reader sees it, with what a prefix, a decimal point or a superscript ties to it.
_WHOLE_WORD = re.compile(r"(?:\bnon(?:-? |-))?[^\W_]+(?:[-^,.'/][^\W_]+)*")
_THOUSANDS = re.compile(r"(?<=\d)[ ,  ](?=\d{3}\b)")


def _normalized(text: str, *, brackets: bool) -> str:
    plain = _GLUED_LABEL.sub(r"\g<0> ", _INLINE_TAG.sub("", mark_scripts(html.unescape(text))))
    folded = _RAISED_POINT.sub(".", unicodedata.normalize("NFKC", fold_scripts(plain, brackets=brackets)))
    return re.sub(r"\s+", " ", folded.translate(_DASHES).translate(_QUOTES).lower()).strip()


def normalize_text(text: str) -> str:
    """Case-, whitespace-, dash-, quote- and script-insensitive form used for verbatim matching."""
    return _normalized(text, brackets=True)


def _with_brackets(text: str) -> str:
    return _normalized(text, brackets=False)


def _cut_number(haystack: str, start: int, end: int) -> re.Match[str] | None:
    """The number of *haystack* that the passage from *start* to *end* cuts in two, if one."""
    ends_on_digit = haystack[end - 1].isdigit()
    for number in _NUMBER.finditer(haystack):
        if number.start() < start < number.end() or (ends_on_digit and number.start() < end < number.end()):
            return number
    return None


def _find_whole(fragment: str, haystack: str, position: int) -> re.Match[str] | None:
    """The first *fragment* from *position* on that does not begin or end inside a word or a number.

    "significant" is not in "nonsignificant" or "non-significant", nor "12" in "125", "0.12", "12,5", "12 500",
    "10^12" or "12mg".
    """
    before = after = ""
    if re.match(_WORD_CHARACTER, fragment):
        before = rf"(?<!{_WORD_CHARACTER})"
        before += r"(?<!\^)(?<!\d\.)" if fragment[0].isdigit() else r"(?<!\bnon-)(?<!\bnon- )(?<!\bnon )"
    if re.match(_WORD_CHARACTER, fragment[-1]):
        after = rf"(?!{_WORD_CHARACTER}|{_BEGIN})"
        after += r"(?!\^)(?!\(\d+\))(?!\.\d)" if fragment[-1].isdigit() else ""
    found = re.compile(before + re.escape(fragment) + after).finditer(haystack, position)
    return next((match for match in found if _cut_number(haystack, *match.span()) is None), None)


def _in_order(fragments: list[str], haystack: str) -> bool:
    position = 0
    for fragment in fragments:
        found = _find_whole(fragment, haystack, position)
        if found is None:
            return False
        position = found.end()
    return True


def _fragments(quote: str, normalize: Callable[[str], str]) -> list[str]:
    """The parts of *quote* between ellipses, normalized."""
    parts = _ELLIPSIS.split(_SECTION_LABEL.sub("", quote.strip()))
    # Normalize before stripping, so curly quotes around the quote are removed too.
    return list(filter(None, (_AROUND.sub("", normalize(part)) for part in parts)))


def quote_in_source(quote: str, source: str) -> bool:
    """Whether every ellipsis-separated fragment of ``quote`` appears verbatim, in order, in ``source``."""
    # A quote that starts or ends inside a bracket cannot be folded like its source, so brackets as written count too.
    for text in (source, _LABEL_BEFORE_CAPITALS.sub(rf"\g<0>{_BEGIN}", source)):
        for normalize in (normalize_text, _with_brackets):
            fragments = _fragments(quote, normalize)
            if fragments and _in_order(fragments, normalize(text)):
                return True
    return False


def cut_word(quote: str, source: str) -> tuple[str, str] | None:
    """``("significant", "nonsignificant")`` when a part of *quote*, which is not in *source*, is cut from a word there."""
    for normalize in (normalize_text, _with_brackets):
        haystack, position = normalize(source), 0
        for fragment in _fragments(quote, normalize):
            if whole := _find_whole(fragment, haystack, position):
                position = whole.end()
                continue
            start = haystack.find(fragment, position)
            if start < 0:
                break
            end = start + len(fragment)
            if number := _cut_number(haystack, start, end):
                return haystack[max(start, number.start()) : min(end, number.end())], number[0]
            for word in _WHOLE_WORD.finditer(haystack, max(0, haystack.rfind(" ", 0, max(0, start - 5)))):
                if word.start() < start < word.end() or word.start() < end < word.end():
                    return haystack[max(start, word.start()) : min(end, word.end())], word[0]
            break
    return None


def merged_number(quote: str, source: str) -> tuple[str, str] | None:
    """``("105", "10^5")`` when a quote differs from its source only by numbers that ran together."""

    def joined(text: str) -> str:
        return _SCRIPT_GAP.sub("", normalize_text(text))

    fragments = _fragments(quote, joined)
    if not fragments or not _in_order(fragments, joined(source)):
        return None
    text = " ".join(_fragments(quote, normalize_text))
    for written in re.findall(r"(?:\d+[\^ ])+\d+", normalize_text(source)):
        run_together = _SCRIPT_GAP.sub("", written)
        if re.search(rf"(?<!\d){run_together}(?!\d)", text):
            return run_together, written
    return None


def closest_passage(quote: str, source: str) -> tuple[str, float] | None:
    """The words of *source* most like *quote*, as printed there, and how alike they are (0 to 1).

    ``None`` when less than half of the quote is there: then no passage is worth showing.
    """
    words = source.split()
    wanted = [normalize_text(word) for word in _SECTION_LABEL.sub("", quote.strip()).split()]
    if not words or not wanted:
        return None
    blocks = [
        block
        for block in SequenceMatcher(
            None, [normalize_text(word) for word in words], wanted, autojunk=False
        ).get_matching_blocks()
        if block.size
    ]
    if not blocks:
        return None
    # Words of the quote that recur elsewhere in the text must not stretch the passage: it is laid around the longest run.
    longest = max(blocks, key=lambda block: block.size)
    slack = max(3, len(wanted) // 4)
    start = max(0, longest.a - longest.b - slack)
    end = min(len(words), longest.a + len(wanted) - longest.b + slack)
    near = SequenceMatcher(None, [normalize_text(word) for word in words[start:end]], wanted, autojunk=False)
    matched = [block for block in near.get_matching_blocks() if block.size]
    first, last = matched[0], matched[-1]
    passage = words[start + max(0, first.a - first.b) : start + last.a + last.size + len(wanted) - last.b - last.size]
    alike = SequenceMatcher(None, [normalize_text(word) for word in passage], wanted, autojunk=False).ratio()
    return (" ".join(passage), alike) if alike >= _WORTH_SHOWING else None


def quote_pieces(quote: str) -> list[str]:
    """The parts of *quote* around its ellipses, as written."""
    return [piece.strip() for piece in _ELLIPSIS.split(quote) if normalize_text(piece).strip(" .;,\"'")]


def shared_runs(quote: str, source: str) -> tuple[list[str], list[str]]:
    """The parts of *quote* that *source* has word for word at any place, and the words of the quote around them.

    Both are in the order of the quote, and empty when no run of at least five words is in both.
    """

    def compared(words: list[str]) -> list[str]:
        return [normalize_text(word).strip(" .;:,\"'()") for word in words]

    words, there = _SECTION_LABEL.sub("", quote.strip()).split(), source.split()
    matcher = SequenceMatcher(None, compared(there), compared(words), autojunk=False)
    present: list[str] = []
    between: list[str] = []

    def divide(start: int, end: int) -> None:
        run = matcher.find_longest_match(0, len(there), start, end)
        if run.size < _RUN_WORDS:
            between.append(" ".join(words[start:end]))
            return
        divide(start, run.b)
        present.append(" ".join(there[run.a : run.a + run.size]))
        divide(run.b + run.size, end)

    divide(0, len(words))
    return (present, list(filter(None, between))) if present else ([], [])


def number_in_text(number: object, text: str) -> bool:
    """Whether a positive whole ``number`` appears in ``text`` as a whole number."""
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        return False
    joined = _THOUSANDS.sub("", normalize_text(text))
    return re.search(rf"(?<![\d.^]){number}(?![\d.^])", joined) is not None


__all__ = [
    "closest_passage",
    "cut_word",
    "merged_number",
    "normalize_text",
    "number_in_text",
    "quote_in_source",
    "quote_pieces",
    "shared_runs",
]
