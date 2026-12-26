"""
Figure Client - Extract figures from PMC Open Access articles.

Figures come from the first of these that has them; the next one is asked when
one fails or is slow, and one deadline covers everything:
1. Europe PMC fullTextXML (JATS XML → parse <fig> elements)
2. PMC efetch XML (NCBI E-utilities)
3. PMC BioC JSON (captions only, may lack image URLs)

Image URL resolution strategies, in order:
- ``cloudpmc-path`` processing instructions in converted Europe PMC XML (exact)
- PMC Open Access bucket listing (exact, and meant for programs)
- PMC HTML scraping: parse <img> tags from article page (exact)
- Europe PMC: https://europepmc.org/articles/{PMCID}/bin/{href}.jpg, a guess
  that is flagged as unverified because the site may answer with a challenge

Security: All resolved URLs are validated against an allowed-domain whitelist
to prevent SSRF attacks.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlparse

from defusedxml import ElementTree

if TYPE_CHECKING:
    from collections.abc import Awaitable, Iterator, Sequence
    from xml.etree.ElementTree import Element

from pubmed_search.application.fulltext.racing import FulltextDeadline, HedgedAttempt, run_hedged
from pubmed_search.domain.entities.figure import ArticleFigure, ArticleFiguresResult
from pubmed_search.domain.value_objects import normalize_pmcid
from pubmed_search.infrastructure.http.safe_outbound import (
    DisallowedOutboundHostError,
    OutboundResponseTooLargeError,
    SafeFetchPolicy,
    SafeOutboundError,
    fetch_public_url,
)
from pubmed_search.infrastructure.sources.base_client import _CONTINUE, BaseAPIClient
from pubmed_search.infrastructure.sources.europe_pmc import EPMC_FULLTEXT_ACCEPT, is_fulltext_not_served
from pubmed_search.infrastructure.sources.jats import figure_caption, graphic_references, inline_text
from pubmed_search.infrastructure.sources.ncbi_pmc import parse_pmc_article
from pubmed_search.infrastructure.sources.pmc_html import is_bot_challenge
from pubmed_search.infrastructure.sources.pmc_oa_storage import (
    PMC_OA_HOST,
    parse_pmc_oa_listing,
    pmc_oa_listing_url,
)
from pubmed_search.shared.async_utils import CircuitBreaker, RequestExecutionPolicy
from pubmed_search.shared.exceptions import PublicRequestError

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

#: The whole answer, inside the minute that hosts usually give a tool call.
_DEADLINE_SECONDS = 40.0
#: The next source is asked when one has not answered by then; Europe PMC can need 40 s for one article.
_HEDGE_SECONDS = 3.0
#: Looking up the image addresses must not hold back the captions longer than this.
_IMAGE_LOOKUP_SECONDS = 10.0
#: The same when the captions stand in the text of an article that is ready to be returned.
_CAPTION_IMAGE_SECONDS = 8.0
#: The hosts an image file is read from; a page names nothing else that is read.
_IMAGE_FILE_HOSTS = (PMC_OA_HOST, "cdn.ncbi.nlm.nih.gov")
_MAX_IMAGE_BYTES = 20_000_000
_IMAGE_SECONDS = 30.0
_SOURCE_NAMES = {"article_xml": "the text", "europepmc": "Europe PMC", "pmc_efetch": "NCBI PMC", "bioc": "NCBI BioC"}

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


@dataclass(frozen=True, slots=True)
class _Found:
    """The figures one source has for the article."""

    figures: list[ArticleFigure]
    title: str = ""
    xml: str = ""


class FigureClient(BaseAPIClient):
    """Extract article figures from PMC Open Access articles.

    Inherits BaseAPIClient for automatic retry, rate limiting,
    and circuit breaker protection.
    """

    _service_name = "PMC_Figures"

    def __init__(self, timeout: float = 30.0, deadline_seconds: float = _DEADLINE_SECONDS) -> None:
        super().__init__(
            base_url="",  # Multiple base URLs used
            timeout=timeout,
            min_interval=0.2,  # 5 req/sec max
        )
        self._deadline_seconds = deadline_seconds
        self._host_breakers: dict[str, CircuitBreaker] = {}

    def _execution_policy_for(self, url: str) -> RequestExecutionPolicy:
        """Every host has its own slots, pace and pauses, so that one that stalls does not hold back the next."""
        policy = super()._execution_policy_for(url)
        host = urlparse(url).hostname or ""
        pace = policy.rate_limit
        return replace(
            policy,
            rate_limit=replace(pace, name=f"{pace.name}:{host}") if pace else None,
            concurrency_name=f"{policy.concurrency_name}:{host}",
            circuit_breaker=self._host_breakers.setdefault(
                host, CircuitBreaker(failure_threshold=10, recovery_timeout=60.0)
            ),
        )

    async def get_article_figures(
        self,
        pmcid: str,
        pmid: str | None = None,
        include_subfigures: bool = False,
        include_tables: bool = False,
        *,
        xml: str | None = None,
    ) -> ArticleFiguresResult:
        """Extract all figures from a PMC article.

        Tries Europe PMC, NCBI and BioC in this order, each as soon as the one before it fails
        or is slow, and always answers within the deadline.

        Args:
            pmcid: PMC ID (e.g., "PMC12086443")
            pmid: Optional PubMed ID
            include_subfigures: Parse sub-figures (A, B, C) separately
            include_tables: Also extract table images
            xml: The article's JATS when it has been read already; no source is asked for it again

        Returns:
            ArticleFiguresResult with figures and metadata
        """
        pmcid = _normalize_pmcid(pmcid)
        deadline = FulltextDeadline(self._deadline_seconds)
        result = ArticleFiguresResult(pmcid=pmcid, pmid=pmid)

        def in_xml(found: str | None) -> _Found | None:
            figures, title = (
                self._parse_jats_figures(found, pmcid, include_subfigures, include_tables) if found else (None, None)
            )
            return None if figures is None else _Found(figures, title or "", found or "")

        async def from_xml(fetch: Awaitable[str | None]) -> _Found | None:
            return in_xml(await fetch)

        async def known() -> _Found | None:
            return in_xml(xml)

        async def from_bioc() -> _Found | None:
            figures = await self._fetch_bioc_figures(pmcid)
            return _Found(figures) if figures else None

        outcomes = await run_hedged(
            [
                *([HedgedAttempt("article_xml", known)] if xml else []),
                HedgedAttempt("europepmc", lambda: from_xml(self._fetch_epmc_xml(pmcid))),
                HedgedAttempt("pmc_efetch", lambda: from_xml(self._fetch_pmc_efetch_xml(pmcid.replace("PMC", "")))),
                HedgedAttempt("bioc", from_bioc, start_on_hedge=False),
            ],
            usable=lambda found: found is not None,
            hedge_after=_HEDGE_SECONDS,
            deadline=deadline,
        )
        for outcome in outcomes:
            if outcome.error is not None:
                logger.warning("Figure source %s failed (%s)", outcome.source, type(outcome.error).__name__)
        slow = [_SOURCE_NAMES[outcome.source] for outcome in outcomes if outcome.stopped is not None]
        if slow:
            result.notes.append(f"not waited for: {', '.join(slow)}")
        source, found = next(
            ((outcome.source, outcome.value) for outcome in outcomes if outcome.value is not None), ("", None)
        )
        if found is None:
            without = [_SOURCE_NAMES[outcome.source] for outcome in outcomes if outcome.answered]
            result.error = "source_unavailable"
            result.error_detail = "; ".join(
                [*([f"no usable copy at {', '.join(without)}"] if without else []), *result.notes]
            )
            return result

        result.figures = found.figures
        result.total_figures = len(found.figures)
        result.article_title = found.title
        result.source = source
        if source != "bioc":
            result.pdf_links.append(
                {
                    "source": "PubMed Central",
                    "url": f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmcid}/pdf/",
                    "type": "pdf",
                }
            )
        if source == "europepmc":
            result.pdf_links.append(
                {
                    "source": "Europe PMC",
                    "url": f"https://europepmc.org/article/pmc/{pmcid}",
                    "type": "landing_page",
                }
            )
        try:
            # An address found before the time is up stays in the figure it belongs to.
            checked = await asyncio.wait_for(
                self._resolve_exact_image_urls_if_needed(pmcid, found.figures, found.xml),
                deadline.capped(_IMAGE_LOOKUP_SECONDS).remaining(),
            )
        except asyncio.TimeoutError:
            checked = False
        if not checked:
            result.notes.append("PMC did not answer in time, so image addresses marked unverified were not checked")
        return result

    async def image_urls(
        self, pmcid: str, hrefs: Sequence[str], *, others: Sequence[str] = (), on_page: bool = False
    ) -> dict[str, str | None]:
        """The addresses of an article's image files, and of its *others*; ``None`` for a file that is not there.

        A file is missing from the answer when the lookup failed or took too long: nothing is known of it.
        One request for the PMC Open Access files, which NCBI publishes for programs. Only with *on_page*,
        for one article a reader asked for, the PMC page is read for the images that are not among them.
        """
        pmcid = normalize_pmcid(pmcid)
        files = [ArticleFigure(figure_id="", label="", graphic_href=href) for href in (*hrefs, *others)]
        figures = files[: len(hrefs)]

        async def look() -> bool:
            answered = await self._resolve_image_urls_from_oa_storage(pmcid, files)
            if on_page and any(_unresolved_figures(figures)):
                answered = await self.resolve_image_urls_from_html(pmcid, figures) and answered
            return answered

        answered = False
        with contextlib.suppress(asyncio.TimeoutError):
            answered = await asyncio.wait_for(look(), _CAPTION_IMAGE_SECONDS)
        return {figure.graphic_href: figure.image_url for figure in files if figure.image_url or answered}

    async def read_image(self, url: str, max_bytes: int) -> bytes:
        """One image file from the two places where NCBI keeps them, and from nowhere else.

        Raises:
            PublicRequestError: The file was not given or is too long. The text says which.
        """
        limit = min(max_bytes, _MAX_IMAGE_BYTES)
        policy = SafeFetchPolicy(
            max_bytes=max(limit, 1), total_timeout=_IMAGE_SECONDS, max_redirects=0, allowed_hosts=_IMAGE_FILE_HOSTS
        )
        try:
            fetched = await fetch_public_url(url, policy=policy)
        except OutboundResponseTooLargeError:
            raise PublicRequestError(f"larger than the {limit // 1_000_000} MB that are left for it") from None
        except DisallowedOutboundHostError:
            raise PublicRequestError("not among the files of NCBI") from None
        except SafeOutboundError:
            raise PublicRequestError("no answer") from None
        response = fetched.response
        kind = response.headers.get("content-type", "").partition(";")[0].strip().lower()
        if response.status_code != 200:
            raise PublicRequestError(f"HTTP {response.status_code}")
        if not kind.startswith("image/") and kind not in {"application/octet-stream", "binary/octet-stream"}:
            raise PublicRequestError(f"the answer was {kind or 'of unknown type'}, no image")
        return response.content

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
            parsed = parse_pmc_article(xml_content, source=self._service_name)
        except Exception as e:
            logger.warning("JATS figure XML parsing failed (%s)", type(e).__name__)
            return None, None

        for element in root.iter():
            element.tag = element.tag.rsplit("}", 1)[-1]
        if root.tag not in {"article", "pmc-articleset"}:
            return None, None
        if not (parsed["figures"] or any(section["content"] for section in parsed["sections"])):
            # Front matter only, or the text is only in the PDF: nothing is known about the figures.
            return None, None
        title_elem = root.find(".//article-title")
        title = self._get_element_text(title_elem) if title_elem is not None else None

        figures: list[ArticleFigure] = []

        # Parse <fig> elements (standard figures)
        for fig_elem in root.iter("fig"):
            fig = self._parse_fig_element(fig_elem, pmcid)
            if fig:
                figures.append(fig)

        # Images in the text without a <fig>, as many corrections print the corrected figure.
        for row in parsed["figures"]:
            for href in row["graphic_hrefs"] if row.get("loose") else ():
                figures.append(self._image(pmcid, href, row["label"]))
                figures[-1].caption_text = row["caption_text"]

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
        self._resolve_figure_references(unique_figures, root if body is None else body)

        return unique_figures, title

    def _parse_fig_element(self, fig_elem: Element, pmcid: str) -> ArticleFigure | None:
        """Parse a single <fig> element into ArticleFigure."""
        figure_id = fig_elem.get("id", "")
        label_elem = fig_elem.find("label")
        label = self._get_element_text(label_elem) if label_elem is not None else ""

        caption_title, caption_text = figure_caption(fig_elem)
        graphic_href, *others = graphic_references(fig_elem) or [""]

        if not label and not graphic_href and not caption_text:
            return None

        figure = self._image(pmcid, graphic_href, label, figure_id)
        figure.caption_title = caption_title or None
        figure.caption_text = caption_text
        figure.subfigures = [
            self._image(pmcid, href, f"{label} (image {number})".strip()) for number, href in enumerate(others, 2)
        ] or None
        return figure

    def _image(self, pmcid: str, graphic_href: str, label: str, figure_id: str = "") -> ArticleFigure:
        image_url = self._resolve_image_url(pmcid, graphic_href)
        return ArticleFigure(
            figure_id=figure_id,
            label=label,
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
            parent_fig.subfigures = [*(parent_fig.subfigures or []), *subfigures]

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

    async def resolve_image_urls_from_html(self, pmcid: str, figures: list[ArticleFigure]) -> bool:
        """Set the exact image URLs that the PMC article page names.

        Returns:
            Whether the page was read; if not, it is not known which images it has.
        """
        url = f"{PMC_ARTICLE_BASE}/{pmcid}/"
        try:
            html = await self._make_request(
                url,
                headers={"Accept": "text/html"},
                expect_json=False,
            )
            if not isinstance(html, str):
                return False
            if is_bot_challenge(html):
                logger.warning("PMC article page answered with a bot challenge; figure URLs were not read from it")
                return False

            # Parse <img> tags to extract CDN URLs
            img_pattern = re.compile(
                r'<img[^>]+src="(https://cdn\.ncbi\.nlm\.nih\.gov/pmc/blobs/[^"]+)"',
                re.IGNORECASE,
            )
            cdn_urls = img_pattern.findall(html)

            # Match CDN URLs to figures by graphic_href
            for fig in _unresolved_figures(figures):
                for cdn_url in cdn_urls:
                    if _image_name(unquote(urlparse(cdn_url).path)) == _image_name(fig.graphic_href):
                        _set_exact_url(fig, cdn_url)
                        break

            return True
        except Exception as e:
            logger.warning("PMC HTML figure fallback failed (%s)", type(e).__name__)
            return False

    async def _resolve_image_urls_from_oa_storage(self, pmcid: str, figures: list[ArticleFigure]) -> bool:
        """Set the image URLs of the files stored for an Open Access article; false when they were not listed."""
        try:
            payload = await self._make_request(pmc_oa_listing_url(pmcid), expect_json=False)
        except Exception as e:
            logger.warning("PMC Open Access listing failed (%s)", type(e).__name__)
            return False
        files = parse_pmc_oa_listing(payload, pmcid) if isinstance(payload, str) else None
        if files is None:
            return False
        for fig in _unresolved_figures(figures):
            name = PurePosixPath(fig.graphic_href).name
            candidates = [name, *(f"{name}.{extension}" for extension in IMAGE_EXTENSIONS)]
            url = next((files[candidate] for candidate in candidates if candidate in files), None)
            if url:
                _set_exact_url(fig, url)
        return True

    async def _resolve_exact_image_urls_if_needed(
        self, pmcid: str, figures: list[ArticleFigure], xml_content: str = ""
    ) -> bool:
        """Upgrade guessed figure URLs to exact image URLs when possible.

        Each step only runs while a figure has no exact URL; a guess that no
        step replaces stays flagged as unverified.

        Returns:
            Whether every place that had to be asked did answer.
        """
        cdn_paths = {PurePosixPath(path).name: path for path in _CLOUDPMC_PATH_RE.findall(xml_content)}
        for fig in _unresolved_figures(figures):
            path = cdn_paths.get(PurePosixPath(fig.graphic_href).name)
            if path and ".." not in PurePosixPath(unquote(path)).parts:
                _set_exact_url(fig, f"{PMC_CDN_BASE}/{path}")

        answered = True
        if any(_unresolved_figures(figures)):
            answered = await self._resolve_image_urls_from_oa_storage(pmcid, figures)
        if any(_unresolved_figures(figures)):
            answered = await self.resolve_image_urls_from_html(pmcid, figures) and answered
        return answered or not any(_unresolved_figures(figures))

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


def _image_name(path: str) -> str:
    """The file name without the extension of an image; "pmed.0030158.g001" has none."""
    name = PurePosixPath(path)
    return name.stem if name.suffix.lower().lstrip(".") in IMAGE_EXTENSIONS else name.name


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
