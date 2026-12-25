"""Shared JATS article parsing for PMC-family structured fulltext adapters.

Europe PMC ``fullTextXML`` and NCBI E-utilities ``efetch db=pmc`` both return
JATS. Each adapter owns its transport, but section, reference, figure and
license extraction is one implementation so the two routes cannot drift.

Only the main article is extracted. JATS nests decision letters, author
replies and other reviews as ``<sub-article>`` / ``<response>`` elements with
their own ``<body>``, figures and references; none of that is the article's
fulltext, so it never becomes a section, figure or reference here.

Europe PMC serves two JATS dialects. Newer records are converted: ``<back>``
matter is repeated as typed ``<sec>`` elements inside ``<body>``, figure files
sit in ``<alternatives>``, and reference identifiers are ``<ext-link>`` targets
instead of ``<pub-id>``. Both dialects parse to the same shape here.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from itertools import groupby
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

# TreeBuilder only assembles elements; parsing stays inside defusedxml.
from xml.etree.ElementTree import TreeBuilder

from defusedxml import ElementTree  # Security: prevent XML attacks

from pubmed_search.domain.services.mathml import MathNode, math_text
from pubmed_search.domain.value_objects.article_identifiers import (
    try_normalize_doi,
    try_normalize_pmcid,
    try_normalize_pmid,
)
from pubmed_search.infrastructure.sources.table_text import (
    TableCell,
    superscript_text,
    table_row_cells,
    table_row_lines,
)
from pubmed_search.shared.exceptions import ParseError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator
    from xml.etree.ElementTree import Element

logger = logging.getLogger(__name__)

_XML_DECLARATION_RE = re.compile(r"<\?xml[^>]*\?>")
_DOCTYPE_RE = re.compile(r"<!DOCTYPE[^>]*>")
_XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
_NESTED_ARTICLE_TAGS = frozenset({"sub-article", "response"})
_WHITESPACE_RE = re.compile(r"[ \t\r\n]+")
_BARE_DOI_RE = re.compile(r"10\.[0-9]{4,9}/\S+")
# What some citations print before the PMID they tag.
_NAMES_PMID_RE = re.compile(r"(?:PMID|PubMed(?:\s+ID)?|Medline)\W*$", re.IGNORECASE)

# Elements that start and end a line; everything else runs inline.
_BLOCK_TAGS = frozenset(
    {
        "attrib",
        "boxed-text",
        "caption",
        "def-list",
        "disp-formula-group",
        "disp-quote",
        "fig",
        "fig-group",
        "fn-group",
        "label",
        "license_ref",
        "list",
        "p",
        "preformat",
        "sec",
        "statement",
        "supplementary-material",
        "table-wrap",
        "table-wrap-foot",
        "title",
    }
)
_TABLE_ROW_PARENTS = frozenset({"table", "tbody", "tfoot", "thead"})
# Blocks whose label belongs on the same line as their text.
_LABELLED_BLOCK_TAGS = frozenset({"def-item", "disp-formula", "fn", "list-item"})
# Machine copies of a formula that is already rendered, and file identifiers.
_SILENT_TAGS = frozenset({"annotation", "annotation-xml", "object-id"})
_PERSON_TAGS = frozenset({"anonymous", "collab", "etal", "name", "string-name"})
_TITLE_TAGS = ("article-title", "chapter-title", "part-title", "data-title")

# Direct children of <body>, <sec> and <boxed-text> that carry article content.
# <fig> is reported by the figure list, and nested <sec>s are their own sections.
_SECTION_CONTENT_TAGS = frozenset(
    {
        "def-list",
        "disp-formula",
        "disp-formula-group",
        "disp-quote",
        "list",
        "p",
        "preformat",
        "statement",
        "supplementary-material",
        "table-wrap",
        "table-wrap-group",
    }
)
# Back matter that the converted Europe PMC dialect repeats inside <body>.
_BACK_MATTER_SEC_TYPES = frozenset(
    {
        "ack",
        "app",
        "app-group",
        "associated-data",
        "contrib-info",
        "fn-group",
        "glossary",
        "ref-list",
        "supplementary-materials",
    }
)
# Back matter that is text, with the heading of one that has none.
_BACK_MATTER_TITLES = {
    "ack": "Acknowledgements",
    "app": "Appendix",
    "app-group": "Appendix",
    "fn-group": "Footnotes",
    "glossary": "Abbreviations",
    "notes": "Notes",
    "sec": "Notes",
    "supplementary-materials": "Supplementary material",
}
# Short companions of the abstract; used only when no full abstract exists.
_SHORT_ABSTRACT_TYPES = frozenset(
    {
        "editor",
        "editor-summary",
        "executive-summary",
        "graphical",
        "key-points",
        "plain-language-summary",
        "precis",
        "summary",
        "synopsis",
        "teaser",
        "toc",
        "video",
    }
)


def _put_table_feet_last(root: Element) -> None:
    """Older JATS places ``tfoot`` before ``tbody``; a reader sees it below the data."""
    for table in root.iter("table"):
        for foot in table.findall("tfoot"):
            table.remove(foot)
            table.append(foot)


def parse_jats_article(
    xml_content: str,
    *,
    source: str,
    notice_pattern: re.Pattern[str] | None = None,
) -> dict[str, Any]:
    """Parse the main JATS article (optionally wrapped in a ``pmc-articleset``).

    Args:
        xml_content: Raw JATS XML.
        source: Provider label used only in the sanitized parse error.
        notice_pattern: Optional provider notice to look for in the main
            article only (its text and XML comments, never a nested
            ``<sub-article>``); the outcome is returned as ``notice_found``.

    Returns:
        Dict with ``title``, ``abstract``, body ``sections``, ``back_matter``
        in the same shape (when there is a body), ``references``,
        ``figures``, ``license`` (``None`` when the article declares none) and
        ``article_ids`` (the main article's declared ``pmid``/``pmcid``/``doi``),
        plus ``notice_found`` when ``notice_pattern`` is given.

    Raises:
        ParseError: The payload is not well-formed XML. The message never
            contains provider content.
    """
    try:
        cleaned = _DOCTYPE_RE.sub("", _XML_DECLARATION_RE.sub("", xml_content))
        # Comments are kept so provider notices written as comments can be
        # detected; element_text() never renders them.
        parser = ElementTree.XMLParser(target=TreeBuilder(insert_comments=True))
        parser.feed(cleaned)
        root = parser.close()
        _put_table_feet_last(root)

        # JATS may use a default namespace; preserve attribute namespaces
        # (notably xlink) while using local element names for extraction.
        for element in root.iter():
            if isinstance(element.tag, str):
                element.tag = element.tag.rsplit("}", 1)[-1]

        article = _main_article(root)
        front = article.find("front")
        front_scope = front if front is not None else article

        result: dict[str, Any] = {
            "title": "",
            "abstract": "",
            "sections": [],
            "references": [],
            "figures": [],
            "license": None,
        }

        title_elem = _first_in_main(front_scope, "article-title")
        if title_elem is not None:
            result["title"] = inline_text(title_elem)

        result["abstract"] = _parse_abstract(front_scope)

        body = article.find("body")
        if body is not None:
            floating = _floating_tables(article, body)
            unheaded = _content_blocks(body, floating)
            if unheaded:
                result["sections"].append(_section("Body", unheaded))
            for sec, path, sec_types in _iter_body_sections(body):
                section = _parse_section(sec, path, sec_types, floating)
                if section:
                    result["sections"].append(section)
            result["back_matter"] = _parse_back_matter(article, body, floating)
            if uncited := list(dict.fromkeys(floating.values())):
                result["sections"].append(_section("Tables", uncited))

        result["figures"] = _parse_figures(article)
        result["license"] = _parse_license(front_scope)
        result["article_ids"] = _parse_article_ids(front_scope)

        result["references"] = _parse_references(article)

        if notice_pattern is not None:
            result["notice_found"] = _main_article_mentions(article, notice_pattern)

        return result

    except Exception as exc:
        logger.warning("%s full-text XML parsing failed (%s)", source, type(exc).__name__)
        raise ParseError(
            f"{source} returned XML that could not be parsed",
            source=source,
        ) from exc


def element_text(elem: Element) -> str:
    """Readable text of an element: one line per block, table cells joined by `` | ``.

    Inline markup stays unspaced, comments are not text, and a formula offered
    in several notations is rendered once.
    """
    parts: list[str] = []
    _render(elem, parts)
    return _clean_lines(parts)


def inline_text(elem: Element) -> str:
    """:func:`element_text` on a single line, for titles, labels and captions."""
    return " ".join(element_text(elem).split("\n"))


def _clean_lines(parts: list[str]) -> str:
    lines = (_WHITESPACE_RE.sub(" ", line).strip() for line in "".join(parts).split("\n"))
    return "\n".join(line for line in lines if line)


def _render(elem: Element, parts: list[str]) -> None:
    """Append the element's text to ``parts``; a line break is always an explicit ``\\n``."""
    tag = elem.tag
    if not isinstance(tag, str) or tag in _SILENT_TAGS:
        # A comment or processing instruction; its tail belongs to the parent.
        return
    if tag == "break":
        parts.append(" ")
    elif tag == "sup" or (tag == "xref" and elem.find("sup") is not None):
        raised = ["["]  # Citations inside are already bracketed as a group.
        for child in elem if tag == "xref" else [elem]:
            _render_content(child, raised)
        is_reference = tag == "xref" or elem.find(".//xref") is not None
        parts.append(superscript_text("".join(raised)[1:], is_reference=is_reference))
    elif tag == "xref" and elem.get("ref-type") == "bibr" and not _in_bracket(parts):
        # A citation number some journals raise by style only, so nothing sets it off ("in 2020.2").
        cited: list[str] = []
        _render_content(elem, cited)
        number = "".join(cited)
        parts.append(f"[{number}]" if number.strip().isdecimal() else number)
    elif tag == "math":
        parts.append(math_text(_math_node(elem)))
    elif tag == "tex-math":
        parts.append(_tex_math_text(elem))
    elif tag == "alternatives":
        parts.append(_alternatives_text(elem))
    elif tag in _TABLE_ROW_PARENTS:
        for is_rows, children in groupby(elem, key=lambda child: child.tag == "tr"):
            if is_rows:
                parts.append("\n" + "\n".join(table_row_lines(_table_rows(elem, children))) + "\n")
            else:
                for child in children:
                    _render(child, parts)
    elif tag in _LABELLED_BLOCK_TAGS:
        parts.append(f"\n{_labelled_block_text(elem)}\n")
    elif tag in _BLOCK_TAGS:
        parts.append("\n")
        _render_content(elem, parts)
        parts.append("\n")
    else:
        if tag == "pub-id" and _ends_in_text(parts):
            # Identifiers often follow the page range without a space.
            parts.append(" ")
        if (
            tag == "pub-id"
            and elem.get("pub-id-type") == "pmid"
            and not _NAMES_PMID_RE.search("".join(parts[-12:])[-40:])
        ):
            parts.append("PMID ")
        _render_content(elem, parts)


def _in_bracket(parts: list[str]) -> bool:
    before = "".join(parts[-12:])
    return any(before.rfind(opening) > before.rfind(closing) for opening, closing in ("[]", "()"))


def _table_rows(group: Element, rows: Iterable[Element]) -> list[list[TableCell]]:
    """The cells of *rows*, which stand in the row group (or table) *group*."""
    in_head = group.tag == "thead"
    return [
        [
            TableCell(inline_text(cell), cell.get("colspan"), cell.get("rowspan"), in_head or cell.tag == "th")
            for cell in row
            if cell.tag in {"td", "th"}
        ]
        for row in rows
    ]


def _ends_in_text(parts: list[str]) -> bool:
    last = parts[-1][-1:] if parts else ""
    return last.isalnum() or last in {".", ",", ";"}


def _render_content(elem: Element, parts: list[str], *, skip: Element | None = None) -> None:
    if elem.tag == "etal" and not (elem.text or "").strip():
        parts.append("et al")
        return
    if elem.text:
        parts.append(_WHITESPACE_RE.sub(" ", elem.text))
    children = list(elem)
    for index, child in enumerate(children):
        if child is not skip:
            _render(child, parts)
        tail = _WHITESPACE_RE.sub(" ", child.tail or "")
        if not tail.strip() and index + 1 < len(children):
            # Citation fields may carry no punctuation or space between them.
            if child.tag in _PERSON_TAGS and children[index + 1].tag in _PERSON_TAGS:
                tail = ", "
            elif elem.tag in {"name", "string-name"}:
                tail = " "
        if tail:
            parts.append(tail)


def _labelled_block_text(elem: Element) -> str:
    label = elem.find("term" if elem.tag == "def-item" else "label")
    parts: list[str] = []
    _render_content(elem, parts, skip=label)
    text = _clean_lines(parts)
    marker = inline_text(label) if label is not None else ""
    if elem.tag == "disp-formula":
        return f"{text} ({marker.strip('()')})" if text and marker else text
    if elem.tag == "def-item":
        return f"{marker}: {text}" if marker else text
    if elem.tag == "list-item":
        marker = marker or "-"
    return f"{marker} {text}".strip() if text else ""


def _tex_math_text(elem: Element) -> str:
    """The formula itself, without the LaTeX document preamble publishers wrap around it."""
    source = "".join(_iter_text(elem))
    _, wrapped, document = source.partition("\\begin{document}")
    formula = (document if wrapped else source).partition("\\end{document}")[0]
    return _WHITESPACE_RE.sub(" ", formula).strip().strip("$").strip()


def _math_node(elem: Element) -> MathNode:
    children = [_math_node(child) for child in elem if isinstance(child.tag, str)]
    return MathNode(str(elem.tag), elem.text or "", children, elem.attrib)


def _alternatives_text(elem: Element) -> str:
    """Text of one representation; the others repeat the same content."""
    preference = {"tex-math": 0, "math": 1, "table": 2}
    candidates = [child for child in elem if isinstance(child.tag, str)]
    for child in sorted(candidates, key=lambda node: preference.get(node.tag, len(preference))):
        text = element_text(child)
        if text:
            return f"\n{text}\n" if child.tag == "table" else text
    return ""


def _iter_text(elem: Element, *, skip_nested: bool = False) -> Iterator[str]:
    if not isinstance(elem.tag, str):
        # A comment or processing instruction; its tail belongs to the parent.
        return
    if elem.text:
        yield elem.text
    for child in elem:
        if not (skip_nested and child.tag in _NESTED_ARTICLE_TAGS):
            yield from _iter_text(child, skip_nested=skip_nested)
        if child.tail:
            yield child.tail


def _main_article(root: Element) -> Element:
    """Return the outermost ``<article>`` (the root, or a ``pmc-articleset`` child)."""
    if root.tag == "article":
        return root
    article = root.find("article")
    if article is None:
        article = root.find(".//article")
    return article if article is not None else root


def _iter_main(element: Element) -> Iterator[Element]:
    """Walk one article in document order without entering nested articles."""
    stack = [element]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed([child for child in node if child.tag not in _NESTED_ARTICLE_TAGS]))


def _first_in_main(element: Element, tag: str) -> Element | None:
    return next((node for node in _iter_main(element) if node.tag == tag), None)


def _main_article_mentions(article: Element, pattern: re.Pattern[str]) -> bool:
    """Whether the main article's text or one of its comments matches ``pattern``."""
    if pattern.search("".join(_iter_text(article, skip_nested=True))):
        return True
    return any(pattern.search(node.text or "") for node in _iter_main(article) if not isinstance(node.tag, str))


def _parse_abstract(scope: Element) -> str:
    """The full abstract; a teaser or key-points block only when nothing else exists."""
    abstracts = [node for node in _iter_main(scope) if node.tag == "abstract"]
    if not abstracts:
        return ""

    def rank(node: Element) -> int:
        kind = (node.get("abstract-type") or "").strip().lower()
        return 0 if not kind else 2 if kind in _SHORT_ABSTRACT_TYPES else 1

    abstract = min(abstracts, key=rank)
    text = element_text(abstract)
    title = abstract.find("title")
    if title is not None and inline_text(title).lower() == "abstract":
        text = text.partition("\n")[2]
    return text


def _iter_body_sections(body: Element) -> Iterator[tuple[Element, tuple[str, ...], tuple[str, ...]]]:
    """Every ``<sec>`` in document order, without converted back matter.

    Each comes with the titles of the sections around it and with the declared
    section types from the outermost section down to its own.
    """
    stack: list[tuple[Element, tuple[str, ...], tuple[str, ...]]] = [(body, (), ())]
    while stack:
        node, path, sec_types = stack.pop()
        if node.tag == "sec":
            own_type = (node.get("sec-type") or "").strip()
            if own_type.lower() in _BACK_MATTER_SEC_TYPES:
                continue
            sec_types = (*sec_types, own_type) if own_type else sec_types
            yield node, path, sec_types
            title = _section_title(node)
            path = (*path, title) if title else path
        stack.extend((child, path, sec_types) for child in reversed(node))


@dataclass(frozen=True, slots=True, eq=False)
class _Block:
    """One paragraph, list or table of a section, with the tables its text contains."""

    text: str
    tables: tuple[dict[str, Any], ...] = ()


def _rows(table: Element) -> list[list[str]]:
    """The cell texts of every row, merged cells expanded."""
    rows: list[list[str]] = []
    for group in table.iter():
        if group.tag in _TABLE_ROW_PARENTS:
            for is_rows, children in groupby(group, key=lambda child: child.tag == "tr"):
                if is_rows:
                    rows += table_row_cells(_table_rows(group, children))
    return rows


def _table(wrap: Element) -> dict[str, Any]:
    """A table's text and rows, and the caption and heading rows that a continued part must repeat."""
    text = element_text(wrap)
    tables = list(wrap.iter("table"))
    cells = [row for table in tables for row in _rows(table)]
    if len(tables) != 1:
        return {"text": text, "header": "", "rows": cells}
    rows = element_text(tables[0])
    heading = tables[0].find("thead")
    headings = element_text(heading) if heading is not None else ""
    start = text.find(rows) if rows else -1
    header = text[: start + len(headings)].rstrip() if start >= 0 else ""
    return {"text": text, "header": header, "rows": cells}


def _content_blocks(container: Element, floating: dict[str, _Block]) -> list[_Block]:
    """Content placed directly under a section, in document order.

    A table kept in ``<floats-group>`` follows the first paragraph that cites
    it, as printed; it is then taken out of ``floating``.
    """
    blocks: list[_Block] = []
    for child in container:
        if child.tag == "boxed-text":
            blocks.extend(_content_blocks(child, floating))
        elif child.tag in _SECTION_CONTENT_TAGS or (
            (container.tag == "boxed-text" and child.tag in {"label", "caption", "title"})
            or (container.tag == "fn-group" and child.tag == "fn")
        ):
            blocks.append(_Block(element_text(child), tuple(map(_table, child.iter("table-wrap")))))
            for xref in child.iter("xref"):
                for cited in (xref.get("rid") or "").split():
                    table = floating.get(cited)
                    if table is not None:
                        blocks.append(table)
                        for key in [key for key, value in floating.items() if value is table]:
                            del floating[key]
    return [block for block in blocks if block.text]


def _floating_tables(article: Element, body: Element) -> dict[str, _Block]:
    """Tables kept in ``<floats-group>``, by every id a citation may use."""
    floats = article.find("floats-group")
    if floats is None:
        return {}
    in_body = {node.get("id") for node in body.iter("table-wrap")}
    tables: dict[str, _Block] = {}
    for position, node in enumerate(floats):
        if node.tag not in {"table-wrap", "table-wrap-group"} or (node.get("id") or "") in in_body:
            continue
        text = element_text(node)
        if text:
            block = _Block(text, tuple(map(_table, node.iter("table-wrap"))))
            ids = [value for inner in node.iter() if inner.tag == "table-wrap" and (value := inner.get("id"))]
            tables.update(dict.fromkeys([node.get("id") or f"#{position}", *ids], block))
    return tables


def _section_title(sec: Element) -> str:
    title = sec.find("title")
    return inline_text(title) if title is not None else ""


def _parse_section(
    sec: Element, path: tuple[str, ...], sec_types: tuple[str, ...], floating: dict[str, _Block]
) -> dict[str, Any] | None:
    title = _section_title(sec)
    blocks = _content_blocks(sec, floating)
    if not title and not blocks:
        return None
    return _section(title, blocks, path=path, sec_types=sec_types)


def _parse_back_matter(article: Element, body: Element, floating: dict[str, _Block]) -> list[dict[str, Any]]:
    """Declarations, acknowledgements, footnotes and appendices that carry text."""
    back = article.find("back")
    copies = (sec for sec in body.iter("sec") if (sec.get("sec-type") or "").strip().lower() in _BACK_MATTER_TITLES)
    stack: list[tuple[Element, tuple[str, ...]]] = [
        (node, ()) for node in reversed([*(back if back is not None else ()), *copies])
    ]
    sections: dict[str, dict[str, Any]] = {}
    while stack:
        node, path = stack.pop()
        if node.tag not in _BACK_MATTER_TITLES:
            continue
        label = node.find("label")
        title = _section_title(node) or (inline_text(label) if label is not None else "")
        blocks = _content_blocks(node, floating)
        if not title and (blocks or node.tag != "app-group"):
            *parents, title = path or (_BACK_MATTER_TITLES.get(node.get("sec-type") or node.tag, "Notes"),)
            path = tuple(parents)
        if blocks:
            section = _section(title, blocks, path=path)
            sections.setdefault(section["content"], section)
        stack.extend((child, (*path, title) if title else path) for child in reversed(node))
    funding = _first_in_main(article, "funding-statement")
    text = element_text(funding) if funding is not None else ""
    if text and not any("funding" in section["title"].lower() for section in sections.values()):
        # Many publishers state it in the front matter only.
        sections[text] = {"title": "Funding", "content": text}
    return list(sections.values())


def _section(
    title: str, blocks: list[_Block], *, path: tuple[str, ...] = (), sec_types: tuple[str, ...] = ()
) -> dict[str, Any]:
    """The shared section model; heading context is present only when the article states it."""
    context = {
        "path": list(path),
        "sec_types": list(sec_types),
        "tables": [table for block in blocks for table in block.tables if table["text"]],
    }
    return {
        "title": title,
        "content": "\n\n".join(block.text for block in blocks),
        **{key: value for key, value in context.items() if value},
    }


def _parse_references(article: Element) -> list[dict[str, Any]]:
    """Every work of every reference list, once: the converted dialect repeats the list inside <body>."""
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for ref in (node for node in _iter_main(article) if node.tag == "ref"):
        label = ref.find("label")
        # One entry may hold several works (a, b, c). Both kinds of element repeat the same work.
        for citation in ref.findall(".//mixed-citation") or ref.findall(".//element-citation"):
            row = {
                "label": inline_text(label) if label is not None else "",
                "text": _citation_text(citation),
                "pmid": _citation_id(citation, "pmid", try_normalize_pmid),
                "doi": _citation_id(citation, "doi", _linked_doi),
            }
            found.setdefault((row["label"], row["text"]), row)
    return list(found.values())


def _linked_doi(value: object) -> str | None:
    """A DOI link target; old ones may contain ``[`` and ``]``, which the strict form rejects."""
    text = str(value).strip()
    return try_normalize_doi(text) or (text if _BARE_DOI_RE.fullmatch(text) else None)


def _citation_id(citation: Element, kind: str, normalize: Callable[[object], str | None]) -> str:
    """A ``<pub-id>``, or the ``<ext-link>`` target the converted dialect uses instead."""
    declared = citation.findtext(f".//pub-id[@pub-id-type='{kind}']", "")
    if declared:
        return declared
    linked = (
        normalize(link.get(_XLINK_HREF) or "")
        for link in citation.iter("ext-link")
        if link.get("ext-link-type") == kind
    )
    return next((value for value in linked if value), "")


def _citation_text(citation: Element) -> str:
    """One readable line; ``<element-citation>`` has fields but no punctuation."""
    if citation.tag != "element-citation":
        return inline_text(citation)

    def field(tag: str) -> str:
        return " ".join(filter(None, map(inline_text, citation.findall(tag))))

    people = [inline_text(node) for node in citation if node.tag == "person-group" or node.tag in _PERSON_TAGS]
    issue = field("issue")
    volume = field("volume") + (f"({issue})" if issue else "")
    pages = "-".join(filter(None, (field("fpage"), field("lpage")))) or field("elocation-id")
    imprint = ";".join(filter(None, (field("year"), volume)))
    used = {
        *_PERSON_TAGS,
        *_TITLE_TAGS,
        *("person-group", "source", "year", "volume", "issue", "fpage", "lpage", "elocation-id"),
    }
    # The PMID and DOI are returned as their own fields.
    others = [
        inline_text(node)
        for node in citation
        if node.tag not in used and node.get("pub-id-type") not in {"pmid", "doi"}
    ]
    pieces = [
        ", ".join(filter(None, people)),
        *(field(tag) for tag in _TITLE_TAGS),
        field("source"),
        ":".join(filter(None, (imprint, pages))),
        *others,
    ]
    return " ".join(piece if piece[-1] in ".?!" else f"{piece}." for piece in pieces if piece)


def _parse_article_ids(scope: Element) -> dict[str, str]:
    """Identifiers the main article declares in ``<article-meta>``, normalized."""
    article_meta = _first_in_main(scope, "article-meta")
    if article_meta is None:
        return {}
    declared: dict[str, str] = {}
    for article_id in article_meta.findall("article-id"):
        kind = (article_id.get("pub-id-type") or "").strip().lower()
        value = element_text(article_id)
        if kind == "pmid" and "pmid" not in declared:
            normalized = try_normalize_pmid(value)
        elif kind in {"pmc", "pmcid"} and "pmcid" not in declared:
            normalized = try_normalize_pmcid(value if value.upper().startswith("PMC") else f"PMC{value}")
            kind = "pmcid"
        elif kind == "doi" and "doi" not in declared:
            normalized = try_normalize_doi(value)
        else:
            continue
        if normalized:
            declared[kind] = normalized
    return declared


def _parse_license(scope: Element) -> dict[str, str] | None:
    """Return the article-level license statement exactly as declared.

    Only the ``<permissions>`` of the main article metadata are read; the
    adapter never infers reuse rights that the publisher did not declare.
    """
    article_meta = _first_in_main(scope, "article-meta")
    permissions = article_meta.find("permissions") if article_meta is not None else None
    if permissions is None:
        return None
    license_elem = permissions.find("license")
    if license_elem is None:
        return None
    license_ref = license_elem.find(".//license_ref")
    ref_text = element_text(license_ref) if license_ref is not None else ""
    url = license_elem.get(_XLINK_HREF) or license_elem.get("href") or ref_text or _creative_commons_link(license_elem)
    declared = {
        "type": (license_elem.get("license-type") or "").strip(),
        "url": url.strip(),
        "text": inline_text(license_elem)[:500],
    }
    cleaned = {key: value for key, value in declared.items() if value}
    return cleaned or None


def _creative_commons_link(license_elem: Element) -> str:
    """The Creative Commons deed linked from the license text; other links are not the license."""
    links = [(link.get(_XLINK_HREF) or "").strip() for link in license_elem.iter("ext-link")]
    for path_prefix in ("/licenses/", "/publicdomain/"):
        for link in links:
            try:
                parsed = urlsplit(link)
            except ValueError:
                continue
            if parsed.hostname in {"creativecommons.org", "www.creativecommons.org"} and parsed.path.startswith(
                path_prefix
            ):
                return link
    return ""


def figure_caption(fig_elem: Element) -> tuple[str, str]:
    """Return a figure's caption title and text.

    Panel descriptions may follow the graphic as direct ``<p>`` children of
    ``<fig>``; they belong to the caption.
    """
    title = ""
    paragraphs: list[Element] = []
    caption_elem = fig_elem.find("caption")
    if caption_elem is not None:
        title_elem = caption_elem.find("title")
        title = inline_text(title_elem) if title_elem is not None else ""
        paragraphs.extend(caption_elem.findall("p"))
    paragraphs.extend(fig_elem.findall("p"))
    return title, " ".join(filter(None, map(inline_text, paragraphs)))


def graphic_reference(elem: Element) -> str:
    """The image file an element points to, preferring the full image over its thumbnail."""
    graphic = elem.find("graphic")
    if graphic is not None:
        return graphic.get(_XLINK_HREF) or graphic.get("href") or ""
    ranks = {"image": 0, "thumb": 2}
    graphics = sorted(elem.findall("alternatives/graphic"), key=lambda node: ranks.get(node.get("content-type", ""), 1))
    return next(filter(None, (node.get(_XLINK_HREF) or node.get("href") for node in graphics)), "")


def _parse_figures(article: Element) -> list[dict[str, Any]]:
    """Extract the main article's ``<fig>`` labels, captions and graphic references."""
    figures: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for fig_elem in (node for node in _iter_main(article) if node.tag == "fig"):
        fig_id = fig_elem.get("id", "")
        if fig_id:
            if fig_id in seen_ids:
                continue
            seen_ids.add(fig_id)

        label_elem = fig_elem.find("label")
        label = inline_text(label_elem) if label_elem is not None else ""
        caption_title, caption_text = figure_caption(fig_elem)
        graphic_href = graphic_reference(fig_elem)

        if not label and not graphic_href and not caption_text:
            continue

        figures.append(
            {
                "figure_id": fig_id,
                "label": label,
                "caption_title": caption_title or None,
                "caption_text": caption_text,
                "graphic_href": graphic_href,
            }
        )

    return figures


__all__ = ["element_text", "figure_caption", "graphic_reference", "inline_text", "parse_jats_article"]
