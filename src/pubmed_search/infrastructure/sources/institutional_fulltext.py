"""Institutional fulltext client — direct DOI / EZproxy retrieval.

Bridges the Phase 1 (IP-aware direct DOI fetch) and Phase 2 (EZproxy
hostname-rewrite + replayed session cookie) probes with HTML-to-text
extraction so the orchestration layer can return real fulltext content,
not just diagnostic metadata.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from html import unescape
from typing import TYPE_CHECKING, Literal
from urllib.parse import unquote

from .institutional_extract import extract_fulltext, read_page
from .institutional_fetch import EZProxyConfig, fetch_direct, fetch_ezproxy

if TYPE_CHECKING:
    from .institutional_fetch import ProbeResult

logger = logging.getLogger(__name__)


@dataclass
class InstitutionalFulltextResult:
    """Outcome of an institutional fulltext attempt."""

    success: bool
    text: str | None = None
    title: str | None = None
    final_url: str | None = None
    source_used: str | None = None  # "direct" | "ezproxy"
    content_class: str | None = None
    error: str | None = None
    page_shows: Literal["abstract", "undecided"] | None = None
    """A publisher page was read, but shows only an abstract or preview, or text that may not be the whole article."""


def _unfinished_page(probe: ProbeResult, doi: str) -> Literal["abstract", "undecided"] | None:
    """What a page shows that was not taken for the article; None when it is no page of the article."""
    if probe.success or not probe.body or probe.status_code is None or probe.status_code >= 400:
        return None
    # The page of an article names its DOI; one that asks whether the reader is a robot does not.
    if doi.casefold() not in unquote(unescape(probe.body.decode("utf-8", errors="replace"))).casefold():
        return None
    if probe.content_class not in {"abstract_page", "undecided_page", "paywall", "login_required"}:
        return None
    shows = read_page(probe.body).shows
    return shows if shows in {"abstract", "undecided"} else None


def _success_with_body(probe: ProbeResult) -> bool:
    return bool(probe.success and probe.body and probe.content_class == "fulltext_html")


def _success_with_pdf(probe: ProbeResult) -> bool:
    return bool(probe.success and probe.body and probe.content_class == "pdf")


class InstitutionalFulltextClient:
    """Retrieve fulltext through direct DOI or EZproxy proxied access."""

    def __init__(self, *, config: EZProxyConfig | None = None) -> None:
        self._config = config or EZProxyConfig.from_env()

    async def get_fulltext_by_doi(self, doi: str) -> InstitutionalFulltextResult:
        """Try direct DOI first, then EZproxy when configured.

        Returns a result whose ``success`` is True only when a publisher page
        was retrieved that holds the article. What any other page of the article
        shows is reported as ``page_shows``, so that the caller goes on to the PDFs.
        """
        if not doi:
            return InstitutionalFulltextResult(success=False, error="no DOI")

        direct = await fetch_direct(doi)
        page_shows = await asyncio.to_thread(_unfinished_page, direct, doi)
        if _success_with_pdf(direct):
            return InstitutionalFulltextResult(
                success=True,
                final_url=direct.final_url,
                source_used="direct",
                content_class=direct.content_class,
            )
        extracted = self._extract_if_html(direct)
        if extracted is not None:
            return InstitutionalFulltextResult(
                success=True,
                text=extracted["text"],
                title=extracted["title"] or None,
                final_url=direct.final_url,
                source_used="direct",
                content_class=direct.content_class,
            )

        if self._config.is_configured:
            ezp = await fetch_ezproxy(doi, config=self._config)
            page_shows = await asyncio.to_thread(_unfinished_page, ezp, doi) or page_shows
            if _success_with_pdf(ezp):
                return InstitutionalFulltextResult(
                    success=True,
                    final_url=ezp.final_url,
                    source_used="ezproxy",
                    content_class=ezp.content_class,
                )
            extracted = self._extract_if_html(ezp)
            if extracted is not None:
                return InstitutionalFulltextResult(
                    success=True,
                    text=extracted["text"],
                    title=extracted["title"] or None,
                    final_url=ezp.final_url,
                    source_used="ezproxy",
                    content_class=ezp.content_class,
                )
            error = ezp.error or f"ezproxy returned content_class={ezp.content_class}"
        else:
            error = direct.error or f"direct returned content_class={direct.content_class}"

        return InstitutionalFulltextResult(success=False, error=error, page_shows=page_shows)

    @staticmethod
    def _extract_if_html(probe: ProbeResult) -> dict[str, str] | None:
        if not _success_with_body(probe) or probe.body is None or probe.final_url is None:
            return None
        return extract_fulltext(probe.body, probe.resolved_url or probe.final_url)
