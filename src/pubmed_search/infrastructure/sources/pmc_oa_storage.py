"""Object listing of the PMC Open Access subset (public ``pmc-oa-opendata`` bucket).

PMC's own file URLs answer automated clients with a browser challenge, and
europepmc.org does the same for some networks. NCBI publishes the Open Access
files in a public bucket that needs no key. Each article version is one
``PMC<id>.<version>/`` folder; the article PDF, when there is one, is
``PMC<id>.<version>.pdf``. Not every record has a PDF, so a URL is only built
from a listed object, never from the PMCID alone.
"""

from __future__ import annotations

import re
from urllib.parse import quote, urlencode

from defusedxml import ElementTree

from pubmed_search.domain.value_objects import normalize_pmcid

PMC_OA_HOST = "pmc-oa-opendata.s3.amazonaws.com"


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


def pmc_oa_article_pdf(files: dict[str, str], pmcid: str) -> str | None:
    """URL of the article PDF; supplementary PDFs in the same folder do not count."""
    pattern = re.compile(rf"{normalize_pmcid(pmcid)}\.\d+\.pdf")
    return next((url for name, url in files.items() if pattern.fullmatch(name)), None)


__all__ = ["PMC_OA_HOST", "parse_pmc_oa_listing", "pmc_oa_article_pdf", "pmc_oa_listing_url"]
