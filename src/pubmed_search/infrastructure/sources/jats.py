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
from itertools import groupby
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

# TreeBuilder only assembles elements; parsing stays inside defusedxml.
from xml.etree.ElementTree import TreeBuilder

from defusedxml import ElementTree  # Security: prevent XML attacks

from pubmed_search.domain.value_objects.article_identifiers import (
    try_normalize_doi,
    try_normalize_pmcid,
    try_normalize_pmid,
)
from pubmed_search.infrastructure.sources.table_text import TableCell, table_row_lines
from pubmed_search.shared.exceptions import ParseError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from xml.etree.ElementTree import Element

logger = logging.getLogger(__name__)

_XML_DECLARATION_RE = re.compile(r"<\?xml[^>]*\?>")
_DOCTYPE_RE = re.compile(r"<!DOCTYPE[^>]*>")
_XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
_NESTED_ARTICLE_TAGS = frozenset({"sub-article", "response"})
_WHITESPACE_RE = re.compile(r"[ \t\r\n]+")
_BARE_DOI_RE = re.compile(r"10\.[0-9]{4,9}/\S+")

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
        Dict with ``title``, ``abstract``, body ``sections``, ``references``,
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
            body_blocks = _content_blocks(body)
            if body_blocks:
                result["sections"].append({"title": "Body", "content": "\n\n".join(body_blocks)})
            for sec in _iter_body_sections(body):
                section = _parse_section(sec)
                if section:
                    result["sections"].append(section)
            floating_tables = _floating_tables(article, body)
            if floating_tables:
                result["sections"].append({"title": "Tables", "content": "\n\n".join(floating_tables)})

        result["figures"] = _parse_figures(article)
        result["license"] = _parse_license(front_scope)
        result["article_ids"] = _parse_article_ids(front_scope)

        ref_list = _first_in_main(article, "ref-list")
        if ref_list is not None:
            for ref in ref_list.findall(".//ref"):
                ref_data = _parse_reference(ref)
                if ref_data:
                    result["references"].append(ref_data)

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
    elif tag == "tex-math":
        parts.append(_tex_math_text(elem))
    elif tag == "alternatives":
        parts.append(_alternatives_text(elem))
    elif tag in _TABLE_ROW_PARENTS:
        for is_rows, children in groupby(elem, key=lambda child: child.tag == "tr"):
            if is_rows:
                parts.append("\n" + "\n".join(table_row_lines([_table_cells(row) for row in children])) + "\n")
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
        _render_content(elem, parts)


def _table_cells(row: Element) -> list[TableCell]:
    return [
        TableCell(inline_text(cell), cell.get("colspan"), cell.get("rowspan"))
        for cell in row
        if cell.tag in {"td", "th"}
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


def _iter_body_sections(body: Element) -> Iterator[Element]:
    """Every ``<sec>`` in document order, without converted back matter."""
    stack = [body]
    while stack:
        node = stack.pop()
        if node.tag == "sec":
            if (node.get("sec-type") or "").strip().lower() in _BACK_MATTER_SEC_TYPES:
                continue
            yield node
        stack.extend(reversed(node))


def _content_blocks(container: Element) -> list[str]:
    """Text of the content placed directly under a section, in document order."""
    blocks: list[str] = []
    for child in container:
        if child.tag == "boxed-text":
            blocks.extend(_content_blocks(child))
        elif child.tag in _SECTION_CONTENT_TAGS or (
            container.tag == "boxed-text" and child.tag in {"label", "caption", "title"}
        ):
            blocks.append(element_text(child))
    return [block for block in blocks if block]


def _floating_tables(article: Element, body: Element) -> list[str]:
    """Tables kept in ``<floats-group>``, outside the section that cites them."""
    floats = article.find("floats-group")
    if floats is None:
        return []
    in_body = {node.get("id") for node in body.iter("table-wrap")}
    tables = [
        element_text(node)
        for node in floats
        if node.tag == "table-wrap-group" or (node.tag == "table-wrap" and (node.get("id") or "") not in in_body)
    ]
    return [table for table in tables if table]


def _parse_section(sec_elem: Element) -> dict[str, Any] | None:
    title_elem = sec_elem.find("title")
    title = inline_text(title_elem) if title_elem is not None else ""
    blocks = _content_blocks(sec_elem)

    if not title and not blocks:
        return None

    return {
        "title": title,
        "content": "\n\n".join(blocks),
    }


def _parse_reference(ref_elem: Element) -> dict[str, Any] | None:
    label = ref_elem.find("label")
    mixed_citation = ref_elem.find(".//mixed-citation")

    if mixed_citation is None:
        mixed_citation = ref_elem.find(".//element-citation")
    if mixed_citation is None:
        return None

    return {
        "label": inline_text(label) if label is not None else "",
        "text": _citation_text(mixed_citation),
        "pmid": _citation_id(mixed_citation, "pmid", try_normalize_pmid),
        "doi": _citation_id(mixed_citation, "doi", _linked_doi),
    }


def _linked_doi(value: object) -> str | None:
    """A DOI link target; old SICI DOIs contain ``<`` and ``>``, which the strict form rejects."""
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
