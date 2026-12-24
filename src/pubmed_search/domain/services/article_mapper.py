"""Mapping helpers from source-specific payloads to UnifiedArticle.

Design:
    This module isolates normalization of heterogeneous provider payloads into
    the shared UnifiedArticle entity. Each mapper should translate source quirks
    without leaking provider-specific shapes into the rest of the application.

Maintenance:
    When a source schema changes, update only its mapper function and preserve
    the normalized entity contract. Avoid adding network calls or persistence
    logic here so the mapping layer stays deterministic and easy to test.
"""

from __future__ import annotations

import contextlib
import html
import re
from datetime import date
from typing import Any

from pubmed_search.domain.entities.article import (
    _DATE_PARTS_FULL,
    ArticleType,
    Author,
    CitationMetrics,
    OpenAccessLink,
    OpenAccessStatus,
    SourceMetadata,
    UnifiedArticle,
    _parse_pubmed_date,
)
from pubmed_search.domain.services.mathml import plain_formulas
from pubmed_search.domain.services.study_design import BASIS_PUBLICATION_TYPE, classify_study_design
from pubmed_search.domain.value_objects.article_identifiers import preprint_server_for_doi, try_normalize_pmcid
from pubmed_search.shared.article_identity import plain_title


def _authors(value: Any) -> list[Author]:
    """Normalize optional author lists and single author records consistently."""
    if isinstance(value, (str, dict)):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [Author.from_dict(item) for item in value if isinstance(item, (str, dict)) and item]


# PubMed publication types are classified with the study-design precedence
# (notices and protocols outrank the design they carry). Designs without an
# ArticleType counterpart fall back to "Journal Article" when indexed.
_PUBMED_DESIGN_ARTICLE_TYPES: dict[str, ArticleType] = {
    "systematic_review_meta_analysis": ArticleType.META_ANALYSIS,
    "meta_analysis": ArticleType.META_ANALYSIS,
    "systematic_review": ArticleType.SYSTEMATIC_REVIEW,
    "rct": ArticleType.RANDOMIZED_CONTROLLED_TRIAL,
    "clinical_trial": ArticleType.CLINICAL_TRIAL,
    "case_report": ArticleType.CASE_REPORT,
    "scoping_review": ArticleType.REVIEW,
    "review": ArticleType.REVIEW,
    "editorial": ArticleType.EDITORIAL,
    "comment": ArticleType.COMMENT,
    "letter": ArticleType.LETTER,
    "preprint": ArticleType.PREPRINT,
    "notice": ArticleType.OTHER,
}


def _pubmed_authors(data: dict[str, Any]) -> list[Author]:
    """Add family and given names from ``authors_full`` to PubMed author names.

    ``authors`` holds "Last Fore" strings that do not show where the surname
    ends. ``full_name`` keeps that string, so ``display_name`` is unchanged.
    """
    authors = _authors(data.get("authors"))
    details = data.get("authors_full")
    if not isinstance(details, list) or len(details) != len(authors):
        return authors
    for author, detail in zip(authors, details, strict=True):
        if isinstance(detail, dict) and detail.get("last_name") and not author.family_name:
            author.family_name = str(detail["last_name"])
            author.given_name = str(detail.get("fore_name") or " ".join(str(detail.get("initials") or ""))) or None
    return authors


def _pubmed_publication_types(data: dict[str, Any]) -> list[str]:
    """Return the record's PubMed ``PublicationType`` values in order."""
    raw = data.get("publication_types") or data.get("article_type")
    values = [raw] if isinstance(raw, str) else raw if isinstance(raw, (list, tuple)) else []
    return [value.strip() for value in values if isinstance(value, str) and value.strip()]


def _pubmed_article_type(publication_types: list[str], *, title: object = None, abstract: object = None) -> ArticleType:
    """Map PubMed publication types onto the shared ArticleType vocabulary.

    The title and abstract count only where they contradict an indexed design:
    a "Randomized Clinical Trial" filed under Case Reports.
    """
    if not publication_types:
        return ArticleType.UNKNOWN
    design = classify_study_design(
        publication_types,
        title=title if isinstance(title, str) else None,
        abstract=abstract if isinstance(abstract, str) else None,
    )
    if (
        design.basis == BASIS_PUBLICATION_TYPE or design.indexed_publication_types
    ) and design.key in _PUBMED_DESIGN_ARTICLE_TYPES:
        return _PUBMED_DESIGN_ARTICLE_TYPES[design.key]
    if any(value.casefold() == "journal article" for value in publication_types):
        return ArticleType.JOURNAL_ARTICLE
    return ArticleType.UNKNOWN


def article_from_pubmed(data: dict[str, Any]) -> UnifiedArticle:
    """Create UnifiedArticle from PubMed search/detail data."""
    authors = _pubmed_authors(data)

    pub_date = None
    year = None
    if data.get("pub_date"):
        year, pub_date = _parse_pubmed_date(data["pub_date"])
    if not year and data.get("year"):
        with contextlib.suppress(ValueError, TypeError):
            year = int(data["year"])

    # The NCBI parser emits ``publication_types`` and ``pmc_id``; ``article_type``
    # and ``pmc`` are older/normalized spellings (Europe PMC sets ``pmc``).
    article_type = _pubmed_article_type(
        _pubmed_publication_types(data), title=data.get("title"), abstract=data.get("abstract")
    )
    title = plain_title(data.get("title", "Unknown Title"))
    journal = data.get("journal") or data.get("fulljournalname")
    # A book row repeats the book title as its journal; a whole book has no container.
    whole_book = bool(data.get("book_accession")) and title == journal
    if article_type == ArticleType.UNKNOWN and data.get("book_accession"):
        article_type = ArticleType.OTHER if whole_book else ArticleType.BOOK_CHAPTER
    pmc = _normalize_pmc_identifier(data.get("pmc") or data.get("pmc_id"))

    oa_status = OpenAccessStatus.UNKNOWN
    oa_links: list[OpenAccessLink] = []
    is_oa = False
    if pmc:
        # A PMC copy is free to read: the established PubMed/Europe PMC convention.
        is_oa = True
        oa_status = OpenAccessStatus.GREEN
        oa_links.append(
            OpenAccessLink(
                url=f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmc}/",
                version="publishedVersion",
                host_type="repository",
                is_best=True,
            )
        )

    return UnifiedArticle(
        title=title,
        primary_source="pubmed",
        pmid=data.get("pmid") or data.get("uid"),
        doi=data.get("doi"),
        pmc=pmc,
        authors=authors,
        abstract=data.get("abstract"),
        journal=None if whole_book else journal,
        journal_abbrev=data.get("journal_abbrev") or data.get("source"),
        volume=data.get("volume"),
        issue=data.get("issue"),
        pages=data.get("pages"),
        year=year,
        publication_date=pub_date,
        publisher=data.get("publisher") or None,
        article_type=article_type,
        language=data.get("language"),
        keywords=data.get("keywords", []),
        mesh_terms=data.get("mesh_terms", []),
        oa_status=oa_status,
        oa_links=oa_links,
        is_open_access=is_oa,
        sources=[SourceMetadata(source="pubmed", raw_data=data)],
    )


_MAX_ENTITY_PASSES = 3
# Publishers use different namespace prefixes (``jats:p``, ``ns4:p``, ``p``).
_JATS_TITLE_RE = re.compile(r"<(?:[\w-]+:)?title\b[^<>]*>(.*?)</(?:[\w-]+:)?title>", re.IGNORECASE | re.DOTALL)
_JATS_BLOCK_RE = re.compile(
    r"</?(?:[\w-]+:)?(?:p|sec|title|abstract|list|list-item|disp-formula|break|div|br|ul|ol|li)(?:\s[^<>]*)?/?>",
    re.IGNORECASE,
)
_JATS_TAG_RE = re.compile(r"</?[A-Za-z][\w:-]*(?:\s[^<>]*)?/?>")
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
# HTML that a publisher deposited entity-escaped inside the abstract.
_ESCAPED_HTML_RE = re.compile(
    r"</?(?:p|div|br|ul|ol|li|b|i|u|em|strong|sup|sub|span)(?:\s+[\w:-]+=[^<>]*)?\s*/?>", re.IGNORECASE
)
# MathML as NCBI returns it, with or without the ``mml:`` prefix.
_MATHML_TAG_RE = re.compile(r"</?(?:mml:)?m[a-z]+(?:\s+[\w:-]+=[^<>]*)?\s*/?>", re.IGNORECASE)


def _unescape_entities(text: str) -> str:
    """Decode entities, including the doubly escaped ``&amp;amp;`` Crossref serves."""
    for _ in range(_MAX_ENTITY_PASSES):
        decoded = html.unescape(text)
        if decoded == text:
            break
        text = decoded
    return text


def _has_space(gap: str) -> bool:
    return any(char.isspace() for char in _JATS_TAG_RE.sub("", gap))


def _superscript_number(match: re.Match[str]) -> str:
    base, after, following = match.group("base", "after", "next")
    exponent = match["sign"] + match["number"]
    if not base:
        text = match["inner"] + exponent
        return f"{text} {after}" if following.isdigit() else text + after
    spaced = _has_space(match["before"] + match["inner"])
    # In "10 <sup>18</sup>F-FDG scans" the superscript belongs to the next word.
    if base == "10" and not (spaced and following.isalpha() and not _has_space(after)):
        return f"10^{exponent} {after}" if following else f"10^{exponent}{after}"
    text = f"{base} ^{exponent}" if spaced else f"{base}^{exponent}"
    return f"{text} {after}" if following.isdigit() else text + after


def _mark_superscripts(text: str) -> str:
    """Mark a superscript number after a digit with ``^`` so that the two never merge.

    The mark only says "superscript". White space before it stays, except after
    10, because "3 <sup>2</sup> design" and "341 <sup>131</sup> I" look alike.
    """
    return _SUPERSCRIPT_NUMBER_RE.sub(_superscript_number, _MATHML_POWER_RE.sub(r"\1<sup>", text))


def _drop_html_tags(text: str) -> str:
    return _ESCAPED_HTML_RE.sub(lambda tag: " " if _JATS_BLOCK_RE.fullmatch(tag.group()) else "", text)


def plain_abstract_text(text: str) -> str:
    """Render decoded abstract text without its inline HTML and MathML: ``I2``, ``10^6``, ``1/2``.

    Only known elements are removed, because the text also holds comparisons
    such as ``p<b and c>d``.
    """
    return " ".join(_drop_html_tags(_MATHML_TAG_RE.sub("", _mark_superscripts(plain_formulas(text)))).split())


def _crossref_text(value: object) -> str | None:
    """Return the first Crossref text value with its entities decoded."""
    if isinstance(value, list):
        value = value[0] if value else None
    return _unescape_entities(value) or None if isinstance(value, str) else None


def _crossref_abstract(value: object) -> str | None:
    """Convert a Crossref JATS abstract to plain text with ``Heading: `` labels."""
    if not isinstance(value, str):
        return None

    def heading(match: re.Match[str]) -> str:
        label = " ".join(_JATS_TAG_RE.sub("", match.group(1)).split())
        if not label or label.rstrip(":.").casefold() == "abstract":
            return " "
        return f" {label} " if label.endswith((":", ".", "?")) else f" {label}: "

    # Tags go before entities are decoded, so an escaped "p &lt; 0.05" survives.
    # Inline tags leave no space behind ("CO<sub>2</sub>"); block tags do.
    value = plain_formulas(value, written=html.escape)
    text = _JATS_BLOCK_RE.sub(" ", _JATS_TITLE_RE.sub(heading, _mark_superscripts(value)))
    text = _mark_superscripts(plain_formulas(_unescape_entities(_JATS_TAG_RE.sub("", text))))
    return " ".join(_drop_html_tags(text).split()) or None


def article_from_crossref(data: dict[str, Any]) -> UnifiedArticle:
    """Create UnifiedArticle from CrossRef work metadata."""
    authors = _authors(data.get("author"))

    year = None
    pub_date = None
    date_parts = (data.get("published") or {}).get("date-parts", [[]])
    if date_parts and date_parts[0]:
        parts = date_parts[0]
        if len(parts) >= 1:
            year = parts[0]
        if len(parts) >= _DATE_PARTS_FULL:
            with contextlib.suppress(ValueError, TypeError):
                pub_date = date(parts[0], parts[1], parts[2])

    cr_type = data.get("type", "").lower()
    type_map = {
        "journal-article": ArticleType.JOURNAL_ARTICLE,
        "posted-content": ArticleType.PREPRINT,
        "book-chapter": ArticleType.BOOK_CHAPTER,
        "proceedings-article": ArticleType.CONFERENCE_PAPER,
        "dissertation": ArticleType.THESIS,
        "dataset": ArticleType.DATASET,
    }
    article_type = type_map.get(cr_type, ArticleType.UNKNOWN)
    # Posted content also covers supplementary figures, conference abstracts and
    # blog posts; those have another subtype and no known article type.
    if cr_type == "posted-content" and (data.get("subtype") or "preprint") != "preprint":
        article_type = ArticleType.UNKNOWN

    pmc = None
    for alt_id in data.get("alternative-id", []):
        if str(alt_id).startswith("PMC"):
            pmc = alt_id
            break

    # Journals without page ranges are cited by article number. Some deposit the DOI there.
    article_number = data.get("article-number")
    if str(article_number).startswith("10."):
        article_number = None

    # Crossref full-text/TDM URLs can require subscriptions. Preserve them in
    # raw_data; only OA resolvers may promote access links to oa_links.
    return UnifiedArticle(
        title=_crossref_text(data.get("title")) or "Unknown Title",
        primary_source="crossref",
        doi=data.get("DOI"),
        pmc=pmc,
        authors=authors,
        abstract=_crossref_abstract(data.get("abstract")),
        journal=_crossref_text(data.get("container-title")),
        journal_abbrev=_crossref_text(data.get("short-container-title")),
        volume=data.get("volume"),
        issue=data.get("issue"),
        pages=data.get("page") or article_number,
        year=year,
        publication_date=pub_date,
        publisher=data.get("publisher"),
        article_type=article_type,
        citation_metrics=CitationMetrics(citation_count=data.get("is-referenced-by-count"), count_source="crossref")
        if data.get("is-referenced-by-count") is not None
        else None,
        sources=[SourceMetadata(source="crossref", raw_data=data)],
    )


def _openalex_abstract(data: dict[str, Any]) -> str | None:
    """Reconstruct OpenAlex's root-level inverted-index abstract."""

    abstract = data.get("abstract")
    if isinstance(abstract, str) and abstract:
        return abstract

    inverted_index = data.get("abstract_inverted_index")
    if not isinstance(inverted_index, dict):
        return None

    positioned_words: list[tuple[int, str]] = []
    for word, positions in inverted_index.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            continue
        positioned_words.extend((position, word) for position in positions if isinstance(position, int))
    positioned_words.sort(key=lambda item: item[0])
    return " ".join(word for _, word in positioned_words) or None


def _normalize_pmc_identifier(value: object) -> str | None:
    """Return a stable ``PMC...`` identifier from provider URL or ID forms."""

    return try_normalize_pmcid(value)


# OpenAlex sources that index or archive articles from many journals: PubMed,
# PubMed Central, Europe PMC and DOAJ. Their name is never the article's journal.
_OPENALEX_DOAJ_SOURCE_ID = "S4306401280"
_OPENALEX_INDEX_SOURCE_IDS = frozenset({"S4306525036", "S2764455111", "S4306400806", _OPENALEX_DOAJ_SOURCE_ID})
# DOAJ records append the citation: "Colloquium, Vol 10, Iss 1, Pp 1-9 (2018)".
_DOAJ_CITATION_RE = re.compile(r", (?:Vol|Iss|Pp)\b.*| \([0-9]{4}\)$")


def openalex_journal_name(work: dict[str, Any]) -> str | None:
    """Return the journal of an OpenAlex work, not the index that supplied the record."""

    location = work.get("primary_location") or {}
    source = location.get("source") or {}
    raw_name = location.get("raw_source_name")
    raw_journal = html.unescape(raw_name).strip() or None if isinstance(raw_name, str) else None
    if not source:
        # Other raw types put session titles or repository names in this field.
        return raw_journal if location.get("raw_type") == "journal-article" else None
    source_id = str(source.get("id") or "").removeprefix("https://openalex.org/")
    if source_id == _OPENALEX_DOAJ_SOURCE_ID and raw_journal:
        return _DOAJ_CITATION_RE.sub("", raw_journal) or None
    if source_id in _OPENALEX_INDEX_SOURCE_IDS:
        return raw_journal
    return source.get("display_name")


def openalex_pages(work: dict[str, Any]) -> str | None:
    """Return the page range of an OpenAlex work, or its single page."""

    biblio = work.get("biblio") or {}
    first, last = biblio.get("first_page"), biblio.get("last_page")
    if not first:
        return None
    return f"{first}-{last}" if last and last != first else str(first)


def article_from_openalex(data: dict[str, Any]) -> UnifiedArticle:
    """Create UnifiedArticle from OpenAlex work metadata."""
    authors = []
    for authorship in data.get("authorships") or []:
        if not isinstance(authorship, dict):
            continue
        author = authorship.get("author") or {}
        if not isinstance(author, dict):
            continue
        authors.append(Author(full_name=author.get("display_name"), orcid=author.get("orcid")))

    year = data.get("publication_year")
    pub_date = None
    # OpenAlex fills an unknown month or day with 01. Its precision field says so: "month",
    # "year", or null when unknown. Stored payloads without the field keep their date.
    if data.get("publication_date") and data.get("publication_date_precision", "day") == "day":
        with contextlib.suppress(ValueError):
            pub_date = date.fromisoformat(data["publication_date"])

    doi = None
    pmid = None
    pmc = None
    ids = data.get("ids") or {}
    doi_value = data.get("doi") or ids.get("doi")
    if isinstance(doi_value, str):
        doi = doi_value.replace("https://doi.org/", "")
    if ids.get("pmid"):
        pmid = ids["pmid"].replace("https://pubmed.ncbi.nlm.nih.gov/", "").rstrip("/")
    if ids.get("pmcid"):
        pmc = _normalize_pmc_identifier(ids["pmcid"])

    open_access = data.get("open_access") or {}
    best_oa_location = data.get("best_oa_location") or {}
    is_oa = open_access.get("is_oa", False)
    oa_url = open_access.get("oa_url") or best_oa_location.get("landing_page_url") or best_oa_location.get("pdf_url")
    oa_status_str = open_access.get("oa_status", "unknown")
    oa_status_map = {
        "diamond": OpenAccessStatus.DIAMOND,
        "gold": OpenAccessStatus.GOLD,
        "green": OpenAccessStatus.GREEN,
        "hybrid": OpenAccessStatus.HYBRID,
        "bronze": OpenAccessStatus.BRONZE,
        "closed": OpenAccessStatus.CLOSED,
    }
    oa_status = oa_status_map.get(oa_status_str, OpenAccessStatus.UNKNOWN)

    oa_links: list[OpenAccessLink] = []
    if oa_url:
        raw_license = best_oa_location.get("license")
        oa_links.append(
            OpenAccessLink(
                url=oa_url,
                license=raw_license if isinstance(raw_license, str) else None,
                is_best=True,
            )
        )

    oa_type = data.get("type", "").lower()
    # The catch-all type "other" stays UNKNOWN so that another source can still supply the type.
    openalex_type_map = {
        "article": ArticleType.JOURNAL_ARTICLE,
        "review": ArticleType.REVIEW,
        "preprint": ArticleType.PREPRINT,
        "book-chapter": ArticleType.BOOK_CHAPTER,
        "conference-paper": ArticleType.CONFERENCE_PAPER,
        "conference-abstract": ArticleType.CONFERENCE_PAPER,
        "proceedings-article": ArticleType.CONFERENCE_PAPER,  # Stored payloads; no longer sent
        "data-paper": ArticleType.JOURNAL_ARTICLE,
        "software-paper": ArticleType.JOURNAL_ARTICLE,
        "dissertation": ArticleType.THESIS,
        "dataset": ArticleType.DATASET,
        "editorial": ArticleType.EDITORIAL,
        "letter": ArticleType.LETTER,
        "erratum": ArticleType.OTHER,
        "paratext": ArticleType.OTHER,
        "peer-review": ArticleType.OTHER,
        "reference-entry": ArticleType.OTHER,
        "book": ArticleType.OTHER,
        "book-review": ArticleType.OTHER,
        "report": ArticleType.OTHER,
        "standard": ArticleType.OTHER,
        "software": ArticleType.OTHER,
        "supplementary-materials": ArticleType.OTHER,
        "study-registration": ArticleType.OTHER,
        "retraction": ArticleType.OTHER,
    }
    article_type = openalex_type_map.get(oa_type, ArticleType.UNKNOWN)

    biblio = data.get("biblio") or {}

    return UnifiedArticle(
        title=data.get("title") or data.get("display_name") or "Unknown Title",
        primary_source="openalex",
        openalex_id=data.get("id", "").replace("https://openalex.org/", ""),
        doi=doi,
        pmid=pmid,
        pmc=pmc,
        authors=authors,
        abstract=_openalex_abstract(data),
        journal=openalex_journal_name(data),
        volume=biblio.get("volume"),
        issue=biblio.get("issue"),
        pages=openalex_pages(data),
        year=year,
        publication_date=pub_date,
        article_type=article_type,
        is_open_access=is_oa,
        oa_status=oa_status,
        oa_links=oa_links,
        citation_metrics=CitationMetrics(citation_count=data.get("cited_by_count"), count_source="openalex")
        if data.get("cited_by_count") is not None
        else None,
        sources=[SourceMetadata(source="openalex", raw_data=data)],
    )


# Semantic Scholar venue names of preprint servers, casefolded.
_S2_PREPRINT_SERVERS = frozenset(
    {"arxiv", "arxiv.org", "biorxiv", "chemrxiv", "medrxiv", "preprints.org", "research square", "ssrn"}
    | {"social science research network", "ssrn electronic journal"}
)
_PREPRINT_DOI_PREFIXES = ("10.2139/", "10.20944/", "10.21203/", "10.26434/", "10.48550/")
# One paper can carry several of these labels, so the first match wins. The order follows
# PubMed's types for the same papers: trials also carry CaseReport, letters also Review.
_S2_PUBLICATION_TYPES = (
    ("MetaAnalysis", ArticleType.META_ANALYSIS),
    ("ClinicalTrial", ArticleType.CLINICAL_TRIAL),
    ("CaseReport", ArticleType.CASE_REPORT),
    ("Editorial", ArticleType.EDITORIAL),
    ("LettersAndComments", ArticleType.LETTER),
    ("Review", ArticleType.REVIEW),
)
# Trials are often labelled "Review" too; their title then decides against that label.
_TRIAL_TITLE_RE = re.compile(r"(?!.*(?:review|meta-analys)).*\btrial\b", re.IGNORECASE | re.DOTALL)
_S2_OA_STATUSES = {
    "GOLD": OpenAccessStatus.GOLD,
    "HYBRID": OpenAccessStatus.HYBRID,
    "BRONZE": OpenAccessStatus.BRONZE,
    "GREEN": OpenAccessStatus.GREEN,
}


def _is_preprint_doi(doi: str) -> bool:
    """Return whether a preprint server issued the DOI."""

    return doi.lower().startswith(_PREPRINT_DOI_PREFIXES) or preprint_server_for_doi(doi) is not None


def _is_s2_preprint_server(name: object) -> bool:
    """Return whether a Semantic Scholar venue or journal name is a preprint server."""

    # A subtitle or host can follow: "medRxiv : the preprint server for health sciences",
    # "arXiv (Cornell University)".
    return isinstance(name, str) and re.split(r"[:(]", name)[0].strip().casefold() in _S2_PREPRINT_SERVERS


def semantic_scholar_journal_name(paper: dict[str, Any]) -> str | None:
    """Return the journal of a Semantic Scholar paper."""

    # The recommendations endpoint sends the venue's UUID instead of an object.
    venue = paper.get("publicationVenue")
    name = (venue.get("name") if isinstance(venue, dict) else None) or paper.get("venue") or None
    if name is None or _is_s2_preprint_server(name):
        # A published paper can keep the DOI and venue of its preprint; ``journal`` then names the real one.
        journal = paper.get("journal")
        published_in = journal.get("name") if isinstance(journal, dict) else None
        if published_in and not _is_s2_preprint_server(published_in):
            return str(published_in)
    return name


def _semantic_scholar_article_type(paper: dict[str, Any], journal: str | None) -> ArticleType:
    """Classify a Semantic Scholar paper from its DOI, publication types and venue."""

    external_ids = paper.get("externalIds") or {}
    doi = str(external_ids.get("DOI") or "")
    venue = paper.get("publicationVenue")
    # A preprint server is typed "journal" like any other venue.
    on_preprint_server = _is_s2_preprint_server(journal)
    venue_type = str(venue.get("type") or "").lower() if isinstance(venue, dict) and not on_preprint_server else ""
    # Semantic Scholar merges a preprint with its published version and can keep the
    # preprint's DOI, so a paper that names a real journal or conference is not a preprint.
    unpublished = journal is None or on_preprint_server
    if unpublished and (_is_preprint_doi(doi) or (on_preprint_server and not doi)):
        return ArticleType.PREPRINT

    labels = paper.get("publicationTypes") or ()
    for label, article_type in _S2_PUBLICATION_TYPES:
        if label in labels and not (label == "Review" and _TRIAL_TITLE_RE.match(str(paper.get("title")))):
            return article_type
    if venue_type == "journal":
        return ArticleType.JOURNAL_ARTICLE
    if venue_type == "conference":
        return ArticleType.CONFERENCE_PAPER
    if unpublished and external_ids.get("ArXiv") and not external_ids.get("PubMed"):
        return ArticleType.PREPRINT
    return ArticleType.UNKNOWN


def article_from_semantic_scholar(data: dict[str, Any]) -> UnifiedArticle:
    """Create UnifiedArticle from Semantic Scholar paper metadata."""
    authors = [Author(full_name=author.get("name")) for author in data.get("authors") or [] if isinstance(author, dict)]

    external_ids = data.get("externalIds") or {}
    doi = external_ids.get("DOI")
    pmid = external_ids.get("PubMed")
    pmc = _normalize_pmc_identifier(external_ids.get("PubMedCentral"))
    arxiv = external_ids.get("ArXiv")

    is_oa = data.get("isOpenAccess", False)
    oa_links: list[OpenAccessLink] = []
    open_access_pdf = data.get("openAccessPdf") or {}
    if open_access_pdf.get("url"):
        raw_license = open_access_pdf.get("license")
        oa_links.append(
            OpenAccessLink(
                url=open_access_pdf["url"],
                license=raw_license if isinstance(raw_license, str) else None,
                is_best=True,
            )
        )

    journal = semantic_scholar_journal_name(data)

    return UnifiedArticle(
        title=data.get("title") or "Unknown Title",
        primary_source="semantic_scholar",
        s2_id=data.get("paperId"),
        doi=doi,
        pmid=pmid,
        pmc=pmc,
        arxiv_id=arxiv,
        authors=authors,
        abstract=data.get("abstract"),
        journal=journal,
        year=data.get("year"),
        article_type=_semantic_scholar_article_type(data, journal),
        is_open_access=is_oa,
        # CLOSED stays UNKNOWN: it is also sent for open papers and would hide another source's status.
        oa_status=_S2_OA_STATUSES.get(str(open_access_pdf.get("status")).upper(), OpenAccessStatus.UNKNOWN),
        oa_links=oa_links,
        citation_metrics=CitationMetrics(
            citation_count=data.get("citationCount"),
            count_source="semantic_scholar",
            influential_citation_count=data.get("influentialCitationCount"),
        )
        if data.get("citationCount") is not None
        else None,
        sources=[SourceMetadata(source="semantic_scholar", raw_data=data)],
    )


def article_from_core(data: dict[str, Any]) -> UnifiedArticle:
    """Create UnifiedArticle from CORE normalized response."""
    authors = _authors(data.get("authors"))

    oa_links: list[OpenAccessLink] = []
    for url_key in ("download_url", "pdf_url", "reader_url"):
        url = data.get(url_key)
        if url:
            oa_links.append(OpenAccessLink(url=url, is_best=(url_key == "download_url")))

    # CORE reports 0 for every work, cited or not, so 0 means "unknown".
    citation_count = data.get("citation_count") or None

    return UnifiedArticle(
        title=data.get("title") or "Unknown Title",
        primary_source="core",
        core_id=str(data["core_id"]) if data.get("core_id") else None,
        doi=data.get("doi"),
        pmid=data.get("pmid"),
        pmc=data.get("pmc_id"),
        arxiv_id=data.get("arxiv_id"),
        authors=authors,
        abstract=data.get("abstract"),
        journal=data.get("journal"),
        year=data.get("year"),
        publisher=data.get("publisher"),
        language=data.get("language"),
        is_open_access=bool(data.get("has_fulltext") or data.get("download_url")),
        oa_links=oa_links,
        citation_metrics=CitationMetrics(citation_count=citation_count, count_source="core")
        if citation_count is not None
        else None,
        sources=[SourceMetadata(source="core", raw_data=data)],
    )


def _article_from_commercial_index(data: dict[str, Any], source: str) -> UnifiedArticle:
    """Map the shared normalized Scopus/WoS bibliographic contract."""
    authors = _authors(data.get("authors"))

    oa_links: list[OpenAccessLink] = []
    link = data.get("link")
    if data.get("is_open_access") and link:
        oa_links.append(OpenAccessLink(url=link, is_best=True))

    return UnifiedArticle(
        title=data.get("title") or "Unknown Title",
        primary_source=source,
        doi=data.get("doi"),
        authors=authors,
        abstract=data.get("abstract"),
        journal=data.get("journal") or data.get("journal_abbrev"),
        year=data.get("year"),
        is_open_access=bool(data.get("is_open_access")),
        oa_links=oa_links,
        citation_metrics=CitationMetrics(citation_count=data.get("cited_by_count"), count_source=source)
        if data.get("cited_by_count") is not None
        else None,
        sources=[SourceMetadata(source=source, raw_data=data)],
    )


def article_from_scopus(data: dict[str, Any]) -> UnifiedArticle:
    """Create UnifiedArticle from Scopus normalized response."""
    return _article_from_commercial_index(data, "scopus")


def article_from_web_of_science(data: dict[str, Any]) -> UnifiedArticle:
    """Create UnifiedArticle from Web of Science normalized response."""
    return _article_from_commercial_index(data, "web_of_science")


def article_from_europe_pmc(data: dict[str, Any]) -> UnifiedArticle:
    """Create UnifiedArticle from Europe PMC normalized response."""
    normalized = dict(data)
    if "pmc_id" in normalized and not normalized.get("pmc"):
        normalized["pmc"] = normalized["pmc_id"]
    # One string holds all types: "review-article; review; journal article".
    normalized["publication_types"] = [
        value.strip() for value in str(data.get("pub_type") or "").split(";") if value.strip()
    ]
    article = article_from_pubmed(normalized)
    # Europe PMC's ``source`` is a provider code such as "MED", never a journal.
    article.journal_abbrev = data.get("journal_abbrev") or None
    if data.get("source") == "PPR":
        article.article_type = ArticleType.PREPRINT
        if not article.journal and data.get("publisher"):
            article.journal = f"{data['publisher']} (preprint)"
    if data.get("citation_count") is not None:
        article.citation_metrics = CitationMetrics(citation_count=data["citation_count"], count_source="europe_pmc")
    article.primary_source = "europe_pmc"
    article.sources = [SourceMetadata(source="europe_pmc", raw_data=normalized)]
    return article


def article_from_preprint(data: dict[str, Any]) -> UnifiedArticle:
    """Create UnifiedArticle from a preprint server payload.

    Accepts the dict produced by ``PreprintArticle.to_dict()`` (arXiv / medRxiv /
    bioRxiv). The ``source`` field on the payload selects the journal label and
    the primary_source attribution. arXiv IDs are stored on ``arxiv_id`` so that
    aggregation can dedupe by identifier where possible.
    """
    source_key = (data.get("source") or "preprint").lower()
    journal_map = {
        "arxiv": "arXiv (preprint)",
        "medrxiv": "medRxiv (preprint)",
        "biorxiv": "bioRxiv (preprint)",
    }
    journal_label = journal_map.get(source_key, "Preprint Server")

    authors = _authors(data.get("authors"))

    year: int | None = None
    pub_date: date | None = None
    published = data.get("published") or ""
    if published:
        with contextlib.suppress(ValueError, TypeError):
            parts = published.split("-")
            year = int(parts[0])
            if len(parts) >= _DATE_PARTS_FULL:
                pub_date = date(int(parts[0]), int(parts[1]), int(parts[2]))

    arxiv_id = data.get("id") if source_key == "arxiv" else None
    doi = data.get("doi")

    landing_url = data.get("source_url") or ""
    pdf_url = data.get("pdf_url") or ""
    oa_links: list[OpenAccessLink] = []
    if pdf_url:
        oa_links.append(
            OpenAccessLink(
                url=pdf_url,
                version="submittedVersion",
                host_type="preprint",
                is_best=True,
            )
        )
    if landing_url and landing_url != pdf_url:
        oa_links.append(
            OpenAccessLink(
                url=landing_url,
                version="submittedVersion",
                host_type="preprint",
            )
        )

    return UnifiedArticle(
        title=data.get("title", "Unknown Title"),
        primary_source=source_key,
        doi=doi,
        arxiv_id=arxiv_id,
        authors=authors,
        abstract=data.get("abstract"),
        journal=journal_label,
        year=year,
        publication_date=pub_date,
        article_type=ArticleType.PREPRINT,
        keywords=data.get("categories", []),
        oa_status=OpenAccessStatus.GREEN,
        oa_links=oa_links,
        is_open_access=True,
        sources=[SourceMetadata(source=source_key, raw_data=data)],
    )


__all__ = [
    "article_from_core",
    "article_from_crossref",
    "article_from_europe_pmc",
    "article_from_openalex",
    "article_from_preprint",
    "article_from_pubmed",
    "article_from_scopus",
    "article_from_semantic_scholar",
    "article_from_web_of_science",
    "openalex_journal_name",
    "openalex_pages",
    "semantic_scholar_journal_name",
]
