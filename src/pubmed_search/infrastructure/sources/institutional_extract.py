"""Whether a publisher page holds the article, and the text of one that does.

Used by the institutional direct/EZproxy fetch path. Tries trafilatura when
available (best results across Elsevier, Wiley, Springer, Nature, etc.) and
falls back to a conservative stdlib parser so the feature still works in
minimal installs.

A DOI often leads to a page with only the abstract, and such a page is easily
longer than any plain length limit. :func:`read_page` therefore looks for the
article body itself: running text below the title that is neither the abstract
(by its heading, or because the page's metadata says so) nor under a heading such
as "References" or "Cited by". A page that shows some text but not enough to be
sure is called undecided, not an abstract.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from itertools import takewhile
from typing import Literal

logger = logging.getLogger(__name__)


_MIN_TEXT_LENGTH = 500  # below this, treat extraction as failed
_MAX_HTML_BYTES = 8 * 1024 * 1024  # hard cap for safety
PROBE_BYTES = 96 * 1024  #: paywall and login phrases are looked for in the first 96KB

#: What a page says that sells the article. Open articles have such links too, so this alone decides nothing.
_PAYWALL_PHRASES: tuple[str, ...] = (
    "purchase access",
    "purchase pdf",
    "buy this article",
    "subscribe to access",
    "subscribe to read",
    "sign in to read",
    "institutional access required",
    "your institution does not have access",
    "access through your institution",
    "you do not currently have access",
    "this article is available to subscribers",
    "rent or purchase",
    "register for free access",
)

#: Running text outside its abstract that leaves no doubt about an article. Some short ones have less; the
#: longest text beside an abstract was 2,800 characters.
_MIN_BODY_LENGTH = 4000
#: Running text of a letter: a page with a title, a reference list and no abstract. Of those saved, the shortest
#: had 1,600 characters.
_MIN_LETTER_LENGTH = 1500
#: The same for one that opens with "To the Editor", in however many paragraphs: no abstract begins so.
_MIN_ADDRESSED_LETTER_LENGTH = 1000
#: Running text that a page with only an abstract still has beside it: a caption, an appeal for donations.
_MAX_BESIDE_ABSTRACT = 1000
#: Shorter blocks are labels, buttons and table cells.
_MIN_PARAGRAPH_LENGTH = 80
#: Sections with less running text are menus and notices.
_MIN_SECTION_LENGTH = 300
#: A heading of fewer characters that is only a part of the title may be the name of a section.
_MIN_TITLE_LENGTH = 20
#: Paragraphs of an article without section names or references, as an editorial.
_MIN_PARAGRAPHS = 3
#: Of the words of running text, the share that begins with a small letter; names and addresses have less.
_MIN_SMALL_WORDS = 0.5

_NUMBERING = r"(?:[\divx]+[.)]?\s+)?"
_BODY_HEADING = re.compile(
    _NUMBERING
    + r"(?:introdu|einleitung|background|hintergrund|m[eé]t[ho]+d|metod|results?\b|r[eé]sulta|ergebnis|findings"
    r"|discus|diskussion|conclu|comment$|case (?:report|presentation|description|series)"
    r"|(?:patients?|materials?|subjects?|participants?|experimental|study|data)\b.{0,30}\b(?:methods?|design|procedures?))",
    re.IGNORECASE,
)
#: A paragraph of an abstract that is divided by labels, not headings: "Objective: To assess ...".
_LABELLED = re.compile(
    r"(?:aims?|objectives?|purpose|background|design|setting|data (?:sources?|extraction|synthesis)|study selection|methods?"
    r"|(?:materials|patients) and methods|results?|findings|conclusions?|interpretation)\s?:\s",
    re.IGNORECASE,
)
#: How a letter opens.
_SALUTATION = re.compile(
    r"(?:dear|to the) (?:\w+[ -]){0,2}editors?\b|(?:dear )?sirs?\b(?: or madam)?\s?[,:.–—-]|editor\s?[,:–—]"
    r"|in (?:reply|response)\s?[:.–—]",
    re.IGNORECASE,
)
#: Where a page cuts a long title short: "Mobile health at critical moments: how bold is... : Name of the journal".
_TITLE_CUT = re.compile(r"\.{3}|…")
#: What may follow the name of a section: a count, a note mark, a colon.
_END = r"[\W\d]*$"
_REFERENCES_HEADING = re.compile(
    _NUMBERING
    + r"(?:(?:(?:cited |list of |selected )?references?(?: (?:list|cited|and (?:further reading|notes)))?|literature(?: cited)?"
    r"|works cited|literatur(?:verzeichnis)?)" + _END + r"|bibliograph(?:y|ie)|refer[eê]nci|参考文献)",
    re.IGNORECASE,
)
_ABSTRACT_HEADING = re.compile(
    r"(?:(?:structured |graphical |visual |video )?abstract\b|(?:plain|lay)\b.{0,20}\bsummary|(?:executive |article )?summary"
    + _END
    + r"|extract"
    + _END
    + r"|(?:article |first[- ]page )?preview"
    + _END
    + r"|synopsis|resum[eo]"
    + _END
    + r"|r[eé]sum[eé]"
    + _END
    + r"|zusammenfassung|kurzfassung|摘要)",
    re.IGNORECASE,
)
#: What some pages of letters and corrections say in place of an abstract.
_NO_ABSTRACT = re.compile(
    r"(?:an |the )?abstract is not available|(?:there is )?no abstract (?:is )?available", re.IGNORECASE
)
#: Headings of what a page shows beside the article, with everything below them. The words that also begin the
#: name of a section, as "Data" or "Response", count only with what makes them a heading of this kind.
_SIDE_HEADING = re.compile(
    r"highlights|abbreviations|key ?words|key (?:points|messages|findings)|plain language|graphical|significance(?: statement)?"
    + _END
    + r"|cit(?:ed (?:by|in)|ing|ations?)\b|cite\b|how to cite|related (?:articles?|content|papers?|links|topics?|reading|information|resources|research)"
    r"|recommended|similar (?:articles?|content|papers?)|supplement|supporting information|acknowledg"
    r"|authors?\b(?!.*\b(?:response|reply))|contribut(?:ors?|ions?)\b|affiliat"
    r"|(?:funding|financ\w+)(?: (?:support|sources?|statement|information|disclosures?|interests?|and\b.*))?"
    + _END
    + r"|conflicts? of|conflicting|competing|disclosures?\b|declarations?\b"
    r"|ethic(?:s|al)?(?: (?:statements?|approval|declarations?|compliance|and\b.*))?"
    + _END
    + r"|data (?:availability|access|sharing|and materials?|archiv|deposit)|(?:availability of|associated) data"
    r"|rights|permissions|about (?:this|the|us)|about"
    + _END
    + r"|comments?\b.*(?:article|\()|open peer|peer review|review(?:er)? (?:report|status)|responses?(?: to this.*)?"
    + _END
    + r"|(?:alt)?metrics|article (?:information|info|history|metrics|notes|usage|contents|menu|tools)|share(?: (?:this|article|link|on)\b.*)?"
    + _END
    + r"|save (?:article|this|to)|download|figures"
    + _END
    + r"|tables"
    + _END
    + r"|footnote|(?:contributor |publisher.?s )?notes?"
    + _END
    + r"|amend|revised|privacy|your (?:privacy|details)|cookie|subscri|publication history|copyright|licen[cs]e|submission|expert (?:judgment|opinion of)|more from|most (?:read|popular|cited)"
    r"|search(?: (?:for|in|this|site|results)\b.*)?"
    + _END
    + r"|statements"
    + _END
    + r"|log ?in|sign in|(?:get |full |check )?access(?: (?:options|this|the (?:article|full)|through|provided)\b.*)?"
    + _END
    + r"|terms",
    re.IGNORECASE,
)
#: Headings of a figure or table in the middle of a section.
_FLOAT_HEADING = re.compile(r"(?:fig(?:ure|\.)?|tab(?:le|\.)?|box|scheme)\s*\S*\d", re.IGNORECASE)
_HEADING_TAG = re.compile(r"h[1-6]")
_BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "body",
        "button",
        "caption",
        "dd",
        "details",
        "dialog",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "select",
        "summary",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "title",
        "tr",
        "ul",
    }
)
#: What never holds the running text of an article.
_ASIDE_TAGS = frozenset({"aside", "button", "figure", "footer", "nav", "ol", "select", "textarea", "ul"})
_UNSEEN_TAGS = frozenset({"head", "noscript", "script", "style", "svg", "template"})


def _decode(html_bytes: bytes) -> str:
    if not html_bytes:
        return ""
    capped = html_bytes[:_MAX_HTML_BYTES]
    for encoding in ("utf-8", "latin-1"):
        try:
            return capped.decode(encoding)
        except UnicodeDecodeError:
            continue
    return capped.decode("utf-8", errors="replace")


def _extract_via_trafilatura(html_text: str, base_url: str) -> tuple[str | None, str | None]:
    """Return (text, title) using trafilatura, or (None, None) if unavailable."""
    try:
        import trafilatura  # type: ignore[import-not-found]
    except ImportError:
        return None, None

    try:
        extracted = trafilatura.extract(
            html_text,
            url=base_url,
            include_comments=False,
            include_tables=True,
            favor_recall=True,
        )
        if not extracted or len(extracted) < _MIN_TEXT_LENGTH:
            return None, None
        title: str | None = None
        try:
            metadata = trafilatura.extract_metadata(html_text)
            if metadata is not None:
                title = getattr(metadata, "title", None)
        except Exception:
            title = None
        return extracted, title
    except Exception as exc:
        logger.warning("trafilatura extraction failed (%s)", type(exc).__name__)
        return None, None


class _TextOnlyParser(HTMLParser):
    """Fallback stdlib extractor — strip scripts/styles, collect visible text."""

    _SKIP_TAGS = {"script", "style", "noscript", "head", "nav", "footer", "aside", "form"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._title_parts: list[str] = []
        self._in_title = False
        self._chunks: list[str] = []

    def _separate(self, tag: str) -> None:
        # A link or italics in a sentence must not cut it in two; the cells of a table row stay together.
        if tag in {"td", "th"}:
            self._chunks.append(" ")
        elif tag in _BLOCK_TAGS or tag == "br":
            self._chunks.append("\n")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._separate(tag)
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        self._separate(tag)
        if tag in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
            return
        if self._skip_depth > 0:
            return
        self._chunks.append(re.sub(r"\s+", " ", data))

    @property
    def title(self) -> str | None:
        joined = " ".join(part.strip() for part in self._title_parts if part.strip())
        return joined or None

    @property
    def text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self._chunks).split("\n"))
        return "\n".join(filter(None, lines))


@dataclass(frozen=True, slots=True)
class PageReading:
    """What a publisher page shows.

    Attributes:
        prose: Characters of running text, the abstract included.
        shows: The article, only its abstract or a preview, some text that may or may not be the whole
            article, or no text at all.
        sells_access: Whether the page offers the article for sale, as some do for articles they show.
    """

    prose: int
    shows: Literal["article", "abstract", "undecided", "nothing"]
    sells_access: bool = False


@dataclass(slots=True)
class _Section:
    """The running text between two headings; *kind* says whether it belongs to the article body."""

    kind: Literal["body", "abstract", "side"] = "body"
    paragraphs: list[tuple[int, bool]] = field(default_factory=list)
    """The length of each, and whether it is called the abstract, by itself or by the metadata of the page."""


def _words(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def _is_running_text(text: str) -> bool:
    """Whether a block is made of sentences, not of names, addresses or titles."""
    first_letters = [word[0] for word in re.findall(r"[^\W\d_]+", text)]
    cased = [letter for letter in first_letters if letter.isupper() or letter.islower()]
    return sum(map(str.islower, cased)) >= _MIN_SMALL_WORDS * len(cased)


class _OutlineParser(HTMLParser):
    """Divides the running text of a page into what belongs to the article body and what stands beside it."""

    _TITLE_FIELDS = frozenset({"citation_title", "dc.title", "og:title"})
    _ABSTRACT_FIELDS = frozenset(
        {"citation_abstract", "dc.description", "dcterms.abstract", "description", "og:description"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.prose = 0
        self.has_references = False
        self.body_names: set[str] = set()
        self._labels: set[str] = set()
        self.sections = [_Section()]
        self._titles: list[str] = []
        self._title_openings: list[str] = []
        self._addresses_editor = False
        self._abstracts: list[str] = []
        self._title_seen = False
        self._depth: dict[str, int] = {}
        self._pieces: list[str] = []
        self._link_chars = 0
        self._in_link = False
        self._in_page_title = False
        self._side_level = 0  # of the heading whose section is no part of the body; 0 outside of one

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "meta":
            self._note_metadata({key: value or "" for key, value in attrs})
        if tag in _BLOCK_TAGS:
            self._end_block()
        if tag in _ASIDE_TAGS or tag in _UNSEEN_TAGS:
            self._depth[tag] = self._depth.get(tag, 0) + 1
        elif tag == "a":
            self._in_link = True
        elif tag == "title":
            self._in_page_title = not self._depth.get("svg")

    def handle_endtag(self, tag: str) -> None:
        if _HEADING_TAG.fullmatch(tag):
            self._heading(self._take_block()[0], int(tag[1]))
        elif tag in _BLOCK_TAGS:
            self._end_block()
        if self._depth.get(tag):
            self._depth[tag] -= 1
        elif tag == "a":
            self._in_link = False
        elif tag == "title":
            self._in_page_title = False

    def handle_data(self, data: str) -> None:
        if self._in_page_title:
            self._note_title(data)
        elif not any(self._depth.get(tag) for tag in _UNSEEN_TAGS):
            self._pieces.append(data)
            self._link_chars += len(data.strip()) if self._in_link else 0

    def close(self) -> None:
        super().close()
        self._end_block()

    def _note_metadata(self, attributes: dict[str, str]) -> None:
        names = {attributes.get("name", "").casefold(), attributes.get("property", "").casefold()}
        content = attributes.get("content", "")
        if not _words(content):
            return
        if names & self._TITLE_FIELDS:
            self._note_title(content)
        elif names & self._ABSTRACT_FIELDS:
            self._abstracts.append(_words(content))

    def _note_title(self, title: str) -> None:
        self._titles.append(_words(title))
        opening, *cut = _TITLE_CUT.split(title, maxsplit=1)
        if cut and len(_words(opening)) >= _MIN_TITLE_LENGTH:
            self._title_openings.append(_words(opening))

    def _take_block(self) -> tuple[str, int]:
        text, link_chars = " ".join("".join(self._pieces).split()), self._link_chars
        self._pieces, self._link_chars, self._in_link = [], 0, False
        return text, link_chars

    def _end_block(self) -> None:
        text, link_chars = self._take_block()
        if any(self._depth.get(tag) for tag in _ASIDE_TAGS):
            return
        if len(text) >= _MIN_PARAGRAPH_LENGTH:
            if link_chars < len(text) / 2 and _is_running_text(text) and not _NO_ABSTRACT.match(text):
                self._add_paragraph(text)
        elif text and len(text) <= _MIN_PARAGRAPH_LENGTH / 2:
            # Some journals set their section names as plain text.
            self._note_name(text)

    def _add_paragraph(self, text: str) -> None:
        self.prose += len(text)
        if label := _LABELLED.match(text):
            self._labels.add(label[0].casefold())
        if self._title_seen and self.sections[-1].kind == "body" and _SALUTATION.match(text):
            self._addresses_editor = True
        # Not every page puts a heading over its abstract, but most repeat it in their metadata.
        declared = text.casefold().startswith(("abstract:", "abstract.")) or any(
            _words(text) in abstract for abstract in self._abstracts
        )
        self.sections[-1].paragraphs.append((len(text), declared))

    def _body(self) -> tuple[list[int], bool]:
        """The lengths of the paragraphs of the article body, and whether the page shows an abstract."""
        sections = [section.paragraphs for section in self.sections if section.kind == "body"]
        texts = [paragraph for section in sections for paragraph in section]
        before = [chars for chars, _ in takewhile(lambda text: not text[1], texts)]
        after = [chars for chars, _ in takewhile(lambda text: not text[1], reversed(texts))]
        # The metadata of some editorials repeats paragraphs from the middle or end of the text: that is no abstract.
        has_run = (
            sum(before) < _MAX_BESIDE_ABSTRACT
            and len(before) < len(texts)
            and all(declared for _, declared in texts[len(before) : len(texts) - len(after)])
        )
        body = [[chars for chars, declared in section if not (declared and has_run)] for section in sections]
        abstracts = [
            [chars for chars, _ in section.paragraphs] for section in self.sections if section.kind == "abstract"
        ]
        # A letter may go on without a heading below its abstract; so much text is no abstract.
        body += [section for section in abstracts if sum(section) >= _MIN_BODY_LENGTH]
        has_abstract = has_run or any(0 < sum(section) < _MIN_BODY_LENGTH for section in abstracts)
        return [chars for section in body if sum(section) >= _MIN_SECTION_LENGTH for chars in section], has_abstract

    def _note_name(self, name: str) -> None:
        if _REFERENCES_HEADING.match(name):
            self.has_references = True
        elif _BODY_HEADING.match(name):
            self.body_names.add(name.casefold())

    def _is_title(self, name: str) -> bool:
        """Whether a heading is the title of the article, which can begin with any word: "Access to care", "Data ..."."""
        words = _words(name)
        return any(
            words == title or (len(words) >= _MIN_TITLE_LENGTH and words in title) for title in self._titles
        ) or any(map(words.startswith, self._title_openings))

    def _heading(self, name: str, level: int) -> None:
        if not name or _FLOAT_HEADING.match(name) or any(self._depth.get(tag) for tag in ("aside", "footer", "nav")):
            return
        if self._is_title(name):
            self._side_level = 0
            if not self._title_seen:
                # Above the title there are menus and notices.
                self._title_seen = True
                self.sections.clear()
            self.sections.append(_Section())
            return
        if self._side_level and level > self._side_level:
            # A part of the abstract, or an article in a list of others; the reference list may stand here too.
            self.has_references |= _REFERENCES_HEADING.match(name) is not None
            self.sections.append(_Section(self.sections[-1].kind))
            return
        self._note_name(name)
        kind: Literal["body", "abstract", "side"] = "body"
        if _ABSTRACT_HEADING.match(name):
            # Below the body it is the summary of an article or a box of keywords, and shows no abstract.
            kind = "abstract" if sum(self._body()[0]) < _MAX_BESIDE_ABSTRACT else "side"
        elif not _BODY_HEADING.match(name) and (_REFERENCES_HEADING.match(name) or _SIDE_HEADING.match(name)):
            kind = "side"
        self._side_level = 0 if kind == "body" else level
        self.sections.append(_Section(kind))

    def shows(self, *, sells_access: bool = False) -> Literal["article", "abstract", "undecided", "nothing"]:
        body, has_abstract = self._body()
        # Editorials, letters and comments have neither sections nor references, and no abstract either.
        plain = self._title_seen and (
            sum(body) >= 2 * _MIN_BODY_LENGTH or (not has_abstract and len(body) >= _MIN_PARAGRAPHS)
        )
        if sum(body) >= _MIN_BODY_LENGTH and (self.has_references or len(self.body_names) > 1 or plain):
            return "article"
        # Many letters are shorter. Sections in so little text are those of an abstract that no heading names.
        addressed = self._addresses_editor and not has_abstract
        letter = (
            (plain or addressed)
            and self.has_references
            and sum(body) >= (_MIN_ADDRESSED_LETTER_LENGTH if addressed else _MIN_LETTER_LENGTH)
            and max(len(self.body_names), len(self._labels)) < 2
        )
        if letter and not sells_access:
            return "article"
        if self.prose < _MIN_TEXT_LENGTH:
            return "nothing"
        if has_abstract and sum(body) < _MAX_BESIDE_ABSTRACT:
            return "abstract"
        return "abstract" if sells_access and not letter and sum(body) < _MIN_BODY_LENGTH else "undecided"


def _sells_access(html_bytes: bytes) -> bool:
    text = html_bytes[:PROBE_BYTES].decode("utf-8", errors="ignore").lower()
    return any(phrase in text for phrase in _PAYWALL_PHRASES)


def read_page(html_bytes: bytes) -> PageReading:
    """Judge by its headings, metadata and running text whether a publisher page holds the article."""
    parser = _OutlineParser()
    sells_access = _sells_access(html_bytes)
    try:
        parser.feed(_decode(html_bytes))
        parser.close()
    except Exception as exc:
        logger.warning("HTML outline failed (%s)", type(exc).__name__)
        return PageReading(0, "nothing", sells_access)
    return PageReading(parser.prose, parser.shows(sells_access=sells_access), sells_access)


def _extract_via_stdlib(html_text: str) -> tuple[str | None, str | None]:
    parser = _TextOnlyParser()
    try:
        parser.feed(html_text)
    except Exception as exc:
        logger.warning("stdlib HTML parse failed (%s)", type(exc).__name__)
        return None, None
    text = parser.text
    if len(text) < _MIN_TEXT_LENGTH:
        return None, parser.title
    return text, parser.title


def extract_fulltext(html_bytes: bytes, base_url: str) -> dict[str, str] | None:
    """Extract title + readable text from publisher HTML.

    Returns a dict with ``title`` and ``text`` keys, or ``None`` when the
    extracted body is below ``_MIN_TEXT_LENGTH`` (treated as paywall/landing
    stub rather than fulltext).
    """
    html_text = _decode(html_bytes)
    if not html_text:
        return None

    text, title = _extract_via_trafilatura(html_text, base_url)
    if not text:
        text, fallback_title = _extract_via_stdlib(html_text)
        title = title or fallback_title
    if not text:
        return None

    return {
        "title": (title or "").strip(),
        "text": text,
    }
