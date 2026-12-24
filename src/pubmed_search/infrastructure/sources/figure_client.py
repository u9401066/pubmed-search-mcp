"""
Figure Client - Extract figures from PMC Open Access articles.

Multi-source figure extraction with automatic fallback:
1. Europe PMC fullTextXML (JATS XML → parse <fig> elements)
2. PMC efetch XML (NCBI E-utilities)
3. PMC BioC JSON (captions only, may lack image URLs)

Image URL resolution strategies, in order:
- ``cloudpmc-path`` processing instructions in converted Europe PMC XML (exact)
- PMC HTML scraping: parse <img> tags from article page (exact)
- PMC Open Access bucket listing (exact)
- Europe PMC: https://europepmc.org/articles/{PMCID}/bin/{href}.jpg, a guess
  that is flagged as unverified because the site may answer with a challenge

Security: All resolved URLs are validated against an allowed-domain whitelist
to prevent SSRF attacks.
"""

from __future__ import annotations

import logging
import re
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlparse

from defusedxml import ElementTree

if TYPE_CHECKING:
    from collections.abc import Iterator
    from xml.etree.ElementTree import Element

from pubmed_search.domain.entities.figure import ArticleFigure, ArticleFiguresResult
from pubmed_search.domain.value_objects import normalize_pmcid
from pubmed_search.infrastructure.sources.base_client import _CONTINUE, BaseAPIClient
from pubmed_search.infrastructure.sources.europe_pmc import EPMC_FULLTEXT_ACCEPT, is_fulltext_not_served
from pubmed_search.infrastructure.sources.jats import figure_caption, graphic_reference, inline_text
from pubmed_search.infrastructure.sources.pmc_html import is_bot_challenge
from pubmed_search.infrastructure.sources.pmc_oa_storage import (
    PMC_OA_HOST,
    parse_pmc_oa_listing,
    pmc_oa_listing_url,
)

logger = logging.getLogger(__name__)

# SSRF protection: only allow known academic image CDN domains
ALLOWED_IMAGE_DOMAINS = frozenset(
    {
        "cdn.ncbi.nlm.nih.gov",
        "europepmc.org",
        "www.europepmc.org",
        "www.ncbi.nlm.nih.gov",
        "pmc.ncbi.nlm.nih.gov",
        "ncbi.nlm.nih.gov",
        "ftp.ncbi.nlm.nih.gov",
        PMC_OA_HOST,
    }
)

# Europe PMC image URL patterns
EPMC_IMAGE_BASE = "https://europepmc.org/articles"
# PMC article page for HTML scraping fallback
PMC_ARTICLE_BASE = "https://pmc.ncbi.nlm.nih.gov/articles"
# Converted Europe PMC XML names each file's path on the PMC CDN. The XML
# parser drops processing instructions, so they are read from the raw text.
PMC_CDN_BASE = "https://cdn.ncbi.nlm.nih.gov/pmc"
_CLOUDPMC_PATH_RE = re.compile(r"<\?cloudpmc-path (blobs/[^?\s]+)\?>")
_FIGURE_ID_RE = re.compile(r"(?:f|fig|figure)[-_]?0*(\d+)", re.IGNORECASE)

# Common image extensions to try
IMAGE_EXTENSIONS = ("jpg", "jpeg", "gif", "png", "webp", "svg", "tif", "tiff")


def validate_image_url(url: str) -> bool:
    """Validate image URL against allowed domains (SSRF protection)."""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return False
        return (
            parsed.hostname in ALLOWED_IMAGE_DOMAINS
            and not parsed.username
            and not parsed.password
            and parsed.port in {None, 443 if parsed.scheme == "https" else 80}
        )
    except Exception:
        return False


class FigureClient(BaseAPIClient):
    """Extract article figures from PMC Open Access articles.

    Inherits BaseAPIClient for automatic retry, rate limiting,
    and circuit breaker protection.
    """

    _service_name = "PMC_Figures"

    def __init__(self, timeout: float = 30.0) -> None:
        super().__init__(
            base_url="",  # Multiple base URLs used
            timeout=timeout,
            min_interval=0.2,  # 5 req/sec max
        )

    async def get_article_figures(
        self,
        pmcid: str,
        pmid: str | None = None,
        include_subfigures: bool = False,
        include_tables: bool = False,
    ) -> ArticleFiguresResult:
        """Extract all figures from a PMC article.

        Tries multiple sources in order:
        1. Europe PMC fullTextXML
        2. PMC efetch XML (NCBI)
        3. PMC BioC JSON

        Args:
            pmcid: PMC ID (e.g., "PMC12086443")
            pmid: Optional PubMed ID
            include_subfigures: Parse sub-figures (A, B, C) separately
            include_tables: Also extract table images

        Returns:
            ArticleFiguresResult with figures and metadata
        """
        pmcid = _normalize_pmcid(pmcid)
        pmcid_numeric = pmcid.replace("PMC", "")

        result = ArticleFiguresResult(
            pmcid=pmcid,
            pmid=pmid,
        )

        # === Source 1: Europe PMC fullTextXML ===
        try:
            xml = await self._fetch_epmc_xml(pmcid)
            if xml:
                figures, title = self._parse_jats_figures(xml, pmcid, include_subfigures, include_tables)
                if figures is not None:
                    figures = await self._resolve_exact_image_urls_if_needed(pmcid, figures, xml)
                    result.figures = figures
                    result.total_figures = len(figures)
                    result.article_title = title or ""
                    result.source = "europepmc"
                    # Add PDF link
                    result.pdf_links.append(
                        {
                            "source": "PubMed Central",
                            "url": f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmcid}/pdf/",
                            "type": "pdf",
                        }
                    )
                    result.pdf_links.append(
                        {
                            "source": "Europe PMC",
                            "url": f"https://europepmc.org/article/pmc/{pmcid}",
                            "type": "landing_page",
                        }
                    )
                    return result
        except Exception as e:
            logger.warning("Europe PMC figure extraction failed (%s)", type(e).__name__)

        # === Source 2: PMC efetch XML (NCBI) ===
        try:
            xml = await self._fetch_pmc_efetch_xml(pmcid_numeric)
            if xml:
                figures, title = self._parse_jats_figures(xml, pmcid, include_subfigures, include_tables)
                if figures is not None:
                    figures = await self._resolve_exact_image_urls_if_needed(pmcid, figures, xml)
                    result.figures = figures
                    result.total_figures = len(figures)
                    result.article_title = title or ""
                    result.source = "pmc_efetch"
                    result.pdf_links.append(
                        {
                            "source": "PubMed Central",
                            "url": f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmcid}/pdf/",
                            "type": "pdf",
                        }
                    )
                    return result
        except Exception as e:
            logger.warning("PMC efetch figure extraction failed (%s)", type(e).__name__)

        # === Source 3: PMC BioC JSON (captions only) ===
        try:
            figures = await self._fetch_bioc_figures(pmcid)
            if figures:
                figures = await self._resolve_exact_image_urls_if_needed(pmcid, figures)
                result.figures = figures
                result.total_figures = len(figures)
                result.source = "bioc"
                return result
        except Exception as e:
            logger.warning("BioC figure extraction failed (%s)", type(e).__name__)

        # All sources failed
        result.error = "source_unavailable"
        result.error_detail = "All figure extraction sources failed"
        return result

    # =========================================================================
    # Source fetchers
    # =========================================================================

    async def _fetch_epmc_xml(self, pmcid: str) -> str | None:
        """Fetch JATS XML from Europe PMC REST API."""
        url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML"
        try:
            result = await self._make_request(
                url,
                headers={"Accept": EPMC_FULLTEXT_ACCEPT},
                expect_json=False,
            )
            return result if isinstance(result, str) else None
        except Exception:
            return None

    async def _fetch_pmc_efetch_xml(self, pmcid_numeric: str) -> str | None:
        """Fetch JATS XML from NCBI PMC efetch."""
        url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id={pmcid_numeric}&rettype=xml"
        try:
            result = await self._make_request(
                url,
                headers={"Accept": "application/xml"},
                expect_json=False,
            )
            return result if isinstance(result, str) else None
        except Exception:
            return None

    async def _fetch_bioc_figures(self, pmcid: str) -> list[ArticleFigure]:
        """Fetch figure captions from PMC BioC API (JSON)."""
        url = f"https://www.ncbi.nlm.nih.gov/research/bionlp/RESTful/pmcoa.cgi/BioC_json/{pmcid}/unicode"
        try:
            data = await self._make_request(url)
            collections = data if isinstance(data, list) else [data]
            if any(not isinstance(collection, dict) for collection in collections):
                return []
            return [
                figure
                for collection in collections
                if isinstance(collection, dict)
                for figure in self._parse_bioc_figures(collection, pmcid)
            ]
        except Exception:
            return []

    # =========================================================================
    # JATS XML figure parsing
    # =========================================================================

    def _parse_jats_figures(
        self,
        xml_content: str,
        pmcid: str,
        include_subfigures: bool = False,
        include_tables: bool = False,
    ) -> tuple[list[ArticleFigure] | None, str | None]:
        """Parse <fig> elements from JATS XML.

        Returns:
            Tuple of (figures list or None on parse error, article title)
        """
        try:
            # Clean XML
            xml_content = re.sub(r"<\?xml[^>]*\?>", "", xml_content)
            xml_content = re.sub(r"<!DOCTYPE[^>]*>", "", xml_content)
            root = ElementTree.fromstring(xml_content)
        except Exception as e:
            logger.warning("JATS figure XML parsing failed (%s)", type(e).__name__)
            return None, None

        for element in root.iter():
            element.tag = element.tag.rsplit("}", 1)[-1]
        if root.tag not in {"article", "pmc-articleset"}:
            return None, None
        title_elem = root.find(".//article-title")
        title = self._get_element_text(title_elem) if title_elem is not None else None

        figures: list[ArticleFigure] = []

        # Parse <fig> elements (standard figures)
        for fig_elem in root.iter("fig"):
            fig = self._parse_fig_element(fig_elem, pmcid)
            if fig:
                figures.append(fig)

        # Parse <fig-group> elements (subfigure groups)
        if include_subfigures:
            for fig_group in root.iter("fig-group"):
                group_fig = self._parse_fig_group(fig_group, pmcid)
                if group_fig:
                    figures.append(group_fig)

        # Parse table images if requested
        if include_tables:
            for table_wrap in root.iter("table-wrap"):
                graphic = table_wrap.find(".//graphic")
                if graphic is not None:
                    table_fig = self._parse_fig_element(table_wrap, pmcid)
                    if table_fig:
                        figures.append(table_fig)

        # Deduplicate by figure_id (fig-group children may overlap with standalone fig)
        seen_ids: set[str] = set()
        unique_figures: list[ArticleFigure] = []
        for fig in figures:
            if not fig.figure_id or fig.figure_id not in seen_ids:
                if fig.figure_id:
                    seen_ids.add(fig.figure_id)
                unique_figures.append(fig)

        # Find section references for each figure
        body = root.find(".//body")
        if body is not None:
            self._resolve_figure_references(unique_figures, body)

        return unique_figures, title

    def _parse_fig_element(self, fig_elem: Element, pmcid: str) -> ArticleFigure | None:
        """Parse a single <fig> element into ArticleFigure."""
        figure_id = fig_elem.get("id", "")
        label_elem = fig_elem.find("label")
        label = self._get_element_text(label_elem) if label_elem is not None else ""

        caption_title, caption_text = figure_caption(fig_elem)
        graphic_href = graphic_reference(fig_elem)

        if not label and not graphic_href and not caption_text:
            return None

        image_url = self._resolve_image_url(pmcid, graphic_href)

        return ArticleFigure(
            figure_id=figure_id,
            label=label,
            caption_title=caption_title or None,
            caption_text=caption_text,
            image_url=image_url,
            image_url_unverified=image_url not in {None, graphic_href},
            graphic_href=graphic_href,
        )

    def _parse_fig_group(self, fig_group: Element, pmcid: str) -> ArticleFigure | None:
        """Parse a <fig-group> element with its sub-figures."""
        parent_fig = self._parse_fig_element(fig_group, pmcid)
        if not parent_fig:
            return None

        subfigures = []
        for child_fig in fig_group.findall("fig"):
            sub = self._parse_fig_element(child_fig, pmcid)
            if sub:
                subfigures.append(sub)

        if subfigures:
            parent_fig.subfigures = subfigures

        return parent_fig

    def _resolve_image_url(self, pmcid: str, graphic_href: str) -> str | None:
        """Resolve graphic_href to an actual image URL.

        A relative name only yields a guessed Europe PMC URL; callers flag it
        as unverified until a source names the exact file URL.
        """
        if not graphic_href:
            return None

        if graphic_href.startswith(("https://", "http://")):
            return graphic_href if validate_image_url(graphic_href) else None
        # Relative graphic names are candidates; exact PMC HTML URLs take precedence.
        parsed = urlparse(graphic_href)
        if parsed.scheme or parsed.netloc or ".." in PurePosixPath(unquote(parsed.path)).parts:
            return None
        suffix = PurePosixPath(parsed.path).suffix.lower().lstrip(".")
        filename = graphic_href if suffix in IMAGE_EXTENSIONS else f"{graphic_href}.jpg"
        url = f"{EPMC_IMAGE_BASE}/{pmcid}/bin/{filename}"
        return url if validate_image_url(url) else None

    async def resolve_image_urls_from_html(self, pmcid: str, figures: list[ArticleFigure]) -> list[ArticleFigure]:
        """Resolve accurate image URLs by scraping the PMC article page.

        This is a more reliable fallback that gets the exact CDN URLs
        from the article HTML page.
        """
        url = f"{PMC_ARTICLE_BASE}/{pmcid}/"
        try:
            html = await self._make_request(
                url,
                headers={"Accept": "text/html"},
                expect_json=False,
            )
            if not isinstance(html, str):
                return figures
            if is_bot_challenge(html):
                logger.warning("PMC article page answered with a bot challenge; figure URLs were not read from it")
                return figures

            # Parse <img> tags to extract CDN URLs
            img_pattern = re.compile(
                r'<img[^>]+src="(https://cdn\.ncbi\.nlm\.nih\.gov/pmc/blobs/[^"]+)"',
                re.IGNORECASE,
            )
            cdn_urls = img_pattern.findall(html)

            # Match CDN URLs to figures by graphic_href
            for fig in _unresolved_figures(figures):
                for cdn_url in cdn_urls:
                    if PurePosixPath(unquote(urlparse(cdn_url).path)).stem == PurePosixPath(fig.graphic_href).stem:
                        _set_exact_url(fig, cdn_url)
                        break

            return figures
        except Exception as e:
            logger.warning("PMC HTML figure fallback failed (%s)", type(e).__name__)
            return figures

    async def _resolve_image_urls_from_oa_storage(self, pmcid: str, figures: list[ArticleFigure]) -> None:
        """Match figures against the files stored for an Open Access article."""
        try:
            payload = await self._make_request(pmc_oa_listing_url(pmcid), expect_json=False)
        except Exception as e:
            logger.warning("PMC Open Access listing failed (%s)", type(e).__name__)
            return
        files = parse_pmc_oa_listing(payload, pmcid) if isinstance(payload, str) else None
        for fig in _unresolved_figures(figures):
            name = PurePosixPath(fig.graphic_href).name
            candidates = [name, *(f"{name}.{extension}" for extension in IMAGE_EXTENSIONS)]
            url = next((files[candidate] for candidate in candidates if candidate in files), None) if files else None
            if url:
                _set_exact_url(fig, url)

    async def _resolve_exact_image_urls_if_needed(
        self, pmcid: str, figures: list[ArticleFigure], xml_content: str = ""
    ) -> list[ArticleFigure]:
        """Upgrade guessed figure URLs to exact image URLs when possible.

        Each step only runs while a figure has no exact URL; a guess that no
        step replaces stays flagged as unverified.
        """
        cdn_paths = {PurePosixPath(path).name: path for path in _CLOUDPMC_PATH_RE.findall(xml_content)}
        for fig in _unresolved_figures(figures):
            path = cdn_paths.get(PurePosixPath(fig.graphic_href).name)
            if path and ".." not in PurePosixPath(unquote(path)).parts:
                _set_exact_url(fig, f"{PMC_CDN_BASE}/{path}")

        if any(_unresolved_figures(figures)):
            figures = await self.resolve_image_urls_from_html(pmcid, figures)
        if any(_unresolved_figures(figures)):
            await self._resolve_image_urls_from_oa_storage(pmcid, figures)
        return figures

    def _resolve_figure_references(self, figures: list[ArticleFigure], body: Element) -> None:
        """Find which sections reference each figure."""
        for sec in body.findall(".//sec"):
            sec_title_elem = sec.find("title")
            sec_title = self._get_element_text(sec_title_elem) if sec_title_elem is not None else ""
            if not sec_title:
                continue

            # Captions describe a figure but are not body citations. Nested
            # sections receive their own context rather than inheriting titles.
            text_parts: list[str] = []
            referenced_ids: set[str] = set()
            pending = [sec]
            while pending:
                element = pending.pop()
                if element is not sec and element.tag in {"sec", "fig", "fig-group", "table-wrap", "title"}:
                    if element.tail:
                        text_parts.append(element.tail)
                    continue
                if element.text:
                    text_parts.append(element.text)
                if element.tail:
                    text_parts.append(element.tail)
                if element.tag == "xref" and element.get("ref-type") == "fig":
                    referenced_ids.update((element.get("rid") or "").split())
                pending.extend(reversed(list(element)))
            sec_text = " ".join(" ".join(text_parts).split())
            for fig in figures:
                label_pattern = r"(?<!\w)" + r"\s+".join(re.escape(part) for part in fig.label.split()) + r"(?!\w)"
                mentioned = fig.figure_id in referenced_ids or bool(
                    fig.label and re.search(label_pattern, sec_text, re.IGNORECASE)
                )
                if mentioned and sec_title not in fig.mentioned_in_sections:
                    fig.mentioned_in_sections.append(sec_title)

    # =========================================================================
    # BioC JSON parsing
    # =========================================================================

    def _parse_bioc_figures(self, data: dict[str, Any], pmcid: str) -> list[ArticleFigure]:
        """Parse figure data from BioC JSON format.

        One figure is split over several passages (title, caption, panel text)
        that share ``infons.id`` and ``infons.file``.
        """
        figures: dict[str, ArticleFigure] = {}
        for doc in data.get("documents", []):
            for passage in doc.get("passages", []):
                infons = passage.get("infons", {})
                if infons.get("type") != "fig_title_caption" and infons.get("section_type") != "FIG":
                    continue
                file_name = infons.get("file", "")
                key = infons.get("id", "") or file_name or f"bioc_fig_{len(figures)}"
                figure = figures.get(key)
                if figure is None:
                    id_match = _FIGURE_ID_RE.fullmatch(key)
                    image_url = self._resolve_image_url(pmcid, file_name)
                    figure = figures[key] = ArticleFigure(
                        figure_id=key,
                        label=f"Figure {id_match.group(1)}" if id_match else "",
                        image_url=image_url,
                        image_url_unverified=image_url not in {None, file_name},
                        graphic_href=file_name,
                    )

                text = passage.get("text", "")
                label_match = re.match(r"(Figure\s+\d+[A-Za-z]?)", text, re.IGNORECASE)
                if label_match:
                    figure.label = label_match.group(1)
                    text = text[label_match.end() :].strip(". ")
                if infons.get("type") == "fig_title_caption" and not figure.caption_title:
                    figure.caption_title = text or None
                else:
                    figure.caption_text = " ".join(filter(None, (figure.caption_text, text)))
        return list(figures.values())

    # =========================================================================
    # Utility methods
    # =========================================================================

    @staticmethod
    def _get_element_text(elem: Element) -> str:
        """Readable single-line text of an XML element."""
        return inline_text(elem)

    def _handle_expected_status(self, response: Any, url: str) -> dict[str, Any] | str | None:
        """Handle 404 and Europe PMC's "full text not served" answer as expected."""
        if hasattr(response, "status_code") and (response.status_code == 404 or is_fulltext_not_served(response, url)):
            return {"error": "not_found"}
        return _CONTINUE  # type: ignore[return-value]


def _unresolved_figures(figures: list[ArticleFigure]) -> Iterator[ArticleFigure]:
    """Figures and sub-figures that name an image file but have no exact URL yet."""
    for figure in figures:
        if figure.graphic_href and (figure.image_url is None or figure.image_url_unverified):
            yield figure
        yield from _unresolved_figures(figure.subfigures or [])


def _set_exact_url(figure: ArticleFigure, url: str) -> None:
    if validate_image_url(url):
        figure.image_url = url
        figure.image_url_unverified = False


def _normalize_pmcid(pmcid: str) -> str:
    """Normalize PMCID to 'PMC{numbers}' format."""
    return normalize_pmcid(pmcid)


def get_figure_client() -> FigureClient:
    """Get the figure client owned by the current source runtime."""
    from pubmed_search.infrastructure.sources.runtime import get_source_runtime

    return get_source_runtime().get_or_create_client(("figure",), FigureClient)
