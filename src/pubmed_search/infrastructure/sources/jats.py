"""Shared JATS article parsing for PMC-family structured fulltext adapters.

Europe PMC ``fullTextXML`` and NCBI E-utilities ``efetch db=pmc`` both return
JATS. Each adapter owns its transport, but section, reference, figure and
license extraction is one implementation so the two routes cannot drift.

JATS nests other articles as ``<sub-article>`` / ``<response>`` elements with
their own ``<body>``, figures and references. Those that make up the record,
such as the abstracts of a meeting, the letters of an exchange or the chapters
of a report, are read below their titles. Translations, peer reviews and the
authors' replies are not the article's fulltext: they never become a section,
figure or reference here, and ``left_out`` names them.

Europe PMC serves two JATS dialects. Newer records are converted: ``<back>``
matter is repeated as typed ``<sec>`` elements inside ``<body>``, figure files
sit in ``<alternatives>``, and reference identifiers are ``<ext-link>`` targets
instead of ``<pub-id>``. Both dialects parse to the same shape here.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass
from itertools import groupby
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

# TreeBuilder only assembles elements; parsing stays inside defusedxml.
from xml.etree.ElementTree import TreeBuilder

from defusedxml import ElementTree  # Security: prevent XML attacks

from pubmed_search.application.fulltext.citations import Citations, listed_name, printed_length, shifted
from pubmed_search.application.fulltext.explain import COVERED_COLUMN
from pubmed_search.domain.services.mathml import MathNode, math_text
from pubmed_search.domain.services.typography import drop_invisible
from pubmed_search.domain.value_objects.article_identifiers import (
    try_normalize_doi,
    try_normalize_pmcid,
    try_normalize_pmid,
)
from pubmed_search.infrastructure.sources.citation_links import (
    ListedWork,
    RenderedParts,
    before_space,
    link_citations,
    read_marks,
    unmarked,
)
from pubmed_search.infrastructure.sources.notice_leads import PrintedItem, lead_of
from pubmed_search.infrastructure.sources.table_text import (
    TableCell,
    cell_indent,
    citation_text,
    footnote_mark,
    in_square_bracket,
    joined_citations,
    note_letters,
    superscript_text,
    table_row_cells,
    table_row_lines,
)
from pubmed_search.shared.exceptions import ParseError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence
    from xml.etree.ElementTree import Element

logger = logging.getLogger(__name__)

_XML_DECLARATION_RE = re.compile(r"<\?xml[^>]*\?>")
_DOCTYPE_RE = re.compile(r"<!DOCTYPE[^>]*>")
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
_XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
_NESTED_ARTICLE_TAGS = frozenset({"sub-article", "response"})
# Nested articles that a meeting report consists of, and nested articles about the article.
_MEETING_TYPES = frozenset({"abstract", "abstracts", "meeting-report"})
_REVIEW_TYPES = frozenset(
    {
        "aggregated-review-documents",
        "author-comment",
        "community-comment",
        "decision-letter",
        "editor-report",
        "peer-review",
        "referee-report",
        "reviewer-report",
    }
)
_WHITESPACE_RE = re.compile(r"[ \t\r\n]+")
# Cochrane writes behind the name of a study what is known of it: "{published data only}", "[Computer program]".
_STUDY_STATUS_RE = re.compile(r"\s*(?:\{[^{}]*\}|\[[^\[\]]*\])$")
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
# Kinds of <kwd-group> that belong to the text of the article; the others are subjects of the journal.
_KEYWORD_TYPE_RE = re.compile(r"$|.*(?:abbrev|author|keyword)", re.IGNORECASE)
# A group that is not what the authors call their keywords says so in its heading.
_OTHER_KEYWORDS_RE = re.compile(r"abbrev|abr[eé]v|abk[uü]rz|\bmesh\b", re.IGNORECASE)
_TABLE_ROW_PARENTS = frozenset({"table", "tbody", "tfoot", "thead"})
# Blocks whose label belongs on the same line as their text.
_LABELLED_BLOCK_TAGS = frozenset({"def-item", "disp-formula", "fn", "list-item"})
# What stands at one image of a figure instead of a caption, such as "(a)", "B." or "(a, b)".
_PANEL_MARK_RE = re.compile(r"\W*(?:[A-Za-z0-9]|[ivx]{2,4})?(?:\W+(?:[A-Za-z0-9]|[ivx]{2,4}))*\W*")
_IMAGE_TAGS = frozenset({"graphic", "inline-graphic"})
# What an image belongs to when it is not loose in the text.
_IMAGE_HOLDERS = frozenset(
    {
        *("chem-struct-wrap", "disp-formula", "fig", "inline-formula", "inline-supplementary-material"),
        *("supplementary-material", "table", "table-wrap", *_NESTED_ARTICLE_TAGS),
    }
)
_TABLE_IMAGE_NOTICE = "[The source has this table only as an image; its cells are not in this text.]"
# Machine copies of a formula that is already rendered, and file identifiers.
_SILENT_TAGS = frozenset({"annotation", "annotation-xml", "object-id"})
_PERSON_TAGS = frozenset({"anonymous", "collab", "etal", "name", "string-name"})
_PEOPLE_TAGS = _PERSON_TAGS | {"person-group"}
_TITLE_TAGS = ("article-title", "chapter-title", "part-title", "data-title")

# Direct children of <body>, <sec> and <boxed-text> that carry article content.
# <fig> is reported by the figure list, and nested <sec>s are their own sections.
_SECTION_CONTENT_TAGS = frozenset(
    {
        "array",
        "def-list",
        "disp-formula",
        "disp-formula-group",
        "disp-quote",
        "graphic",
        "list",
        "p",
        "preformat",
        "statement",
        "supplementary-material",
        "table-wrap",
        "table-wrap-group",
    }
)
# In back matter these are sections of their own.
_BODY_CONTENT_TAGS = _SECTION_CONTENT_TAGS | {"fn-group", "glossary"}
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
# What Europe PMC and the PMC page show in place of a text that is only in the PDF: a sentence
# that says so, or pictures of the printed pages.
_PDF_ONLY_SEC_TYPES = frozenset({"pdf-only-notice", "scanned-pages"})
_PDF_NOTICE_RE = re.compile(
    r"(?:full text )?the (?:full text|content)(?: of this article)? is available as a pdf(?: \([\d.]+ ?[kmg]?b\))?\.?",
    re.IGNORECASE,
)
# What PMC shows of a preprint whose licence does not allow a copy there.
_LICENCE_NOTICE_RE = re.compile(
    r"(?:full text availability )?the licen[sc]e terms selected by the author\(?s?\)? for this preprint version "
    r"do not permit archiving in pmc\.(?: the full text is available from the preprint server\.?)?",
    re.IGNORECASE,
)
# Text that PMC took from the PDF or read off a scan: the printed pages, abstract included.
_PAGE_TEXT_TYPES = frozenset({"pmc-ocr-text", "pmc-pdf-text"})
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
#: The names of statements in the front matter that say only by an attribute what they are.
_FRONT_STATEMENT_TYPES = {
    "coi-statement": "Conflict of Interest",
    "conflict": "Conflict of Interest",
    "con": "Author Contributions",
    "supported-by": "Funding",
    "funding-statement": "Funding",
    "financial-disclosure": "Financial Disclosure",
    "data-sharing-statement": "Data Sharing Statement",
}
#: What stands there too and is no statement of the authors about the work.
_NO_STATEMENT_RE = re.compile(
    r"(?:article )?(?:accepted|published|received|revised|open access|correspond|edited|reviewed|handling editor|citation"
    r"|present address|e-?mail|correction|retraction|first author|how to cite)",
    re.IGNORECASE,
)
# Short companions of the abstract; used only when no full abstract exists.
_NAMES_SUPPORT_RE = re.compile(r"financ|\bfund|\bgrant|sponsor|support", re.IGNORECASE)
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


# Notices about another article, and how one without a type of its own is titled.
_NOTICE_TYPES = frozenset({"addendum", "correction", "corrected-article", "corrigendum", "erratum", "retraction"})
_NOTICE_TITLE_RE = re.compile(r"(?:publisher|author)?\W*(?:s )?(?:correction|corrigend|errat)", re.IGNORECASE)


def _order_tables(root: Element) -> None:
    """Leave every table as a reader sees it: each one once, with its foot below the data.

    Older JATS places ``tfoot`` before ``tbody``. An ``<alternatives>`` may hold several tables: the
    same one in two markups, or the panels of one, which are all needed.
    """
    for table in root.iter("table"):
        for foot in table.findall("tfoot"):
            table.remove(foot)
            table.append(foot)
    for alternatives in root.iter("alternatives"):
        seen: set[str] = set()
        for table in alternatives.findall("table"):
            text = "".join("".join(table.itertext()).split())
            if text in seen:
                alternatives.remove(table)
            seen.add(text)


def _link_table_notes(root: Element) -> None:
    """Make a reference of each raised letter in a cell for which the same table has a note.

    Many journals do not link them. A letter without such a note can be anything ("H-2Kb") and stays as it is.
    """
    for wrap in root.iter("table-wrap"):
        labels = (label for note in wrap.iter("fn") if (label := note.find("label")) is not None)
        letters = {letter for label in labels for letter in note_letters("".join(label.itertext()).strip(" .:()"))}
        opening = [
            child
            for foot in wrap.iter("table-wrap-foot")
            for parent in foot.iter()
            for child, before in zip(parent, [parent.text, *(node.tail for node in parent)], strict=False)
            # What follows a letter or a number belongs to it.
            if child.tag == "sup" and (before[-1:].isspace() if before else child is parent[0])
        ]
        found = {raised: note_letters("".join(raised.itertext())) for raised in opening}
        letters.update(*found.values())
        cells = [raised for cell in wrap.iter() if cell.tag in {"td", "th"} for raised in cell.iter("sup")]
        for raised in (*(raised for raised, marks in found.items() if marks), *cells):
            if (marks := note_letters("".join(raised.itertext()))) and marks <= letters:
                raised.set("ref-type", "table-fn")


# "20 [" with nothing but links to the reference list up to the "]": "20 [15-25]" as a publisher's program read it.
_VALUE_OPENS_RANGE_RE = re.compile(r"(?:^|(?<=[\s(]))(\d+(?:\.\d+)?)\s*\[\s*$")
_RANGES_IN_TABLE_RE = re.compile(
    r"\binter-?\s?quartile|\bIQR\b|\bquartile|\brange\b|\d\s*\[\d+\.?\d*\s*[-\u2013]\s*\d", re.IGNORECASE
)


def _restore_ranges(root: Element) -> None:
    """Print a range in a table as numbers where its source links them to the reference list.

    Some publishers' programs take the quartiles in "20 [15-25]" for citations and tag the references 15 to 25.
    A cell counts as such a range only if its table has ranges, no reference is left out and the value lies
    inside: "3 [12,13,14]", three studies, stays a citation. In a sentence nothing tells "20 [15-25]" from
    "type 2 [1-3]", so its links stay.
    """
    for wrap in root.iter("table-wrap"):
        cells = [cell for cell in wrap.iter() if cell.tag in {"td", "th"} and cell.find(".//xref") is not None]
        if not cells or not _RANGES_IN_TABLE_RE.search("".join(wrap.itertext())):
            continue
        for parent in (node for cell in cells for node in cell.iter()):
            links = list(parent)
            opening = _VALUE_OPENS_RANGE_RE.search(parent.text or "")
            numbers = ["".join(link.itertext()).strip("[] ") for link in links]
            if (
                opening is None
                or len(links) < 2
                or not all(map(_is_citation, links))
                or not all(number.isdecimal() for number in numbers)
                or any((link.tail or "").strip() != "," for link in links[:-1])
                or not (links[-1].tail or "").lstrip().startswith("]")
                or numbers != [str(number) for number in range(int(numbers[0]), int(numbers[-1]) + 1)]
                or not int(numbers[0]) <= float(opening[1]) <= int(numbers[-1])
            ):
                continue
            shown = f"{numbers[0]}\u2013{numbers[-1]}" if len(links) > 2 else ", ".join(numbers)
            parent.text = f"{(parent.text or '').rstrip()}{shown}{(links[-1].tail or '').lstrip()}"
            for link in links:
                parent.remove(link)


def _quote_leads(root: Element) -> None:
    """Give each table, figure and image that a notice prints the words right before it, as its attribute ``lead``.

    A correction can print the table as it was and as it should be, both under one number. Which one is
    which stands only in the text before them, also when just one of the two is printed.
    """
    for article in root.iter("article"):
        title = _first_in_main(article, "article-title")
        is_notice = (article.get("article-type") or "").lower() in _NOTICE_TYPES
        body = article.find("body")
        if body is None or not (is_notice or (title is not None and _NOTICE_TITLE_RE.match(inline_text(title)))):
            continue
        lines: list[str] = []
        since: list[PrintedItem] = []
        for piece in _printed(body, frozenset(_loose_images(article))):
            if isinstance(piece, str):
                if piece:
                    lines, since = [*([] if since else lines), *piece.split("\n")], []
                continue
            label = piece.find("label")
            kind: Literal["fig", "table"] = "table" if piece.tag == "table-wrap" else "fig"
            item = PrintedItem.of(kind, inline_text(label) if label is not None else "")
            piece.set("lead", lead_of(lines, item, since))
            since.append(item)


def _printed(node: Element, images: frozenset[Element]) -> Iterator[str | Element]:
    """The text of *node* and the tables, figures and *images* in it, in the order in which they stand."""

    def is_item(inner: Element) -> bool:
        return inner.tag in {"fig", "table-wrap"} or inner in images or _is_captioned_group(inner)

    # A line break of the markup is a space; the blocks bring their own.
    parts = [(node.text or "").replace("\n", " ")]
    for child in node:
        holds_item = isinstance(child.tag, str) and any(map(is_item, child.iter()))
        if holds_item:
            yield _clean_lines(parts)
            yield from [child] if is_item(child) else _printed(child, images)
            parts = []
        else:
            _render(child, parts)
        parts.append((child.tail or "").replace("\n", " "))
    yield _clean_lines(parts)


def _images_alone(paragraph: Element) -> list[Element]:
    """The images of a paragraph that holds nothing else."""
    images = [node for node in paragraph.iter() if node.tag in _IMAGE_TAGS]
    if not images or any(node.tag in _IMAGE_HOLDERS for node in paragraph.iter()):
        return []
    marks = sum(len("".join(_iter_text(image))) for image in images)
    return images if len("".join("".join(_iter_text(paragraph)).split())) <= marks else []


def _loose_images(article: Element) -> list[Element]:
    """The images that stand in the text without a figure around them, as many notices print a corrected figure.

    An inline image counts when its paragraph holds nothing else; in a sentence it is a symbol. Images among
    the floating items count too, such as the scanned page of an old notice (PMC5128162).
    """
    found: list[Element] = []
    stack = [*article.findall("floats-group"), *article.findall("body")]
    while stack:
        node = stack.pop()
        if node.tag in _IMAGE_HOLDERS or (node.get("sec-type") or "").strip().lower() in _PDF_ONLY_SEC_TYPES:
            continue
        if _is_captioned_group(node):
            # The images of the group itself are in the figure list.
            stack.extend(child for child in reversed(node) if child.tag == "fig-group")
        elif node.tag == "graphic":
            found.append(node)
        elif node.tag == "p" and (inline := _images_alone(node)):
            found += inline
        else:
            stack.extend(child for child in reversed(node) if isinstance(child.tag, str))
    return found


def parse_jats_article(
    xml_content: str,
    *,
    source: str,
    notice_pattern: re.Pattern[str] | None = None,
) -> dict[str, Any]:
    """Parse a JATS article (optionally wrapped in a ``pmc-articleset``).

    Args:
        xml_content: Raw JATS XML.
        source: Provider label used only in the sanitized parse error.
        notice_pattern: Optional provider notice to look for in the main
            article only (its text and XML comments, never a nested
            ``<sub-article>``); the outcome is returned as ``notice_found``.

    Returns:
        Dict with ``title``, ``abstract``, body ``sections``, ``back_matter``
        in the same shape (when there is a text), ``references``,
        ``table_gaps`` (tables with rows that are in none of these texts, as
        ``table``, ``missing`` and ``rows``), ``figures``, ``license`` (``None`` when the article declares none) and
        ``article_ids`` (the main article's declared ``pmid``/``pmcid``/``doi``),
        plus ``notice_found`` when ``notice_pattern`` is given. A body without
        text gives no ``sections``, and ``pdf_only`` says that the source has
        the text only as a PDF. The abstract of a conference abstract becomes
        its ``sections``, and ``abstract_record`` says so. A nested article that
        belongs to the record adds its own to all lists, below its title, and
        ``left_out`` has the number and kind of the other ones. ``supplements``
        names the supplementary files. A text with links to the reference list
        comes with its ``citations`` (see :mod:`~pubmed_search.application.fulltext.citations`),
        the abstract as ``abstract_citations``.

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
        _order_tables(root)
        _link_table_notes(root)
        _restore_ranges(root)
        _quote_leads(root)

        article = _main_article(root)
        notice_found = notice_pattern is not None and _main_article_mentions(article, notice_pattern)
        result = _parse_article(article, withheld=notice_found)
        if notice_pattern is not None:
            result["notice_found"] = notice_found
        return result

    except Exception as exc:
        logger.warning("%s full-text XML parsing failed (%s)", source, type(exc).__name__)
        raise ParseError(
            f"{source} returned XML that could not be parsed",
            source=source,
        ) from exc


def _parse_article(article: Element, *, withheld: bool = False) -> dict[str, Any]:
    """What :func:`parse_jats_article` returns of one article, with the articles it consists of."""
    front_scope = next((found for tag in ("front", "front-stub") if (found := article.find(tag)) is not None), article)
    title_elem = _first_in_main(front_scope, "article-title")
    link_citations(_iter_main(article), _listed_works(article))
    abstract, abstract_citations = read_marks(_parse_abstract(front_scope))
    if abstract and (keywords := _keywords(front_scope)) and "\nKeywords:" not in abstract:
        abstract = f"{abstract}\n{keywords}"
    result: dict[str, Any] = {
        "title": inline_text(title_elem) if title_elem is not None else "",
        "abstract": abstract,
        **({"abstract_citations": abstract_citations} if abstract_citations else {}),
        "sections": [],
        "references": _parse_references(article),
        "figures": _parse_figures(article),
        "license": _parse_license(front_scope),
        "article_ids": _parse_article_ids(front_scope),
        "supplements": _supplement_files(article),
    }

    body = article.find("body")
    if body is not None:
        floating = _floating_blocks(article, body)
        unheaded = _content_blocks(body, floating, _BODY_CONTENT_TAGS)
        if unheaded:
            result["sections"].append(_section("Body", unheaded))
            if any(node.get("preformat-type") in _PAGE_TEXT_TYPES for node in body.iter("preformat")):
                result["sections"][0]["running_text"] = True
        for sec, path, sec_types in _iter_body_sections(body):
            section = _parse_section(sec, path, sec_types, floating)
            if section:
                result["sections"].append(section)
        result["back_matter"] = _parse_back_matter(article, body, floating)
        uncited = list(dict.fromkeys(floating.values()))
        for title, boxes in (("Tables", False), ("Boxes", True)):
            if blocks := [block for block in uncited if block.box is boxes]:
                result["sections"].append(_section(title, blocks))

    parts, left_out = _nested_articles(article)
    if not has_body_text(article):
        result["pdf_only"] = _is_pdf_only(article)
        result["licence_notice"] = any(is_licence_notice(element_text(node)) for node in article.findall("body"))
        withheld = withheld or result["licence_notice"]
        if result["pdf_only"] or withheld:
            # What the record holds beside a text that is not in it does not make up for it.
            parts = []
        abstract_sections = _abstract_sections(front_scope)
        is_abstract = article.get("article-type") == "abstract" or article.tag in _NESTED_ARTICLE_TAGS
        if abstract_sections and is_abstract and not (result["pdf_only"] or withheld):
            # A conference abstract: what stands in the front matter is the whole article.
            result["sections"] = [*abstract_sections, *result["sections"]]
            result["abstract"] = ""
            result["abstract_record"] = not parts
            result.setdefault("back_matter", _parse_back_matter(article, body, {}))
        elif not parts:
            result["sections"] = []
    result["table_gaps"] = _table_gaps(article, result) if result["sections"] else []
    result["left_out"] = left_out
    for part in parts:
        _add_part(result, part)
    return result


_SUPPLEMENT_TAGS = frozenset({"supplementary-material", "inline-supplementary-material"})


def _supplement_files(article: Element) -> list[str]:
    """The names of the supplementary files, which are not part of the text."""
    holders = [node for node in _iter_main(article) if node.tag in _SUPPLEMENT_TAGS]
    links = [node.get(_XLINK_HREF) or "" for holder in holders for node in (holder, *holder.iter("media"))]
    return list(dict.fromkeys(link.rsplit("/", 1)[-1] for link in links if re.search(r"\.\w{2,5}$", link)))


def _nested_articles(article: Element) -> tuple[list[Element], list[str]]:
    """The articles that this record consists of, and what kinds of others it holds.

    Beside a text of its own, only the abstracts of a meeting are part of it for certain: a "reply" can
    be the solution of a case or an answer to the reviewers.
    """
    nested = [node for node in article if node.tag in _NESTED_ARTICLE_TAGS]
    kinds = [(node.get("article-type") or node.tag).strip().lower() for node in nested]
    has_text = has_body_text(article)
    is_reviewed = not (_REVIEW_TYPES | {"article-commentary"}).isdisjoint(kinds)
    parts: list[Element] = []
    left_out: Counter[str] = Counter()
    for node, kind in zip(nested, kinds, strict=True):
        if kind == "associated-data":
            continue  # Europe PMC repeats the article's data statement in it.
        if kind == "translation":
            language = node.get(_XML_LANG)
            left_out[f"translation ({language})" if language else "translation"] += 1
        elif kind in _REVIEW_TYPES:
            left_out[kind] += 1
        elif kind in _MEETING_TYPES or not (has_text or (is_reviewed and kind in {"article-commentary", "reply"})):
            parts.append(node)
        else:
            title = _first_in_main(node, "article-title")
            left_out[" ".join(filter(None, (kind, f'"{inline_text(title)}"' if title is not None else "")))] += 1
    return parts, [f"{count} {kind}" for kind, count in left_out.items()]


def _add_part(result: dict[str, Any], part: Element) -> None:
    """Put what a nested article holds, and who wrote it, below its title."""
    parsed = _parse_article(part)
    sections = parsed["sections"]
    if not any(section["content"] for section in sections):
        result["left_out"].append(f"the title of a part without text ({parsed['title'] or 'untitled'})")
        return
    if parsed["abstract"]:
        sections.insert(
            0,
            {
                "title": "Abstract",
                "content": parsed["abstract"],
                "citations": parsed.get("abstract_citations", ()),
            },
        )
    front = next((found for tag in ("front", "front-stub") if (found := part.find(tag)) is not None), None)
    people = [] if front is None else [*front.iter("name"), *front.iter("collab")]
    # A letter has no title.
    kind = (part.get("article-type") or part.tag).capitalize()
    title = (parsed["title"] if front is not None else "") or (f"{kind} ({inline_text(people[0])})" if people else kind)
    places = [] if front is None else list(front.iter("aff"))
    byline = "; ".join(filter(None, (", ".join(map(inline_text, group)) for group in (people, places))))
    # A search goes through the texts, and the title of an abstract can be the only place that has a word.
    if sections[0]["title"] != "Body":
        sections.insert(0, {"title": "Body", "content": ""})
    before = printed_length(f"{parsed['title']} {byline}")
    sections[0]["citations"] = shifted(sections[0].get("citations", ()), before)
    sections[0]["content"] = "\n\n".join(filter(None, (parsed["title"], byline, sections[0]["content"])))
    for name in ("sections", "back_matter"):
        for section in parsed.get(name) or ():
            if section["title"] == "Body":
                section["title"] = ""
            section["path"] = [title, *section.get("path", ())]
            section["part_of"] = section.get("part_of", 0) + 1
            result.setdefault(name, []).append(section)
    for figure in parsed["figures"]:
        figure["path"] = [title, *figure.get("path", ())]
    for name in ("figures", "references", "table_gaps", "left_out", "supplements"):
        result[name] += parsed[name]


def element_text(elem: Element) -> str:
    """Readable text of an element: one line per block, table cells joined by `` | ``.

    Inline markup stays unspaced, comments are not text, and a formula offered
    in several notations is rendered once. What exists only as an image leaves
    a mark, because an empty cell or a gap in a sentence would read as nothing.
    """
    return unmarked(_marked_text(elem))


def inline_text(elem: Element) -> str:
    """:func:`element_text` on a single line, for titles, labels and captions."""
    return " ".join(element_text(elem).split("\n"))


def _marked_text(elem: Element) -> str:
    """:func:`element_text` with a mark behind each link to the reference list."""
    parts = RenderedParts()
    _render(elem, parts)
    return _clean_lines(parts)


def _marked_line(elem: Element) -> str:
    return " ".join(_marked_text(elem).split("\n"))


def _clean_lines(parts: list[str]) -> str:
    text = parts.marked() if isinstance(parts, RenderedParts) else "".join(parts)
    text = before_space(drop_invisible(text))
    lines = (_WHITESPACE_RE.sub(" ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if unmarked(line))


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
        is_reference = tag == "xref" or elem.find(".//xref") is not None or elem.get("ref-type") == "table-fn"
        parts.append(superscript_text("".join(raised)[1:], is_reference=is_reference))
    elif _is_citation(elem):
        cited: list[str] = []
        _render_content(elem, cited)
        parts.append(citation_text("".join(cited), parts))
    elif tag == "xref" and elem.get("ref-type") in {"fn", "table-fn"} and not in_square_bracket(parts):
        mark: list[str] = []
        _render_content(elem, mark)
        parts.append(footnote_mark("".join(mark)))
    elif tag == "math":
        parts.append(math_text(_math_node(elem)))
    elif tag == "tex-math":
        parts.append(_tex_math_text(elem))
    elif tag == "alternatives":
        parts.append(_alternatives_text(elem))
    elif tag in _IMAGE_TAGS:
        parts.append(_image_mark(elem))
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
    if tag in {"sup", "xref"} and isinstance(parts, RenderedParts):
        parts.add_citations(elem)


def _is_citation(elem: Element) -> bool:
    """A link to the reference list."""
    return elem.tag == "xref" and elem.get("ref-type") == "bibr"


def _cite_different_works(first: Element, second: Element) -> bool:
    return _is_citation(first) and _is_citation(second) and first.get("rid") != second.get("rid")


def _table_rows(group: Element, rows: Iterable[Element]) -> list[list[TableCell]]:
    """The cells of *rows*, which stand in the row group (or table) *group*."""
    in_head = group.tag == "thead"
    return [
        [
            TableCell(
                _marked_line(cell),
                cell.get("colspan"),
                cell.get("rowspan"),
                in_head or cell.tag == "th",
                cell_indent("".join(cell.itertext()), cell.get("style")),
            )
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
    # The figure list has the image of a figure, and a supplementary file is named by its caption.
    unmarked = {"alternatives", *_IMAGE_TAGS} if elem.tag in {"fig", "supplementary-material"} else frozenset()
    for index, child in enumerate(children):
        if elem.tag == "table-wrap" and child.tag in _IMAGE_TAGS and elem.find(".//tr") is None:
            parts.append(f"\n{_TABLE_IMAGE_NOTICE}\n")
        elif child is not skip and child.tag not in unmarked:
            _render(child, parts)
        tail = _WHITESPACE_RE.sub(" ", child.tail or "")
        if not tail.strip() and index + 1 < len(children):
            # Citation fields may carry no punctuation or space between them.
            if child.tag in _PERSON_TAGS and children[index + 1].tag in _PERSON_TAGS:
                tail = ", "
            elif elem.tag in {"name", "string-name"}:
                tail = " "
            elif not tail and _cite_different_works(child, children[index + 1]):
                tail = joined_citations(parts, "".join(children[index + 1].itertext()))
        if tail:
            parts.append(tail)


def _labelled_block_text(elem: Element) -> str:
    label = elem.find("term" if elem.tag == "def-item" else "label")
    parts = RenderedParts()
    _render_content(elem, parts, skip=label)
    text = _clean_lines(parts)
    marker = inline_text(label) if label is not None else ""
    if elem.tag == "disp-formula":
        return f"{text} ({marker.strip('()')})" if text and marker else text
    if elem.tag == "def-item":
        return f"{marker}: {text}" if marker else text
    if elem.tag == "list-item":
        marker = marker or "-"
    if elem.tag == "fn":
        marker = footnote_mark(marker)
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
    """Text of one representation, the others repeat the same content; of a table, every panel."""
    tables = [text for table in elem.findall("table") if (text := _marked_text(table))]
    if tables:
        return "\n" + "\n".join(tables) + "\n"
    # MathML gives the symbols themselves, "≥" and not "\\ge". An image comes last: all it adds is a mark.
    preference = {"math": 0, "tex-math": 1, **dict.fromkeys(_IMAGE_TAGS, 3)}
    candidates = [child for child in elem if isinstance(child.tag, str)]
    for child in sorted(candidates, key=lambda node: preference.get(node.tag, 2)):
        parts: list[str] = []
        _render(child, parts)
        if text := _clean_lines(parts):
            return text
    return ""


def _image_mark(elem: Element) -> str:
    """What the author says the image shows, or else its file, which tells one symbol from another."""
    description = " ".join(filter(None, map(inline_text, elem.findall("alt-text"))))
    file = (elem.get(_XLINK_HREF) or elem.get("href") or "").rsplit("/", 1)[-1]
    return f"[image: {description}]" if description else f"[image {file}]" if file else "[image]"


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


def main_abstract(scope: Element) -> Element | None:
    """The full abstract; a teaser or key-points block only when nothing else exists."""
    abstracts = [node for node in _iter_main(scope) if node.tag == "abstract"]

    def rank(node: Element) -> int:
        kind = (node.get("abstract-type") or "").strip().lower()
        return 0 if not kind else 2 if kind in _SHORT_ABSTRACT_TYPES else 1

    return min(abstracts, key=rank, default=None)


def is_pdf_notice(text: str) -> bool:
    """Whether *text* is, as a whole, the sentence that some records have without a mark in place of their text."""
    return _PDF_NOTICE_RE.fullmatch(" ".join(text.split())) is not None


def is_licence_notice(text: str) -> bool:
    """Whether *text* is, as a whole, PMC's notice that the licence of a preprint does not allow a copy there."""
    return _LICENCE_NOTICE_RE.fullmatch(" ".join(text.split())) is not None


def _is_pdf_only(article: Element) -> bool:
    """Whether the source itself says that it has the text of the article only as a PDF."""
    return any(is_pdf_notice(element_text(body)) for body in article.findall("body")) or any(
        (node.tag == "sec" and (node.get("sec-type") or "").strip().lower() in _PDF_ONLY_SEC_TYPES)
        or (
            node.tag == "custom-meta"
            and node.findtext("meta-name") == "pmc-prop-pdf-only"
            and node.findtext("meta-value") == "yes"
        )
        for node in _iter_main(article)
    )


def has_body_text(article: Element) -> bool:
    """Whether the body holds text of the article, and not only figures, page images or a notice.

    Beside a text that is only in the PDF, some records have its list of abbreviations as their body.
    """
    beside_text = {*_IMAGE_TAGS, *({"def-list"} if _is_pdf_only(article) else ())}
    bodies = [(node, element_text(node)) for node in article.findall("body")]
    stack = [node for node, text in bodies if not (is_pdf_notice(text) or is_licence_notice(text))]
    stack += article.findall("floats-group")
    while stack:
        node = stack.pop()
        if (node.get("sec-type") or "").strip().lower() in _BACK_MATTER_SEC_TYPES | _PDF_ONLY_SEC_TYPES:
            continue
        # Figures and headings stand beside the content of a section.
        holds_sections = node.tag in {"body", "floats-group", "sec"}
        content = _BODY_CONTENT_TAGS | {"boxed-text", "sec"} if holds_sections else None
        for child in node:
            if not holds_sections and (child.tail or "").strip():
                return True
            if (
                isinstance(child.tag, str)
                and child.tag not in beside_text
                and (content is None or child.tag in content)
            ):
                stack.append(child)
        if not holds_sections and (node.text or "").strip():
            return True
    return False


def _abstract_sections(scope: Element) -> list[dict[str, Any]]:
    """The parts of an abstract that is an article of its own, each below the heading "Abstract"."""
    abstract = main_abstract(scope)
    if abstract is None:
        return []
    unheaded = _content_blocks(abstract, {}, _BODY_CONTENT_TAGS)
    parts = [
        _parse_section(sec, ("Abstract", *path), sec_types, {})
        for sec, path, sec_types in _iter_body_sections(abstract)
    ]
    return [*([_section("Abstract", unheaded)] if unheaded else []), *(part for part in parts if part)]


def _parse_abstract(scope: Element) -> str:
    abstract = main_abstract(scope)
    if abstract is None:
        return ""
    text = _marked_text(abstract)
    title = abstract.find("title")
    if title is not None and inline_text(title).lower() == "abstract":
        text = text.partition("\n")[2]
    return text


def _keywords(scope: Element) -> str:
    """The keywords of the authors, as Europe PMC's dialect ends the abstract with them.

    One line, in the first language given; a list of abbreviations or MeSH terms has its own, below its own heading.
    """
    found: dict[str, str] = {}
    for group in (node for node in _iter_main(scope) if node.tag == "kwd-group"):
        kind, title = (group.get("kwd-group-type") or "").strip(), _section_title(group).rstrip(": ")
        words = [text for word in group.iter("kwd") if (text := inline_text(word))]
        if words and _KEYWORD_TYPE_RE.match(kind):
            name = next((name for name in (title, kind.capitalize()) if _OTHER_KEYWORDS_RE.search(name)), "Keywords")
            found.setdefault(name, ("; " if any("," in word for word in words) else ", ").join(words))
    return "\n".join(f"{name}: {words}" for name, words in found.items())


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
    """One paragraph, list, table or box of a section, with the tables its text contains."""

    text: str
    tables: tuple[dict[str, Any], ...] = ()
    box: bool = False
    links: tuple[str, ...] = ()
    citations: Citations = ()


def _rows(table: Element) -> tuple[list[list[str]], list[float]]:
    """The cell texts of every row, merged cells expanded, and the level of each (see :func:`table_row_cells`)."""
    rows: list[list[str]] = []
    levels: list[float] = []
    for group in table.iter():
        if group.tag in _TABLE_ROW_PARENTS:
            for is_rows, children in groupby(group, key=lambda child: child.tag == "tr"):
                if is_rows:
                    cells, found = table_row_cells(_table_rows(group, children))
                    rows += [[unmarked(cell) for cell in row] for row in cells]
                    levels += found
    return rows, levels


def _table(wrap: Element) -> dict[str, Any]:
    """A table's text and rows, and the caption and heading rows that a continued part must repeat.

    A table of several panels also has the ``text`` and ``header`` of each: their columns differ.
    """
    text, citations = read_marks(_marked_text(wrap))
    tables = list(wrap.iter("table"))
    read = [_rows(table) for table in tables]
    found: dict[str, Any] = {
        "text": text,
        "citations": citations,
        "header": "",
        "rows": [row for rows, _ in read for row in rows],
        "row_levels": [level for _, levels in read for level in levels],
        "id": wrap.get("id", ""),
        "lead": wrap.get("lead", ""),
    }
    starts: list[int] = []
    end = 0
    for table in tables:
        rows = element_text(table)
        start = text.find(rows, end) if rows else -1
        if start < 0:
            return found
        starts.append(start)
        end = start + len(rows)
    if not starts:
        return found
    caption = text[: starts[0]]
    panels = []
    for table, start, stop in zip(tables, starts, [*starts[1:], len(text)], strict=True):
        heading = table.find("thead")
        headings = element_text(heading) if heading is not None else ""
        panels.append({"text": caption + text[start:stop].rstrip(), "header": (caption + headings).rstrip()})
    return {**found, "header": panels[0]["header"], **({"panels": panels} if len(panels) > 1 else {})}


def _content_blocks(
    container: Element, floating: dict[str, _Block], tags: frozenset[str] = _SECTION_CONTENT_TAGS
) -> list[_Block]:
    """Content placed directly under a section, in document order.

    A table or box kept in ``<floats-group>`` follows the first paragraph that cites
    it, as printed; it is then taken out of ``floating``.
    """
    blocks: list[_Block] = []
    for child in container:
        if child.tag == "boxed-text":
            blocks.extend(_content_blocks(child, floating, _BODY_CONTENT_TAGS))
        elif child.tag in tags or (
            (container.tag == "boxed-text" and child.tag in {"label", "caption", "title"})
            or (container.tag == "fn-group" and child.tag == "fn")
        ):
            links = tuple(name for xref in child.iter("xref") for name in (xref.get("rid") or "").split())
            text, citations = read_marks(_marked_text(child))
            tables = tuple(map(_table, child.iter("table-wrap")))
            blocks.append(_Block(text, tables, links=links, citations=citations))
            for cited in links:
                table = floating.get(cited)
                if table is not None:
                    blocks.append(table)
                    for key in [key for key, value in floating.items() if value is table]:
                        del floating[key]
    return [block for block in blocks if block.text]


def _floating_blocks(article: Element, body: Element) -> dict[str, _Block]:
    """Tables and boxes kept in ``<floats-group>``, by every id a citation may use."""
    floats = article.find("floats-group")
    if floats is None:
        return {}
    in_body = {node.get("id") for tag in ("table-wrap", "boxed-text") for node in body.iter(tag)}
    found: dict[str, _Block] = {}
    for position, node in enumerate(floats):
        if node.tag not in {"table-wrap", "table-wrap-group", "boxed-text"} or (node.get("id") or "") in in_body:
            continue
        text, citations = read_marks(_marked_text(node))
        if text:
            tables = tuple(map(_table, node.iter("table-wrap")))
            block = _Block(text, tables, node.tag == "boxed-text", citations=citations)
            ids = [value for inner in node.iter() if inner.tag == "table-wrap" and (value := inner.get("id"))]
            found.update(dict.fromkeys([node.get("id") or f"#{position}", *ids], block))
    return found


def _table_gaps(article: Element, parsed: dict[str, Any]) -> list[dict[str, Any]]:
    """The tables of the source with rows that no returned text holds, however they came to be left out."""
    texts = [parsed["abstract"], *(figure["caption_text"] for figure in parsed["figures"])]
    texts += [section["content"] for section in (*parsed["sections"], *parsed.get("back_matter", ()))]
    bare_texts = [_bare(text) for text in texts]
    gaps: list[dict[str, Any]] = []
    wrap: Element | None = None
    for node in _iter_main(article):
        if node.tag == "table-wrap":
            wrap = node
        elif node.tag == "table":
            rows = [cells for row in _own_rows(node) if any(cells := [inline_text(cell) for cell in _cells(row)])]
            rendered = element_text(node)
            is_printed = any(_bare(rendered) in text for text in bare_texts)
            if missing := _rows_missing(rows, rendered.split("\n")) if is_printed else len(rows):
                label = wrap.find("label") if wrap is not None and node in wrap.iter("table") else None
                name = inline_text(label).rstrip(". :") if label is not None else ""
                gaps.append({"table": name or "a table without a number", "missing": missing, "rows": len(rows)})
    return gaps


def _own_rows(group: Element) -> Iterator[Element]:
    """The rows of a table, without those of a table inside one of its cells."""
    for child in group:
        if child.tag == "tr":
            yield child
        elif child.tag in _TABLE_ROW_PARENTS:
            yield from _own_rows(child)


def _cells(row: Element) -> list[Element]:
    return [cell for cell in row if cell.tag in {"td", "th"}]


def _rows_missing(rows: list[list[str]], lines: list[str]) -> int:
    """How many source rows are not among the lines printed for the same table, in the same order.

    A printed line can hold more than its row, because merged cells are repeated in it, and two rows
    when the first only starts a label.
    """
    printed = [([_bare(cell) for cell in line.split(" | ")], _bare(line)) for line in lines]
    start = missing = 0
    for row in rows:
        cells = [text for cell in row if (text := _bare(cell))]
        for position in range(start, len(printed)):
            there, whole = printed[position]
            # A cell that holds a separator itself is split in the line.
            if all(
                cell in there or ("|" in raw and cell in whole)
                for cell, raw in zip(cells, filter(_bare, row), strict=True)
            ):
                start = position + ("".join(cells) == whole)
                break
        else:
            missing += 1
    return missing


def _bare(text: str) -> str:
    """The characters of a row, however its cells are separated."""
    return re.sub(rf"[\s|{COVERED_COLUMN}]", "", text)


def _section_title(sec: Element) -> str:
    title = sec.find("title")
    return inline_text(title) if title is not None else ""


def _parse_section(
    sec: Element, path: tuple[str, ...], sec_types: tuple[str, ...], floating: dict[str, _Block]
) -> dict[str, Any] | None:
    title = _section_title(sec)
    blocks = _content_blocks(sec, floating, _BODY_CONTENT_TAGS)
    if not title and not blocks:
        return None
    return _section(title, blocks, path=path, sec_types=sec_types)


def _parse_back_matter(article: Element, body: Element | None, floating: dict[str, _Block]) -> list[dict[str, Any]]:
    """Declarations, acknowledgements, footnotes and appendices that carry text."""
    back = article.find("back")
    repeated = body.iter("sec") if body is not None else ()
    copies = (sec for sec in repeated if (sec.get("sec-type") or "").strip().lower() in _BACK_MATTER_TITLES)
    stack: list[tuple[Element, tuple[str, ...], bool]] = [
        *((node, (), True) for node in reversed([*copies])),
        *((node, (), False) for node in reversed([*(back if back is not None else ())])),
    ]
    sections: dict[tuple[str, str], dict[str, Any]] = {}
    while stack:
        node, path, is_copy = stack.pop()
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
            # Two statements can both read "Not applicable."; only the converted dialect says one thing twice.
            if not (is_copy and any(content == section["content"] for _, content in sections)):
                sections.setdefault((title, section["content"]), section)
        stack.extend((child, (*path, title) if title else path, is_copy) for child in reversed(node))
    for title, text in _front_statements(article):
        # The name stands at the head of the text as printed, where a search finds it.
        bare = text.removeprefix(title).lstrip(": ")
        said = any(bare in section["content"] for section in sections.values())
        if not said and not any(title.casefold() == section["title"].casefold() for section in sections.values()):
            sections[title, text] = {"title": title, "content": text}
    funding = _first_in_main(article, "funding-statement")
    text = element_text(funding) if funding is not None else ""
    if text and not any("funding" in section["title"].lower() for section in sections.values()):
        # Many publishers state it in the front matter only. Where a note has the same words, it is that statement,
        # unless they do not name the support: "None." can be about anything.
        if _NAMES_SUPPORT_RE.search(text):
            sections = {key: section for key, section in sections.items() if section["content"] != text}
            if any(text in section["content"] for section in sections.values()):
                return list(sections.values())
        sections["Funding", text] = {"title": "Funding", "content": text}
    return list(sections.values())


def _front_statements(article: Element) -> Iterator[tuple[str, str]]:
    """The statements that some journals keep beside the authors' addresses, such as conflicts of interest.

    Each begins with its name in bold, or has its type as an attribute. A paragraph without either goes on with the
    one before it. Dates, addresses and the licence are left out: these are given elsewhere.
    """
    statements: dict[str, list[str]] = {}
    title = ""
    notes = _first_in_main(article, "author-notes")
    for node in notes if notes is not None else ():
        if node.tag not in {"p", "fn"}:
            title = ""
            continue
        kind = (node.get("fn-type") or node.get("content-type") or "").strip().lower()
        for number, paragraph in enumerate([node] if node.tag == "p" else node.findall("p")):
            text = element_text(paragraph)
            bold = paragraph.find("bold")
            leads = bold is not None and not (paragraph.text or "").strip()
            label = element_text(bold).strip() if leads and bold is not None else ""
            if label and (label.endswith(":") or text[len(label) :].lstrip().startswith(":")):
                title = label.rstrip(": ")
            elif kind and not number:
                title = _FRONT_STATEMENT_TYPES.get(kind, "")
            is_heading = len(text) < 40 and text.endswith(":")
            if title and text and not is_heading and not _NO_STATEMENT_RE.match(title):
                statements.setdefault(title, []).append(text)
    yield from ((name, "\n\n".join(texts)) for name, texts in statements.items())
    for meta in (node for node in _iter_main(article) if node.tag == "custom-meta"):
        name, value = (meta.findtext("meta-name") or "").strip(), meta.find("meta-value")
        if name.lower().startswith("data avail") and value is not None and (text := element_text(value)):
            yield name, text


def _section(
    title: str, blocks: list[_Block], *, path: tuple[str, ...] = (), sec_types: tuple[str, ...] = ()
) -> dict[str, Any]:
    """The shared section model; heading context is present only when the article states it."""
    citations: list[tuple[int, str]] = []
    before = 0
    for block in blocks:
        citations += shifted(block.citations, before)
        before += printed_length(block.text)
    context = {
        "citations": tuple(citations),
        "path": list(path),
        "sec_types": list(sec_types),
        "tables": [table for block in blocks for table in block.tables if table["text"]],
        "links": sorted({link for block in blocks for link in block.links}),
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
        for citation, known in _cited_works(ref):
            row = {"label": inline_text(label) if label is not None else "", "text": _citation_text(citation), **known}
            found.setdefault((row["label"], row["text"]), row)
    return list(found.values())


def _listed_works(article: Element) -> list[ListedWork]:
    """The entries of the reference lists as the text can cite them; one that holds several works stands for all.

    Cochrane reviews link the name of a study, the title of the nested list that holds its reports.
    """
    found: dict[str, ListedWork] = {}
    nodes = list(_iter_main(article))
    for position, ref in enumerate((node for node in nodes if node.tag == "ref"), start=1):
        label = ref.find("label")
        number = listed_name(inline_text(label)) if label is not None else ""
        ids = [node.get("id") or "" for node in (ref, *ref.iter("mixed-citation"), *ref.iter("element-citation"))]
        work = ListedWork(tuple(filter(None, ids)), number, _work_names(number or str(position), [ref]))
        # The converted dialect repeats the list inside <body>.
        found.setdefault(ids[0] or f"#{position}", work)
    works = list(found.values())
    for study in (inner for node in nodes if node.tag == "ref-list" for inner in node.findall("ref-list")):
        title, reports = study.find("title"), study.findall("ref")
        name = _STUDY_STATUS_RE.sub("", inline_text(title)) if title is not None else ""
        if name and reports and (link := study.get("id")):
            works.append(ListedWork((link,), None, _work_names(name, reports)))
    return works


def _work_names(name: str, refs: Sequence[Element]) -> tuple[str, ...]:
    """What stands for the works of *refs*, one entry or several, which the text cites as *name*."""
    # An entry can be a note without a citation.
    known = [[(work["pmid"], work["doi"]) for _, work in _cited_works(ref)] or [("", "")] for ref in refs]
    without = sum(("", "") in works for works in known)
    unknown = "no PMID" if without < 2 else f"no PMID, {without} entries"
    return tuple(
        dict.fromkeys(
            f"{name}:{pmid}" if pmid else f"{name} ({f'doi {doi}' if doi else unknown})"
            for works in known
            for pmid, doi in works
        )
    )


def _cited_works(ref: Element) -> Iterator[tuple[Element, dict[str, str]]]:
    """Each work of an entry, which may hold several (a, b, c), with its ``pmid`` and ``doi``.

    Both kinds of element repeat the same work. The readable one is given; an id can stand in the other one alone.
    """
    structured = ref.findall(".//element-citation")
    mixed = ref.findall(".//mixed-citation")
    same: dict[Element, Element] = {}
    if structured and mixed:
        for holder in ref.iter():
            pair = [holder.findall(tag) for tag in ("mixed-citation", "element-citation")]
            if all(len(found) == 1 for found in pair):
                same[pair[0][0]] = pair[1][0]
    for citation in mixed or structured:
        forms = [form for form in (citation, same.get(citation)) if form is not None]
        yield (
            citation,
            {
                kind: next((" ".join(found.split()) for form in forms if (found := _citation_id(form, kind, read))), "")
                for kind, read in (("pmid", try_normalize_pmid), ("doi", _linked_doi))
            },
        )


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


def _contributor_role(people: Element) -> str:
    """What the people named in a reference did when they are not its authors, such as "editors" of the book."""
    role = (people.get("person-group-type") or "").strip().lower()
    if role in {"", "author", "allauthors"}:
        return ""
    many = sum(node.tag in _PERSON_TAGS for node in people) > 1
    return f"{role}s" if many else role


def _citation_text(citation: Element) -> str:
    """One readable line; ``<element-citation>`` has fields but no punctuation, as some ``<mixed-citation>`` have."""
    has_fields = any(node.tag in {"article-title", "source", "year"} for node in citation)
    is_written_out = any((text or "").strip() for text in (citation.text, *(node.tail for node in citation)))
    if citation.tag != "element-citation" and (is_written_out or not has_fields):
        return inline_text(citation)

    def field(tag: str) -> str:
        return " ".join(filter(None, map(inline_text, citation.findall(tag))))

    named = [(_contributor_role(node), inline_text(node)) for node in citation if node.tag in _PEOPLE_TAGS]
    authors = [text for role, text in named if not role and text]
    # Some lists end in the word itself.
    others_named = [
        text if role.rstrip("s") in text.lower() else f"{text}, {role}" for role, text in named if role and text
    ]
    titles = [field(tag) for tag in _TITLE_TAGS]
    # A book in a series can have its title there only.
    container = "source" if field("source") else "series"
    if others_named and any(titles) and field(container):
        others_named[0] = f"In: {others_named[0]}"
    issue = field("issue")
    volume = field("volume") + (f"({issue})" if issue else "")
    pages = "-".join(filter(None, (field("fpage"), field("lpage")))) or field("elocation-id")
    imprint = ";".join(filter(None, (field("year"), volume)))
    used = {
        *_PEOPLE_TAGS,
        *_TITLE_TAGS,
        *(container, "year", "volume", "issue", "fpage", "lpage", "elocation-id"),
    }
    # The PMID and DOI are returned as their own fields.
    others = [
        inline_text(node)
        for node in citation
        if node.tag not in used and node.get("pub-id-type") not in {"pmid", "doi"}
    ]
    pieces = [
        ", ".join(authors),
        *titles,
        *others_named,
        field(container),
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
        # The address that NCBI puts before the statement is the url above.
        "text": (" ".join(map(inline_text, license_elem.findall("license-p"))) or inline_text(license_elem))[:500],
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
    title, text = _marked_caption(fig_elem)
    return unmarked(title), unmarked(text)


def _marked_caption(fig_elem: Element) -> tuple[str, str]:
    title = ""
    paragraphs: list[Element] = []
    caption_elem = fig_elem.find("caption")
    if caption_elem is not None:
        title_elem = caption_elem.find("title")
        title = _marked_line(title_elem) if title_elem is not None else ""
        paragraphs.extend(caption_elem.findall("p"))
    paragraphs.extend(fig_elem.findall("p"))
    return title, " ".join(filter(None, map(_marked_line, paragraphs)))


def graphic_references(elem: Element) -> list[str]:
    """The image files of an element: each of its graphics, or of several versions the full image."""

    def files(path: str, order: Callable[[Element], int] = lambda _: 0) -> list[str]:
        nodes = sorted(elem.findall(path), key=order)
        return list(dict.fromkeys(filter(None, ((node.get(_XLINK_HREF) or node.get("href")) for node in nodes))))

    ranks = {"image": 0, "thumb": 2}
    return (
        files("graphic") or files("alternatives/graphic", lambda node: ranks.get(node.get("content-type", ""), 1))[:1]
    )


def loose_image(file: str, lead: str = "") -> dict[str, Any]:
    """An image that stands in the text without a figure around it, named as the mark in the text names it."""
    return {
        "figure_id": "",
        "label": f"Image {file.rsplit('/', 1)[-1]}".strip(),
        "caption_title": None,
        "caption_text": "[an image without a figure and caption of its own]",
        "graphic_hrefs": [file] if file else [],
        "loose": True,
        **({"lead": lead} if lead else {}),
    }


def _is_captioned_group(node: Element) -> bool:
    """A ``<fig-group>`` with a label or caption for the figures in it."""
    return node.tag == "fig-group" and any(inline_text(child) for child in node if child.tag in {"label", "caption"})


def figure_row(elem: Element, label: str = "", images: Sequence[str] = ()) -> dict[str, Any] | None:
    """What the figure list says of *elem*, with *label* instead of its own and *images* besides its own."""
    label = label or _label(elem)
    marked_title, marked_caption = _marked_caption(elem)
    caption_title, caption_text = unmarked(marked_title), unmarked(marked_caption)
    if not re.search(r"\w", caption_text):
        caption_text = ""
    images = list(dict.fromkeys([*graphic_references(elem), *images]))
    if not (label or images or caption_title or caption_text):
        return None
    cited = read_marks(f"{marked_title} {marked_caption}")[1]
    return {
        "figure_id": elem.get("id", ""),
        "label": label,
        "caption_title": caption_title or None,
        "caption_text": caption_text,
        "graphic_hrefs": images,
        **({"citations": cited} if cited else {}),
        **({"lead": lead} if (lead := elem.get("lead")) else {}),
    }


def read_figures(nodes: Iterable[Element]) -> list[dict[str, Any]]:
    """The labels, captions and images of the figures among *nodes*, which stand in document order.

    One figure can be a ``<fig-group>`` of images that have at most a letter each: these are one row. When the
    figures of a group have captions or labels of their own, the caption of the group is a row before them, with
    their labels as its ``parts``. A captioned group inside a group is one of these parts.
    """
    figures: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    in_a_row: set[Element] = set()
    # What the group of a figure gives it: a better label, the words before the group, and where the caption is.
    given: dict[Element, tuple[str, str, str]] = {}
    for node in nodes:
        is_group = _is_captioned_group(node)
        if node in in_a_row or not (is_group or node.tag == "fig") or node.get("id", "") in seen_ids:
            continue
        seen_ids.update(filter(None, [node.get("id")]))
        label, lead, place = given.get(node, ("", "", ""))
        lead = node.get("lead") or lead
        inner = list(_members(node)) if is_group else []
        if is_group and all(fig.tag == "fig" and _is_panel(fig) for fig in inner):
            in_a_row.update(inner)
            row = figure_row(node, label, [name for fig in inner for name in graphic_references(fig)])
        else:
            label = label or _label(node)
            names = [_member_label(label, fig, number, len(inner)) for number, fig in enumerate(inner, 1)]
            row = figure_row(node, label or " to ".join(filter(None, [*names[:1], *names[1:][-1:]])))
            if row and names:
                row["parts"] = names
                place_of = f"[caption under {row['label']}]"
                given.update((fig, (name, lead, place_of)) for fig, name in zip(inner, names, strict=True))
        if row is None:
            continue
        if place and not (row["caption_title"] or row["caption_text"]):
            row["caption_text"] = place
        if lead and "lead" not in row:
            row["lead"] = lead
        figures.append(row)
    return figures


def _label(elem: Element) -> str:
    label = elem.find("label")
    return inline_text(label) if label is not None else ""


def _members(group: Element) -> Iterator[Element]:
    """The figures of a group, and the captioned groups in it, which have the figures below them."""
    for child in group:
        is_group = _is_captioned_group(child)
        if is_group or child.tag == "fig":
            yield child
        if not is_group:
            yield from _members(child)


def _is_panel(fig_elem: Element) -> bool:
    """Whether a figure of a group is only an image, perhaps with its letter, and the group has the caption."""
    return all(map(_PANEL_MARK_RE.fullmatch, (_label(fig_elem), " ".join(figure_caption(fig_elem)))))


def _member_label(group: str, fig_elem: Element, number: int, count: int) -> str:
    """The label of one figure of a group, which must say more than its letter."""
    own = _label(fig_elem)
    if not group or not _PANEL_MARK_RE.fullmatch(own):
        return own
    return f"{group} {own or f'(image {number} of {count})'}"


def _parse_figures(article: Element) -> list[dict[str, Any]]:
    """The figures of the main article, then the images loose in its text."""
    return read_figures(_iter_main(article)) + [
        loose_image(image.get(_XLINK_HREF) or image.get("href") or "", image.get("lead", ""))
        for image in _loose_images(article)
    ]


__all__ = [
    "element_text",
    "figure_caption",
    "figure_row",
    "graphic_references",
    "has_body_text",
    "inline_text",
    "is_pdf_notice",
    "loose_image",
    "main_abstract",
    "parse_jats_article",
    "read_figures",
]
