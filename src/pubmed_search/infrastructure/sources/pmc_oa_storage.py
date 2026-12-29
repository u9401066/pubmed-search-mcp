"""Files of the PMC Open Access subset (public ``pmc-oa-opendata`` bucket).

PMC's own file URLs answer automated clients with a browser challenge, and
europepmc.org does the same for some networks. NCBI publishes the Open Access
files in a public bucket that needs no key. Each article version is one
``PMC<id>.<version>/`` folder; its JATS is ``PMC<id>.<version>.xml`` and the
article PDF, when there is one, ``PMC<id>.<version>.pdf``. Not every record has
a PDF, so a URL is only built from a listed object, never from the PMCID alone.

The bucket also has the author manuscripts of PMC. An article that is not
there can still be in PMC, so an empty listing says nothing about its text, and
an unreadable one says nothing at all.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote, urlencode

from defusedxml import ElementTree

from pubmed_search.domain.value_objects import normalize_pmcid
from pubmed_search.shared.async_utils import RetryableOperationError

from .base_client import (
    APIRequestError,
    BaseAPIClient,
    raise_provider_schema_error,
    raise_sanitized_retryable_error,
)
from .ncbi_pmc import contains_article, parse_pmc_article
from .runtime import get_source_runtime

logger = logging.getLogger(__name__)

PMC_OA_HOST = "pmc-oa-opendata.s3.amazonaws.com"
SECONDS_BETWEEN_REQUESTS = 0.1


def pmc_oa_listing_url(pmcid: str) -> str:
    """URL that lists every stored file of one article."""
    # The trailing dot keeps PMC123 from matching PMC1234.
    query = urlencode({"list-type": 2, "prefix": f"{normalize_pmcid(pmcid)}."})
    return f"https://{PMC_OA_HOST}/?{query}"


def parse_pmc_oa_listing(payload: str | bytes, pmcid: str) -> dict[str, str] | None:
    """Map the file names of the newest article version to their URLs.

    Returns:
        The mapping (empty when the article is not in the Open Access subset),
        or ``None`` when the payload is not a complete bucket listing: an
        article with over 1,000 files is listed in pages, and the newest
        version may be on a later one.
    """
    try:
        root = ElementTree.fromstring(payload)
    except Exception:
        return None
    if root.tag.rsplit("}", 1)[-1] != "ListBucketResult":
        return None
    if any(element.tag.rsplit("}", 1)[-1] == "IsTruncated" and element.text != "false" for element in root):
        return None
    key_pattern = re.compile(rf"{normalize_pmcid(pmcid)}\.(\d+)/([^/]+)")
    versions: dict[int, dict[str, str]] = {}
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] != "Key":
            continue
        match = key_pattern.fullmatch(element.text or "")
        if match:
            url = f"https://{PMC_OA_HOST}/{quote(match.group(0))}"
            versions.setdefault(int(match.group(1)), {})[match.group(2)] = url
    return versions[max(versions)] if versions else {}


def _article_file(files: dict[str, str], pmcid: str, extension: str) -> str | None:
    pattern = re.compile(rf"{normalize_pmcid(pmcid)}\.\d+\.{extension}")
    return next((url for name, url in files.items() if pattern.fullmatch(name)), None)


def pmc_oa_article_pdf(files: dict[str, str], pmcid: str) -> str | None:
    """URL of the article PDF; supplementary PDFs in the same folder do not count."""
    return _article_file(files, pmcid, "pdf")


def pmc_oa_article_xml(files: dict[str, str], pmcid: str) -> str | None:
    """URL of the JATS of the article; other XML files in the same folder do not count."""
    return _article_file(files, pmcid, "xml")


class PMCOpenAccessClient(BaseAPIClient):
    """Reads the JATS of one article version from the bucket."""

    _service_name = "PMC Open Access files"
    # The next source has the same text; waiting for this one gains nothing.
    _MAX_RETRIES = 1

    def __init__(self, timeout: float = 10.0) -> None:
        super().__init__(timeout=timeout, min_interval=SECONDS_BETWEEN_REQUESTS)

    async def get_article_xml(self, pmcid: str) -> str | None:
        """The JATS of the newest version, or ``None`` when the article is not among the files.

        Raises:
            APIRequestError: The files were not listed completely or the listed one was not given, so nothing is known.
        """
        try:
            listing = await self._make_request(pmc_oa_listing_url(pmcid), expect_json=False)
            files = parse_pmc_oa_listing(listing, pmcid) if isinstance(listing, str) else None
            if files is None:
                raise_provider_schema_error(self._service_name)
            url = pmc_oa_article_xml(files, pmcid)
            if url is None:
                return None
            xml = await self._make_request(url, expect_json=False)
            if not isinstance(xml, str) or not contains_article(xml):
                raise_provider_schema_error(self._service_name)
            return xml
        except APIRequestError:
            raise
        except RetryableOperationError as exc:
            raise_sanitized_retryable_error(self._service_name, exc)
        except Exception as exc:
            logger.warning("Reading the PMC Open Access files failed (%s)", type(exc).__name__)
            raise APIRequestError(self._service_name) from None

    def parse_article_xml(self, xml_content: str) -> dict[str, Any]:
        """:func:`parse_pmc_article` of this service."""
        return parse_pmc_article(xml_content, source=self._service_name)


def get_pmc_open_access_client() -> PMCOpenAccessClient:
    """Return the runtime-owned client of the bucket."""
    return get_source_runtime().get_or_create_client(("pmc_open_access",), PMCOpenAccessClient)


__all__ = [
    "PMC_OA_HOST",
    "PMCOpenAccessClient",
    "get_pmc_open_access_client",
    "parse_pmc_oa_listing",
    "pmc_oa_article_pdf",
    "pmc_oa_article_xml",
    "pmc_oa_listing_url",
]
