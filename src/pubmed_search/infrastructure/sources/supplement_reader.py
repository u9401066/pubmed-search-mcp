"""Reads the text and the tables of a supplementary file: Word, Excel, or plain text with or without columns.

Design:
    Runs in the process of ``limited_process.py``, because the file can come from anybody. An Office file is a ZIP
    of XML parts: only the parts named here are read, never written anywhere, after their number and unpacked size
    are checked. No part may declare a document type, so there are no entities to expand.

    :func:`read` gives the file as a list of parts in its order. A part is ``{"heading": [...], "text": ...}``, or
    a table with ``"rows"``: of Word each row as its cells ``[text, columns, rows, is_heading, indentation]``, for
    ``table_text.py`` to expand, and of a sheet the texts alone. What a reader of the file sees counts: inserted
    text is in it, deleted and hidden text is not.

    A cell of a sheet has its stored value, not the rounded one that is shown: 12.3456 shown as 12.3 is 12.3456.
    Percentages, dates and times are written as such. Where a cell covers several rows, its text is in each of
    them, and beside it :data:`COVERED` stands in the other columns that it covers.
"""

from __future__ import annotations

import csv
import io
import posixpath
import re
import unicodedata
import zipfile
from bisect import bisect_left
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from itertools import takewhile
from typing import IO, TYPE_CHECKING, Any
from xml.etree.ElementTree import iterparse
from xml.parsers import expat

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence
    from xml.etree.ElementTree import Element

#: What :func:`read` returns beside 0: the file is no such file or is damaged, or it holds too much.
UNREADABLE = 4
TOO_LARGE = 5

#: The same mark as COVERED_COLUMN in explain.py, which this program does not import.
COVERED = "\u2190"
_MAX_MEMBERS = 10_000
_MAX_UNPACKED = 400_000_000
_MAX_CELLS = 3_000_000
_MAX_CHARS = 60_000_000
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


class _TooLargeError(Exception):
    pass


class _Budget:
    """What may still be read; a cell counts even when it is empty."""

    def __init__(self) -> None:
        self.cells = _MAX_CELLS
        self.chars = _MAX_CHARS

    def take(self, chars: int, cells: int = 0) -> None:
        self.cells -= cells
        self.chars -= chars
        if self.cells < 0 or self.chars < 0:
            raise _TooLargeError


def read(data: bytes, kind: str) -> tuple[int, object, str]:
    """The parts of the file as ``{"parts": [...], "notes": [...]}``; *kind* is ``docx``, ``xlsx``, ``csv``
    or ``txt``, which has columns only where it has tabs.

    With a status other than 0 the fact is a reason in words, or ``None``.
    """
    try:
        if kind in {"csv", "txt"}:
            return 0, {"parts": _plain(data, "\t" if kind == "txt" else "\t,;|", _Budget()), "notes": []}, ""
        if data.startswith(_OLE_MAGIC):
            return UNREADABLE, "it is encrypted, or of an older Office format", ""
        package = _Package(data)
        parts, notes = (_document if kind == "docx" else _workbook)(package, _Budget())
    except (_TooLargeError, MemoryError):
        return TOO_LARGE, None, ""
    except Exception:
        return UNREADABLE, None, ""
    return 0, {"parts": parts, "notes": notes}, ""


# ----------------------------------------------------------------------------------------------------------------------
# The ZIP and its XML
# ----------------------------------------------------------------------------------------------------------------------


@lru_cache(maxsize=4096)
def _name(tag: str) -> str:
    """The name without its namespace: Office writes the same names in one of two."""
    return tag.rpartition("}")[2]


def _get(element: Element, name: str) -> str | None:
    """An attribute by its name; one with a prefix (``r:id``) goes before one without."""
    found = None
    for key, value in element.attrib.items():
        if _name(key) == name:
            if key != name:
                return value
            found = value
    return found


def _child(element: Element | None, *names: str) -> Element | None:
    """The element at the path *names* below *element*."""
    for name in names:
        element = next((child for child in element if _name(child.tag) == name), None) if element is not None else None
    return element


def _chosen(alternatives: Element) -> Iterable[Element]:
    """The first form of what a file holds in one for newer and one for older programs."""
    first = _child(alternatives, "Choice")
    chosen = first if first is not None and any(True for _ in first.iter()) else _child(alternatives, "Fallback")
    return chosen if chosen is not None else ()


def _is_on(element: Element | None) -> bool:
    """Whether a switch such as ``<w:vanish/>`` is there and not turned off."""
    return element is not None and (_get(element, "val") or "1").lower() not in {"0", "false", "off", "none"}


def _refuse_document_type(part: IO[bytes]) -> None:
    """Fail for a part that declares a document type, which can only stand before its first element.

    ``defusedxml`` would do the same, but parses in Python: a sheet of 7 MB took it 15 s instead of 2.
    """
    parser = expat.ParserCreate()
    has_begun = False

    def refuse(*_: object) -> None:
        raise ValueError("a document type")

    def begin(*_: object) -> None:
        nonlocal has_begun
        has_begun = True

    parser.StartDoctypeDeclHandler = refuse
    parser.StartElementHandler = begin
    while not has_begun:
        data = part.read(1024)
        # The parser may keep the beginning of a long part back until it is told that nothing follows.
        parser.Parse(data, not data)
        if not data:
            return


class _Package:
    def __init__(self, data: bytes) -> None:
        self._zip = zipfile.ZipFile(io.BytesIO(data))
        self._members = {info.filename.lstrip("/").lower(): info for info in self._zip.infolist()}
        if len(self._zip.infolist()) > _MAX_MEMBERS:
            raise _TooLargeError
        self._left = _MAX_UNPACKED

    def __contains__(self, name: str) -> bool:
        return name.lower() in self._members

    def count(self, pattern: str) -> int:
        return sum(1 for name in self._members if re.fullmatch(pattern, name))

    def elements(self, name: str) -> Iterator[Element]:
        """Every element of a part once it is complete, the outermost last."""
        info = self._members[name.lower()]
        self._left -= info.file_size
        if self._left < 0:
            raise _TooLargeError
        with self._zip.open(info) as part:
            _refuse_document_type(part)
        # No more than this size is unpacked, whatever the part holds.
        with self._zip.open(info) as part:
            for _, element in iterparse(part):  # noqa: S314  # nosec B314 - it declares no entities
                yield element

    def tree(self, name: str) -> Element | None:
        root = None
        if name in self:
            for element in self.elements(name):
                root = element
        return root

    def related(self, name: str) -> dict[str, tuple[str, str]]:
        """What a part refers to: the kind and the name of the other part, by the id used for it."""
        folder, _, file = name.rpartition("/")
        root = self.tree(posixpath.join(folder, "_rels", f"{file}.rels"))
        found = {}
        for link in root if root is not None else ():
            if _get(link, "TargetMode") != "External":
                target = posixpath.normpath(posixpath.join("/", folder, _get(link, "Target") or "")).lstrip("/")
                found[_get(link, "Id") or ""] = ((_get(link, "Type") or "").rpartition("/")[2], target)
        return found

    def main(self, usual: str) -> str:
        """The part that the package begins with."""
        links = self.related("").values()
        return next((target for kind, target in links if kind == "officeDocument" and target in self), usual)


# ----------------------------------------------------------------------------------------------------------------------
# Word
# ----------------------------------------------------------------------------------------------------------------------

#: What was deleted or moved away with tracked changes, and what is no text of the document.
_NOT_SHOWN = frozenset(
    {"del", "moveFrom", "delText", "instrText", "delInstrText", "pPr", "rPr", "tblPr", "trPr", "tcPr", "rt", "sectPr"}
)
_SYMBOL = dict(
    zip(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
        "\"$'-@^~\xa1\xa2\xa3\xa5\xb0\xb1\xb2\xb3\xb4\xb5\xb6\xb7\xb8\xb9\xba\xbb\xbc\xc5\xc6\xc7\xc8\xc9\xca\xcb\xcc\xcd\xce\xcf"
        "\xd1\xd2\xd3\xd4\xd5\xd6\xd7\xd8\xd9\xda\xe0\xe5\xf2\xab\xac\xad\xae\xaf\xa5\x5c",
        "αβχδεφγηιϕκλμνοπθρστυϖωξψζΑΒΧΔΕΦΓΗΙϑΚΛΜΝΟΠΘΡΣΤΥςΩΞΨΖ∀∃∍−≅⊥∼ϒ′≤∞°±″≥×∝∂•÷≠≡≈…⊕∅∩∪⊃⊇⊄⊂⊆∈∉∇®©™∏√⋅¬∧∨◊∑∫↔←↑→↓∞∴",
        strict=True,
    )
)
_WINGDINGS = {"\xfc": "✓", "\xfb": "✗", "\xfe": "☑", "\xfd": "☒", "\xa8": "☐", "\x6f": "☐", "\xa7": "•", "\x6c": "●"}
_WINGDINGS |= {"\xe0": "→", "\xdf": "←", "\xe8": "→", "\xd8": "➢", "\x76": "❖"}
#: A raised number, or the letter of a note: neither may run into the word or number before it.
_RAISED_RE = re.compile(r"(\s*)([+\-\u2212\u2013]?\d+(?:(?:[.,\u2013-]|, )\d+)*|[a-z](?:, ?[a-z])*)(\s*)")
_HEADING_STYLE_RE = re.compile(r"(?:heading|überschrift|titre|título|标题|見出し) ?([1-9])", re.IGNORECASE)
_LAST_LEVEL = 9
#: What is longer is a paragraph that was given the style of a heading.
_LONGEST_HEADING = 300
#: A tab or the indentation of a paragraph, in twentieths of a point, that are a quarter of an em.
_QUARTER_EM = 55


#: The parts of a formula that mean something by their place on the page.
_FORMULA_PARTS = frozenset(
    "f rad d acc bar m eqArr func limLow limUpp sSup sSub sSubSup sPre nary".split()  # noqa: SIM905
)
#: Letters of a formula that have codes of their own for their slant or weight.
_MATH_LETTER_RE = re.compile("[\U0001d400-\U0001d7ff\u210e]")
#: What stands over a letter, and its name over more than one.
_ACCENTS = {
    "\u0302": "hat",
    "\u0303": "tilde",
    "\u0304": "bar",
    "\u0305": "bar",
    "\u0307": "dot",
    "\u0308": "ddot",
    "\u20d7": "vec",
    "\u0332": "underline",
}
#: Signs that no XML holds, for what gets a bracket or a space only by what stands beside it.
_FRACTION_START, _FRACTION_END, _SCRIPT_END = "\x01\x02\x03"
_FRACTION_RE = re.compile("\x01([^\x01\x02]*)\x02")
_BEFORE_RE = re.compile(r"(?:[\w)\]\x02\x03]|\d\s+)\Z")
_BEHIND_RE = re.compile(r"[\w(\[{\u221a\u2211\u220f\u222b\x01]")
_ONE_FACTOR_RE = re.compile(r"\d+(?:\.\d+)?|.[\u0300-\u036f\u20d7]?", re.DOTALL)


def _is_one_factor(text: str) -> bool:
    """Whether nothing beside *text* can be taken to belong to only a part of it."""
    if _ONE_FACTOR_RE.fullmatch(text):
        return True
    inside = text.removeprefix("\u221a")
    depth = 0
    for place, char in enumerate(inside):
        depth += (char == "(") - (char == ")")
        if not depth:
            return inside.startswith("(") and place == len(inside) - 1
    return False


def _grouped(text: str) -> str:
    return text if not text or _is_one_factor(text) else f"({text})"


def _scripts(below: str, above: str) -> str:
    """What stands lowered and raised at a letter; a word there needs no brackets: ``V_max``."""
    written = [
        mark + (text if text.isalpha() else _grouped(text)) for mark, text in (("_", below), ("^", above)) if text
    ]
    return "".join(written)


def _fraction(match: re.Match[str]) -> str:
    """A fraction, in brackets where something else would run into it: 2(1/3), (1/2)x."""
    beside = _BEFORE_RE.search(match.string[: match.start()]) or _BEHIND_RE.match(match.string, match.end())
    return f"({match[1]})" if beside else match[1]


class _Paragraph:
    """The text of a paragraph while it is put together, and what stands in it but not within its text."""

    def __init__(self) -> None:
        self.pieces: list[str] = []
        self.boxes: list[Element] = []


class _Word:
    def __init__(self, package: _Package, name: str, budget: _Budget) -> None:
        self._package = package
        self._links = package.related(name)
        self._budget = budget
        self._notes: dict[tuple[str, str], int] = {}
        self._styles = self._heading_styles()

    def _part(self, kind: str) -> str:
        return next((target for its_kind, target in self._links.values() if its_kind == kind), "")

    def _heading_styles(self) -> dict[str, int]:
        """The level of each paragraph style that is a heading, 0 for the first."""
        root = self._package.tree(self._part("styles"))
        named: dict[str, tuple[str, int | None]] = {}
        for style in root if root is not None else ():
            if _name(style.tag) == "style":
                name, above = _child(style, "name"), _child(style, "basedOn")
                level = self._outline_level(_child(style, "pPr"))
                match = _HEADING_STYLE_RE.fullmatch((_get(name, "val") or "") if name is not None else "")
                level = int(match[1]) - 1 if level is None and match else level
                named[_get(style, "styleId") or ""] = ((_get(above, "val") or "") if above is not None else "", level)
        levels = {}
        for style_id in named:
            at, seen = style_id, set()
            while at in named and at not in seen and named[at][1] is None:
                seen.add(at)
                at = named[at][0]
            level = named[at][1] if at in named else None
            if level is not None and level < _LAST_LEVEL:
                levels[style_id] = level
        return levels

    @staticmethod
    def _outline_level(properties: Element | None) -> int | None:
        level = _child(properties, "outlineLvl")
        return int(_get(level, "val") or _LAST_LEVEL) if level is not None else None

    def _level(self, paragraph: Element) -> int | None:
        """Which heading a paragraph is, ``None`` for text."""
        own = self._outline_level(_child(paragraph, "pPr"))
        if own is not None:
            return own if own < _LAST_LEVEL else None
        style = _child(paragraph, "pPr", "pStyle")
        return self._styles.get(_get(style, "val") or "") if style is not None else None

    def parts(self, body: Element) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        headings: list[tuple[int, str]] = []
        lines: list[str] = []
        is_bare = False

        def finish(level: int = 0) -> None:
            """End a part before the next one, which has a heading of this *level*."""
            nonlocal is_bare
            above = [text for _, text in headings]
            if is_bare and not lines and level <= headings[-1][0]:
                # Nothing stands below it: often the title of a picture.
                found.append({"heading": above[:-1], "text": above[-1]})
            elif lines:
                found.append({"heading": above, "text": "\n\n".join(lines)})
            lines.clear()
            is_bare = False

        for level, text, rows in self._blocks(body):
            if rows is not None:
                is_bare = False
                finish()
                if rows:
                    found.append({"heading": [text for _, text in headings], "text": "", "rows": rows})
            elif level is None or len(text) > _LONGEST_HEADING:
                lines.append(text)
            else:
                finish(level)
                while headings and headings[-1][0] >= level:
                    headings.pop()
                headings.append((level, " ".join(text.split())))
                is_bare = True
        finish()
        return found

    def text_box(self, box: Element) -> str:
        """The paragraphs of a text box in a part that is no document."""
        return "\n".join(text for _, text, _ in self._blocks(box))

    def notes(self) -> list[str]:
        """The foot- and endnotes that the text refers to, in this order, with their numbers."""
        trees = {kind: self._package.tree(self._part(f"{kind}s")) for kind in ("footnote", "endnote")}
        texts = {
            (kind, _get(note, "id") or ""): self._cell_text(note)
            for kind, root in trees.items()
            for note in (root if root is not None else ())
        }
        return [
            f"[{kind} {number}] {texts[kind, note_id]}"
            for (kind, note_id), number in list(self._notes.items())
            if texts.get((kind, note_id))
        ]

    def edges(self) -> list[str]:
        """The headers and footers, each text once."""
        found = {}
        for kind, name in self._links.values():
            if kind in {"header", "footer"} and (root := self._package.tree(name)) is not None:
                text = self._cell_text(root)
                if re.search(r"[^\W\d_]", re.sub(r"\b(?:page|of)\b", "", text, flags=re.IGNORECASE)):
                    found[text] = f"{kind.capitalize()}: {text}"
        return list(found.values())

    def _blocks(self, holder: Element) -> Iterator[tuple[int | None, str, list[Any] | None]]:
        """The paragraphs as heading level and text, and the tables as rows, with those of text boxes behind."""
        joined = _Paragraph()
        for block in self._children(holder):
            kind = _name(block.tag)
            if kind == "tbl":
                yield None, "", self._table(block)
            elif kind == "p":
                self._add(block, joined, raised=False)
                if (
                    _child(block, "pPr", "rPr", "del") is not None
                    or _child(block, "pPr", "rPr", "moveFrom") is not None
                ):
                    continue  # Its end was deleted, so the next paragraph goes on with this one.
                text = "".join(joined.pieces).strip()
                self._budget.take(len(text))
                if text:
                    yield self._level(block), text, None
                boxes, joined = joined.boxes, _Paragraph()
                for box in boxes:
                    for level, text, rows in self._blocks(box):
                        yield (None, text, rows) if level is not None else (level, text, rows)
        if text := "".join(joined.pieces).strip():
            yield None, text, None

    def _children(self, holder: Element) -> Iterator[Element]:
        """The paragraphs, tables, rows or cells of *holder*, also those within the wrappers that Word sets around them."""
        for child in holder:
            kind = _name(child.tag)
            if kind in {"p", "tbl", "tr", "tc"}:
                yield child
            elif kind in {"sdt", "sdtContent", "ins", "moveTo", "customXml", "smartTag", "AlternateContent", "Choice"}:
                yield from self._children(child)

    def _add(self, holder: Iterable[Element], to: _Paragraph, *, raised: bool) -> None:
        """Add the text of the elements in *holder* and everything within them."""
        for child in holder:
            kind = _name(child.tag)
            if kind in _NOT_SHOWN:
                continue
            if kind == "r":
                self._add_run(child, to)
            elif kind == "t":
                self._add_text(child.text or "", to, raised=raised)
            elif kind in {"tab", "br", "cr", "ptab"}:
                is_break = kind in {"br", "cr"} and _get(child, "type") not in {"page", "column"}
                to.pieces.append("\n" if is_break else " ")
            elif kind == "sym":
                to.pieces.append(_symbol(chr(int(_get(child, "char") or "0", 16)), _get(child, "font") or ""))
            elif kind == "noBreakHyphen":
                to.pieces.append("-")
            elif kind in {"footnoteReference", "endnoteReference"}:
                self._add_note(kind.removesuffix("Reference"), child, to)
            elif kind == "txbxContent":
                to.boxes.append(child)
            elif kind == "AlternateContent":
                self._add(_chosen(child), to, raised=raised)
            elif kind == "oMathPara":
                to.pieces += ["\n", "\n".join(self._formula(child, "oMath")), "\n"]
            elif kind == "oMath":
                to.pieces.append(self._formula_text(child))
            elif kind in _FORMULA_PARTS and child.tag.partition("}")[0].endswith("/math"):
                to.pieces.append(self._formula_part(kind, child))
            else:
                self._add(child, to, raised=raised)

    def _add_run(self, run: Element, to: _Paragraph) -> None:
        properties = _child(run, "rPr")
        if _is_on(_child(properties, "vanish")):
            return
        position, fonts = _child(properties, "vertAlign"), _child(properties, "rFonts")
        raised = position is not None and _get(position, "val") == "superscript"
        font = (_get(fonts, "ascii") or "") if fonts is not None else ""
        for child in run:
            inner = _Paragraph()
            self._add((child,), inner, raised=raised)
            text = "".join(inner.pieces)
            in_font = font.startswith(("Symbol", "Wingdings")) and _name(child.tag) != "sym"
            if in_font or re.search("[\uf020-\uf0ff]", text):
                text = "".join(_symbol(char, font) for char in text)
            to.pieces.append(text)
            to.boxes += inner.boxes

    @staticmethod
    def _add_text(text: str, to: _Paragraph, *, raised: bool) -> None:
        text = text.replace("\u00ad", "")
        to.pieces.append(_raised(text) if raised else text)

    def _add_note(self, kind: str, reference: Element, to: _Paragraph) -> None:
        number = len([key for key in self._notes if key[0] == kind]) + 1
        number = self._notes.setdefault((kind, _get(reference, "id") or ""), number)
        to.pieces.append(f"[{kind} {number}]")

    def _formula(self, holder: Element, name: str) -> list[str]:
        """The text of each part *name* directly in *holder*."""
        return [self._formula_text(part) for part in holder if _name(part.tag) == name]

    def _formula_text(self, part: Element) -> str:
        """A formula or a part of one in a line, with the brackets that a line needs and the page does not."""
        inner = _Paragraph()
        self._add(part, inner, raised=False)
        text = _MATH_LETTER_RE.sub(lambda match: unicodedata.normalize("NFKC", match[0]), "".join(inner.pieces))
        text = _FRACTION_RE.sub(_fraction, text)
        return re.sub(rf"{_SCRIPT_END}(?=\w)", " ", text).replace(_SCRIPT_END, "").strip()

    def _formula_part(self, kind: str, element: Element) -> str:
        def text(name: str) -> str:
            return "".join(self._formula(element, name))

        def setting(name: str, default: str) -> str:
            found = _child(element, f"{kind}Pr", name)
            return default if found is None else _get(found, "val") or ""

        if kind == "f":
            if setting("type", "") == "noBar":
                return f"[{text('num')}; {text('den')}]"
            above, below = text("num"), text("den")
            above = above if re.fullmatch(r"[\w.]+", above) else _grouped(above)
            below = below if re.fullmatch(r"\w_\w", below) else _grouped(below)
            return f"{_FRACTION_START}{above}/{below}{_FRACTION_END}"
        if kind == "rad":
            degree, value = text("deg"), text("e")
            has_brackets = value.startswith("(") and _is_one_factor(value)
            return f"\u221a{f'[{degree}]' if degree else ''}{value if has_brackets else f'({value})'}"
        if kind == "d":
            inside = setting("sepChr", "|").join(self._formula(element, "e"))
            return f"{setting('begChr', '(')}{inside}{setting('endChr', ')')}"
        if kind in {"acc", "bar"}:
            mark = (
                setting("chr", "\u0302") if kind == "acc" else "\u0304" if setting("pos", "bot") == "top" else "\u0332"
            )
            value = text("e")
            name = _ACCENTS.get(mark)
            return f"{value}{mark}" if len(value) == 1 or name is None else f"{name}({value})"
        if kind == "m":
            return f"[{'; '.join(', '.join(self._formula(row, 'e')) for row in element if _name(row.tag) == 'mr')}]"
        if kind == "eqArr":
            return "; ".join(self._formula(element, "e"))
        if kind in {"func", "limLow", "limUpp"}:
            base = text("fName" if kind == "func" else "e")
            if kind != "func":
                limits = _scripts(text("lim"), "") if kind == "limLow" else _scripts("", text("lim"))
                return f"{base}{limits}{_SCRIPT_END}"
            value = text("e")
            return f"{base}{'' if value.startswith('(') else ' '}{value}"
        scripts = _scripts(text("sub"), text("sup"))
        if kind == "nary":
            return f"{setting('chr', chr(0x222B))}{scripts} {text('e')}"
        if kind == "sPre":
            return f"({scripts}){text('e')}"
        base = text("e")
        if _child(element, "e", "f") is not None:
            base = _grouped(base)
        return f"{base}{scripts}{_SCRIPT_END}"

    def _cell_text(self, cell: Element) -> str:
        """All text within a cell in one line, that of a table in it too."""
        texts = []
        for _, text, rows in self._blocks(cell):
            texts += [text] if rows is None else [" ".join(filter(None, (cell[0] for cell in row))) for row in rows]
        return " ".join(" ".join(texts).split())

    def _table(self, table: Element) -> list[list[Any]]:
        """The rows of a table, a cell over several rows only in the first of them."""
        rows: list[list[Any]] = []
        begins: list[list[int]] = []
        above: dict[int, list[Any]] = {}
        for row in self._children(table):
            properties = _child(row, "trPr")
            if _name(row.tag) != "tr" or _child(properties, "del") is not None:
                continue
            is_heading = _is_on(_child(properties, "tblHeader"))
            skipped = _child(properties, "gridBefore")
            column = _number(_get(skipped, "val"), 0) if skipped is not None else 0
            cells: list[Any] = [["", column, 1, is_heading, 0]] if column else []
            starts = [0] * len(cells)
            now: dict[int, list[Any]] = {}
            for cell in self._children(row):
                if _name(cell.tag) != "tc":
                    continue
                about = _child(cell, "tcPr")
                span, side, merge = (_child(about, name) for name in ("gridSpan", "hMerge", "vMerge"))
                width = max(_number(_get(span, "val"), 1) if span is not None else 1, 1)
                self._budget.take(0, width)
                if merge is not None and _get(merge, "val") != "restart" and above.get(column, [0, 0])[1] == width:
                    now[column] = above[column]
                    now[column][2] += 1
                elif cells and side is not None and _get(side, "val") != "restart":
                    cells[-1][1] += width
                else:
                    text = "" if _child(about, "cellDel") is not None else self._cell_text(cell)
                    cells.append([text, width, 1, is_heading, self._indentation(cell) if text and not cells else 0])
                    starts.append(column)
                    if merge is not None:
                        now[column] = cells[-1]
                column += width
            above = now
            rows.append(cells)
            begins.append(starts)
        # Word divides a table wherever an edge of any cell is. Only where a cell begins is there a column.
        columns = sorted({start for starts in begins for start in starts})
        for cells, starts in zip(rows, begins, strict=True):
            for cell, start in zip(cells, starts, strict=True):
                cell[1] = bisect_left(columns, start + cell[1]) - bisect_left(columns, start)
        return rows

    @staticmethod
    def _indentation(cell: Element) -> float:
        """How far the text of a cell stands in, by the first spaces and the setting of its first paragraph."""
        first = _child(cell, "p")
        if first is None:
            return 0
        text = "".join(
            " " if _name(part.tag) == "tab" else part.text or ""
            for part in first.iter()
            if _name(part.tag) in {"t", "tab"}
        )
        spaces = len(list(takewhile(str.isspace, text)))
        setting = _child(first, "pPr", "ind")
        twips = 0.0
        if setting is not None:
            for names, sign in ((("left", "start"), 1), (("firstLine",), 1), (("hanging",), -1)):
                value = next((value for name in names if (value := _get(setting, name))), "0")
                twips += sign * float(value) if re.fullmatch(r"-?\d+(?:\.\d+)?", value) else 0
        return spaces + max(round(twips / _QUARTER_EM), 0)


def _raised(text: str) -> str:
    """Raised text with ``^`` where it could be taken for a part of what stands before it: 10^6, Age^a."""
    return _RAISED_RE.sub(r"\1^\2\3", text) if _RAISED_RE.fullmatch(text) else text


def _number(value: str | None, default: int) -> int:
    return int(value) if value and value.isdigit() and len(value) < 8 else default


def _symbol(char: str, font: str) -> str:
    """The character that a font for symbols shows in place of a letter; a replacement character for one not known."""
    code = ord(char)
    if font.startswith("Symbol") or (0xF020 <= code <= 0xF0FF and not font.startswith("Wingdings")):
        plain = chr(code - 0xF000) if code >= 0xF000 else char
        return _SYMBOL.get(plain, plain)
    if font.startswith("Wingdings"):
        plain = chr(code - 0xF000) if code >= 0xF000 else char
        return char if plain.isspace() else _WINGDINGS.get(plain, "\ufffd")
    return char


def _document(package: _Package, budget: _Budget) -> tuple[list[dict[str, Any]], list[str]]:
    name = package.main("word/document.xml")
    body = _child(package.tree(name), "body")
    if body is None:
        raise ValueError
    word = _Word(package, name, budget)
    parts = word.parts(body)
    for heading, lines in (("Notes", word.notes()), ("Headers and footers", word.edges())):
        if lines:
            parts.append({"heading": [heading], "text": "\n".join(lines)})
    return parts, _pictures(package, "word")


def _pictures(package: _Package, folder: str) -> list[str]:
    found = {
        "picture": package.count(rf"{folder}/media/[^/]+\.\w+"),
        "chart": package.count(rf"{folder}/charts/chart(?:ex)?\d*\.xml"),
        "diagram": package.count(rf"{folder}/diagrams/data\d*\.xml"),
    }
    named = [f"{count} {what}{'s' if count > 1 else ''}" for what, count in found.items() if count]
    return [f"{' and '.join(filter(None, (', '.join(named[:-1]), named[-1])))} not read"] if named else []


# ----------------------------------------------------------------------------------------------------------------------
# Excel
# ----------------------------------------------------------------------------------------------------------------------

_CELL_RE = re.compile(r"\$?([A-Z]{1,3})\$?(\d{1,7})", re.IGNORECASE)
_ESCAPE_RE = re.compile(r"_x([0-9A-Fa-f]{4})_")
#: What a number format holds beside its codes for date and time: quoted text, colours, conditions, padding.
_FORMAT_TEXT_RE = re.compile(r"\"[^\"]*\"|\\.|_.|\*.|\[(?!(?:h+|m+|s+)\])[^\]]*\]|general", re.IGNORECASE)
_TRUE = frozenset({"1", "true"})
#: So many hidden rows or columns are named, and the others counted.
_MOST_NAMED = 10
_BUILT_IN = {9: "0%", 10: "0.00%", **dict.fromkeys((14, 15, 16, 17), "y-m-d"), **dict.fromkeys((18, 19, 20, 21), "h:s")}
_BUILT_IN |= {22: "y-m-d h:s", 45: "h:s", 46: "[h]:s", 47: "h:s"}
_BUILT_IN |= dict.fromkeys((*range(27, 32), *range(34, 37), *range(50, 59)), "y-m-d")


def _place(reference: str) -> tuple[int, int] | None:
    """Row and column, from 1, of ``B12``."""
    match = _CELL_RE.fullmatch(reference)
    if not match:
        return None
    column = 0
    for letter in match[1].upper():
        column = column * 26 + ord(letter) - 64
    return int(match[2]), column


def _area(reference: str) -> tuple[int, int, int, int] | None:
    """The first row and column and the last ones of ``A1:C3``."""
    start, _, end = reference.partition(":")
    first, last = _place(start), _place(end or start)
    return (*first, *last) if first and last else None


def _rich_text(element: Element) -> str:
    """The text of a string without the pronunciation that East Asian names carry; a raised number has ``^``."""
    pieces = [element.text or ""] if _name(element.tag) == "t" else []
    for child in element:
        if _name(child.tag) == "t":
            pieces.append(child.text or "")
        elif _name(child.tag) == "r":
            text = "".join(part.text or "" for part in child if _name(part.tag) == "t")
            position = _child(child, "rPr", "vertAlign")
            raised = position is not None and _get(position, "val") == "superscript"
            pieces.append(_raised(text) if raised else text)
    return _ESCAPE_RE.sub(lambda match: chr(int(match[1], 16)), "".join(pieces))


class _Numbers:
    """How a stored number is written, by the format of its cell."""

    def __init__(self, styles: Element | None, *, since_1904: bool) -> None:
        self._start = datetime(1904, 1, 1) if since_1904 else datetime(1899, 12, 30)  # noqa: DTZ001 - has no zone
        self._since_1904 = since_1904
        codes = dict(_BUILT_IN)
        for entry in _child(styles, "numFmts") or ():
            codes[_number(_get(entry, "numFmtId"), 0)] = _get(entry, "formatCode") or ""
        kinds = {number: self._kind(code) for number, code in codes.items()}
        self._kinds = [kinds.get(_number(_get(entry, "numFmtId"), 0), "") for entry in _child(styles, "cellXfs") or ()]

    @staticmethod
    def _kind(code: str) -> str:
        """``%``, or which of ``date``, ``time`` and ``hours`` (more than a day) the format shows."""
        code = _FORMAT_TEXT_RE.sub("", code.partition(";")[0]).lower()
        if "%" in code:
            return "%"
        if "[" in code:
            return "hours"
        has_time, has_date = bool(re.search(r"[hs]", code)), bool(re.search(r"[yd]|mmm", code))
        return "datetime" if has_date and has_time else "date" if has_date else "time" if has_time else ""

    def text(self, value: str, style: str | None) -> str:
        number = float(value)
        index = _number(style, 0)
        kind = self._kinds[index] if index < len(self._kinds) else ""
        if number == int(number) and not kind and len(value) < 16 and value.lstrip("-").isdigit():
            return value
        plain = format(number, ".15g")
        if kind == "%":
            shifted = format((Decimal(plain) * 100).normalize(), "f")
            return f"{shifted}%"
        if not kind or number < 0 or number >= 2_958_466:
            return plain
        if kind == "hours":
            seconds = round(number * 86_400)
            return f"{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}"
        # Excel counts a 29 February 1900 that never was.
        days = number + 1 if number < 60 and not self._since_1904 else number
        moment = self._start + timedelta(seconds=round(days * 86_400))
        time = f"{moment:%H:%M}" + (f":{moment:%S}" if moment.second else "")
        if kind == "time" and number < 1:
            return time
        has_time = kind != "date" and (moment.hour or moment.minute or moment.second)
        return f"{moment:%Y-%m-%d}" + (f" {time}" if has_time else "")


def _workbook(package: _Package, budget: _Budget) -> tuple[list[dict[str, Any]], list[str]]:
    name = package.main("xl/workbook.xml")
    root, links = package.tree(name), package.related(name)
    if root is None:
        raise ValueError

    def part(kind: str) -> str:
        return next((target for its_kind, target in links.values() if its_kind == kind), "")

    strings: list[str] = []
    if part("sharedStrings") in package:
        for element in package.elements(part("sharedStrings")):
            if _name(element.tag) == "si":
                strings.append(_rich_text(element))
                budget.take(len(strings[-1]))
                element.clear()
    about = _child(root, "workbookPr")
    since_1904 = about is not None and _get(about, "date1904") in _TRUE
    numbers = _Numbers(package.tree(part("styles")), since_1904=since_1904)
    parts, notes = [], []
    unsaved = 0
    for sheet in _child(root, "sheets") or ():
        title = " ".join((_get(sheet, "name") or "").split()) or "Sheet"
        kind, target = links.get(_get(sheet, "id") or "", ("", ""))
        if kind != "worksheet" or target not in package:
            notes.append(f"sheet {title} not read: it is a {kind or 'missing part'}")
            continue
        if _get(sheet, "state") in {"hidden", "veryHidden"}:
            title += " (hidden sheet)"
        rows, headings, without_value, hidden = _sheet(package, target, strings, numbers, budget)
        unsaved += without_value
        if hidden:
            notes.append(f"sheet {title}: its {hidden} given too")
        parts.append({"heading": [title], "text": "", "rows": rows, "headings": headings})
        boxes = [text for text in _text_boxes(package, target, budget) if text]
        if boxes:
            parts.append({"heading": [title, "Text boxes"], "text": "\n\n".join(boxes)})
    if unsaved:
        notes.append(f"{unsaved} formula{'s' if unsaved > 1 else ''} without a saved result")
    return parts, notes + _pictures(package, "xl")


def _text_boxes(package: _Package, sheet: str, budget: _Budget) -> Iterator[str]:
    """The text of the boxes that are drawn over a sheet, where notes and formulas can stand."""

    def boxes(holder: Iterable[Element]) -> Iterator[Element]:
        for child in holder:
            if _name(child.tag) == "txBody":
                yield child
            else:
                yield from boxes(_chosen(child) if _name(child.tag) == "AlternateContent" else child)

    for kind, target in package.related(sheet).values():
        if kind == "drawing" and (root := package.tree(target)) is not None:
            yield from map(_Word(package, target, budget).text_box, boxes(root))


def _hidden(rows: Sequence[int], columns: Sequence[int]) -> str:
    """The hidden rows and columns as the subject of a sentence, empty when there are none."""
    named = []
    for what, places in (("row", rows), ("column", columns)):
        if places:
            shown = ", ".join(map(str if what == "row" else _letters, places[:_MOST_NAMED]))
            more = f" and {len(places) - _MOST_NAMED} more" if len(places) > _MOST_NAMED else ""
            named.append(f"hidden {what}{'s' if len(places) > 1 else ''} {shown}{more}")
    return f"{' and '.join(named)} {'are' if len(rows) + len(columns) > 1 else 'is'}" if named else ""


def _letters(column: int) -> str:
    """The name of a column, from 1: ``AB`` for 28."""
    name = ""
    while column:
        column, letter = divmod(column - 1, 26)
        name = chr(65 + letter) + name
    return name


def _sheet(
    package: _Package, name: str, strings: list[str], numbers: _Numbers, budget: _Budget
) -> tuple[list[list[str]], int, int, str]:
    """The rows of a sheet that hold anything, without the empty cells at the end of each.

    Then how many of the first are marked as headings, how many cells have no value, and what is hidden.
    """
    cells: dict[int, dict[int, str]] = {}
    merged: list[tuple[int, int, int, int]] = []
    marked: list[int] = []
    hidden_rows: list[int] = []
    hidden_columns: list[tuple[int, int]] = []
    unsaved = 0
    row = column = 0
    here: dict[int, str] = {}
    for element in package.elements(name):
        tag = _name(element.tag)
        if tag == "c":
            place = _place(_get(element, "r") or "")
            column = place[1] if place else column + 1
            text = _cell(element, strings, numbers)
            unsaved += text is None
            if text:
                here[column] = text
                budget.take(len(text))
            element.clear()
        elif tag == "row":
            row = _number(_get(element, "r"), row + 1)
            if here:
                cells[row] = here
                if _get(element, "hidden") in _TRUE:
                    hidden_rows.append(row)
            here, column = {}, 0
            element.clear()
        elif tag == "col" and _get(element, "hidden") in _TRUE:
            hidden_columns.append((_number(_get(element, "min"), 0), _number(_get(element, "max"), 0)))
        elif tag == "mergeCell" and (area := _area(_get(element, "ref") or "")):
            merged.append(area)
        elif tag == "autoFilter" and (area := _area(_get(element, "ref") or "")):
            marked.append(area[0])
        elif tag == "pane" and _get(element, "state") in {"frozen", "frozenSplit"}:
            marked.append(_number((_get(element, "ySplit") or "").partition(".")[0], 0))
    for kind, target in package.related(name).values():
        table = package.tree(target) if kind == "table" else None
        area = _area(_get(table, "ref") or "") if table is not None else None
        if table is not None and area and _get(table, "headerRowCount") != "0":
            marked.append(area[0])
    _spread(cells, merged, budget)
    if not cells:
        return [], 0, unsaved, ""
    first = min(min(row) for row in cells.values())
    rows = []
    for number in sorted(cells):
        filled = cells[number]
        width = max(filled) - first + 1
        budget.take(0, width)
        rows.append([filled.get(first + position, "") for position in range(width)])
    last_heading = max(marked, default=0)
    filled_columns = sorted({column for row in cells.values() for column in row}) if hidden_columns else ()
    hidden = _hidden(hidden_rows, [at for at in filled_columns if any(a <= at <= b for a, b in hidden_columns)])
    return rows, sum(number <= last_heading for number in cells), unsaved, hidden


def _cell(cell: Element, strings: list[str], numbers: _Numbers) -> str | None:
    """What a cell holds as text, ``None`` for a formula whose result was not saved."""
    kind = _get(cell, "t") or "n"
    if kind == "inlineStr":
        inline = _child(cell, "is")
        return _rich_text(inline).strip() if inline is not None else ""
    element = _child(cell, "v")
    value = (element.text or "") if element is not None else ""
    if not value:
        return None if kind != "str" and _child(cell, "f") is not None else ""
    if kind == "s":
        return strings[int(value)].strip()
    if kind == "b":
        return "TRUE" if value.strip() == "1" else "FALSE"
    if kind == "n":
        try:
            return numbers.text(value.strip(), _get(cell, "s"))
        except (ValueError, OverflowError):
            return value.strip()
    return _ESCAPE_RE.sub(lambda match: chr(int(match[1], 16)), value).strip()


def _spread(cells: dict[int, dict[int, str]], merged: list[tuple[int, int, int, int]], budget: _Budget) -> None:
    """Write the text of each merged cell into the rows that it covers, and the mark into its other columns.

    A text over the width of the table that stands alone in its row is written once. Rows and columns beyond the
    last one with a value are not part of the table.
    """
    last_row = max(cells, default=0)
    last_column = max(map(max, filter(None, cells.values())), default=0)
    for top, left, bottom, right in merged:
        text = cells.get(top, {}).get(left, "")
        if not text:
            continue
        covered = [row for row in range(top, min(bottom, last_row) + 1) if row in cells]
        beside = range(left + 1, min(right, last_column) + 1)
        alone = len(cells[top]) == 1 and bottom == top
        for row in covered:
            budget.take(len(text), 0 if alone else len(beside) + 1)
            cells[row].setdefault(left, text)
            for column in beside if not alone else ():
                cells[row].setdefault(column, COVERED)


# ----------------------------------------------------------------------------------------------------------------------
# Plain text
# ----------------------------------------------------------------------------------------------------------------------


def _decoded(data: bytes) -> str:
    for mark, encoding in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(mark):
            return data.decode(encoding, errors="replace")
    if b"\0" in data:
        raise ValueError
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


#: A comma that is neither that of a decimal number nor one within a text.
_SEPARATING_COMMA_RE = re.compile(r"(?<!\d),(?!\s)|,(?![\d\s])")


def _separated(text: str, marks: str, budget: _Budget) -> list[list[str]] | None:
    """The rows of a text whose lines have columns, ``None`` when none of the *marks* separates any."""
    csv.field_size_limit(10_000_000)
    sample = [line for line in text[:200_000].splitlines() if line.strip()][:200]
    separating_comma = _SEPARATING_COMMA_RE.search("\n".join(sample))
    best: tuple[int, int] = (0, 0)
    chosen = ""
    for mark in marks:
        widths = Counter(len(row) for row in csv.reader(sample, delimiter=mark) if row)
        width, lines = max(widths.items(), key=lambda item: (item[0] > 1, item[1], item[0]), default=(1, 0))
        # Decimal commas can be as many as the semicolons between the cells: "A;1,5;2,3".
        is_real_mark = mark == ";" and chosen == "," and lines == best[0] and not separating_comma
        if width > 1 and lines * 2 >= len(sample) and ((lines, width) > best or is_real_mark):
            best, chosen = (lines, width), mark
    if not chosen:
        return None
    # An inch sign must not swallow the lines up to the next one.
    unpaired = chosen == "\t" and text.count('"') % 2 == 1
    rows = []
    for row in csv.reader(
        io.StringIO(text, newline=""), delimiter=chosen, quoting=csv.QUOTE_NONE if unpaired else csv.QUOTE_MINIMAL
    ):
        cells = [" ".join(cell.split()) for cell in row]
        budget.take(sum(map(len, cells)), len(cells))
        if any(cells):
            rows.append(cells)
    return rows


def _plain(data: bytes, marks: str, budget: _Budget) -> list[dict[str, Any]]:
    text = _decoded(data)
    budget.take(len(text) // 2)
    rows = _separated(text, marks, budget)
    if rows:
        return [{"heading": [], "text": "", "rows": rows, "headings": 0}]
    return [{"heading": [], "text": text.strip()}] if text.strip() else []
