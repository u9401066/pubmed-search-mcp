"""MathML formulas on one line, for abstracts and full text.

Without its markup a formula reads as something else: ``<mfrac>`` of 500 and
1092 as the number 5001092, ``x`` squared as ``x2``. So a fraction is written
``a/b``, a root ``sqrt(x)``, an exponent ``x^2`` and an index ``x_1``, and an
operand of more than one token is put in parentheses.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

#: Where the scripts of an element stand, after its base.
_SCRIPTS = {
    "msub": "_",
    "msup": "^",
    "msubsup": "_^",
    "munder": "_",
    "mover": "^",
    "munderover": "_^",
}
_SPACED = frozenset({"mmultiscripts", "mtable", "mtd", "mtr", "mlabeledtr"})
# Machine copies of the formula, and what is not displayed.
_SILENT = frozenset({"annotation", "annotation-xml", "mphantom"})
_ATOM_RE = re.compile(r"[-−+]?[\w.]+%?|\S?")
# A script or fraction whose last operand has no closing bracket: "x_1", "1/2".
_OPEN_END_RE = re.compile(r"[_^/][-−+]?[\w.]+%?$")
#: Children of a fraction or a root: numerator and denominator, base and degree.
_PAIR = 2
#: Deeper markup is not a formula from a publisher; it is left as it is.
_MAX_DEPTH = 100
# It stops at the next "<math", so that unclosed ones cost no second pass.
_FORMULA_RE = re.compile(
    r"<(?:[\w-]+:)?math(?:\s[^<>]*)?>(?:(?!<(?:[\w-]+:)?math[\s>]).)*?</(?:[\w-]+:)?math\s*>",
    re.DOTALL | re.IGNORECASE,
)


@dataclass(frozen=True)
class MathNode:
    """One MathML element: local tag name, its own text and its child elements."""

    tag: str
    text: str = ""
    children: Sequence[MathNode] = ()
    attributes: Mapping[str, str] = field(default_factory=dict)


def math_text(node: MathNode) -> str:
    """The formula on one line."""
    return " ".join(_render(node).split())


class _FormulaParser(HTMLParser):
    """Reads one formula from text in which entities may already be decoded."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._open = [MathNode("")]
        self._texts: list[list[str]] = [[]]
        self._children: list[list[MathNode]] = [[]]
        self._too_deep = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._too_deep = self._too_deep or len(self._open) > _MAX_DEPTH
        self._open.append(MathNode(tag.rpartition(":")[2], attributes={name: value or "" for name, value in attrs}))
        self._texts.append([])
        self._children.append([])

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self._close()

    def handle_endtag(self, tag: str) -> None:
        name = tag.rpartition(":")[2]
        if any(node.tag == name for node in self._open[1:]):
            while self._close() != name:
                pass

    def handle_data(self, data: str) -> None:
        self._texts[-1].append(data)

    def _close(self) -> str:
        node, text, children = self._open.pop(), "".join(self._texts.pop()), self._children.pop()
        self._children[-1].append(MathNode(node.tag, text, children, node.attributes))
        return node.tag

    def formula(self) -> str:
        return "" if self._too_deep else math_text(MathNode("", children=self._children[0]))


def _formula(markup: str) -> str:
    parser = _FormulaParser()
    parser.feed(markup)
    parser.close()
    return parser.formula()


def plain_formulas(text: str, *, written: Callable[[str], str] = str) -> str:
    """*text* with every ``<math>`` element replaced by its formula, passed through *written*.

    A number beside a formula stays apart from it: "3" before "10^6" is not "310^6".
    """

    def replacement(match: re.Match[str]) -> str:
        formula = _formula(match[0])
        if not formula:
            return match[0]
        before = " " if text[: match.start()][-1:].isdigit() and formula[:1].isdigit() else ""
        after = " " if _OPEN_END_RE.search(formula) and text[match.end() :][:1].isdigit() else ""
        return f"{before}{written(formula)}{after}"

    return _FORMULA_RE.sub(replacement, text)


def _render(node: MathNode) -> str:
    tag, children = node.tag, node.children
    if tag in _SILENT:
        return ""
    if tag == "mspace":
        return " "
    if tag == "mtext":
        return f" {node.text} "
    if tag == "mfrac" and len(children) == _PAIR:
        if re.match(r"\s*0(?:\D|$)", node.attributes.get("linethickness", "")):
            # Stacked without a bar, as in a binomial coefficient: no division.
            return f" {math_text(children[0])} ; {math_text(children[1])} "
        return f" {_operand(children[0])}/{_operand(children[1])} "
    if tag == "msqrt":
        return f"sqrt({_joined(children).strip()})"
    if tag == "mroot" and len(children) == _PAIR:
        return f"root({math_text(children[0])}, {math_text(children[1])})"
    if tag in _SCRIPTS and len(children) == len(_SCRIPTS[tag]) + 1:
        return _operand(children[0]) + "".join(map(_script, _SCRIPTS[tag], children[1:]))
    if tag == "mfenced":
        separator = (node.attributes.get("separators", ",").strip() or " ")[0]
        content = separator.join(map(math_text, children))
        return node.attributes.get("open", "(") + content + node.attributes.get("close", ")")
    if tag in _SPACED:
        return " " + " ".join(map(_render, children)) + " "
    return node.text.strip() + _joined(children)


def _joined(children: Sequence[MathNode]) -> str:
    text = ""
    for child in children:
        piece = _render(child)
        # "x_1" before "2", or "3" before "10^6", must not read as one number.
        runs_on = re.match(r"[\w(]", piece) and _OPEN_END_RE.search(text)
        two_numbers = text[-1:].isdigit() and re.match(r"\d.*[_^]", piece)
        text += f" {piece}" if runs_on or two_numbers else piece
    return text


def _operand(node: MathNode) -> str:
    text = math_text(node)
    alone = _ATOM_RE.fullmatch(text) and _token_count(node) <= 1
    return text if alone or _bracketed(text) else f"({text})"


def _token_count(node: MathNode) -> int:
    """Names and numbers in *node*; the sign or percent mark of one is no token of its own."""
    if node.tag in _SILENT:
        return 0
    return (node.text.strip() not in {"", "-", "−", "+", "%"}) + sum(map(_token_count, node.children))


def _script(mark: str, node: MathNode) -> str:
    text = _operand(node)
    # A prime, degree sign, star or bar is written beside its base.
    return text if not text or (mark == "^" and not re.search(r"\w", text)) else mark + text


def _bracketed(text: str) -> bool:
    """Whether one pair of parentheses encloses all of *text*."""
    if not (text.startswith("(") and text.endswith(")")):
        return False
    depth = 0
    for character in text[:-1]:
        depth += {"(": 1, ")": -1}.get(character, 0)
        if depth == 0:
            return False
    return True


__all__ = ["MathNode", "math_text", "plain_formulas"]
