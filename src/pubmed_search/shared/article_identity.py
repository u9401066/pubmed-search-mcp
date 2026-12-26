"""Deterministic article identity helpers shared across transports and ranking.

This module provides a single canonical article key strategy used by search
ranking, diagnostics, and pipeline execution. The key must be:

- deterministic across process runs
- stable across modules
- tolerant of DOI/title formatting differences

Priority order:
1. DOI (normalized)
2. PMID
3. Title (normalized)
4. Minimal metadata fallback
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import quote

from pubmed_search.shared.script_marks import mark_scripts

_DOI_PREFIXES = (
    "https://doi.org/",
    "http://doi.org/",
    "https://dx.doi.org/",
    "http://dx.doi.org/",
    "doi:",
)
_DOI_URL_SAFE = "/:;()%!$&'*+,=@~"
_INLINE_MARKUP_RE = re.compile(r"</?(?:i|b|u|em|strong|su[bp])>", re.IGNORECASE)

_TITLE_PREFIX_RE = re.compile(
    r"^\s*(?:retracted|withdrawn|expression of concern)(?:\s+article)?\s*[:.]\s*", re.IGNORECASE
)
#: Titles more alike than this differ by spelling, punctuation or a subtitle.
_SAME_TITLE = 0.6

_PMCID = re.compile(
    r"(?:https?://(?:pmc\.ncbi\.nlm\.nih\.gov|(?:www\.)?ncbi\.nlm\.nih\.gov/pmc)/articles/)?(?:pmc)?([1-9][0-9]*)/*"
)


def normalize_article_doi(doi: str | None) -> str:
    """Normalize a DOI for identity comparisons.

    Args:
        doi: Raw DOI string, optionally with URL-style prefixes.

    Returns:
        Normalized lowercase DOI without transport prefixes.
    """
    if not isinstance(doi, str) or not doi:
        return ""

    normalized = doi.strip().lower()
    while prefix := next((prefix for prefix in _DOI_PREFIXES if normalized.startswith(prefix)), None):
        normalized = normalized.removeprefix(prefix).strip()
    return normalized


def doi_resolver_url(doi: str) -> str:
    """Return the ``https://doi.org/`` link for a DOI.

    SICI DOIs contain ``<``, ``>`` and ``#``. Unescaped, ``#`` starts a URL
    fragment and the link opens nothing. An escape that is already present and
    every character of an ordinary DOI stay as they are.
    """
    return "https://doi.org/" + quote(doi, safe=_DOI_URL_SAFE)


def plain_title(title: object) -> str:
    """Return a provider title without its inline formatting markup.

    PubMed EFetch keeps ``<i>``, ``<b>``, ``<u>``, ``<sup>`` and ``<sub>`` in
    titles, and Europe PMC sends the same tags entity-escaped. Superscripts and
    subscripts read as in an abstract (``10^9``, ``CO2``, see
    ``shared.script_marks``); any other ``<`` is title text and stays.
    """
    text = str(title or "")
    if "<" not in text and "&" not in text:
        return text
    return _INLINE_MARKUP_RE.sub("", mark_scripts(html.unescape(text)))


def normalize_article_title(title: str | None) -> str:
    """Normalize a title for deterministic identity fallback.

    Args:
        title: Raw article title.

    Returns:
        Lowercased title with markup and punctuation removed and whitespace collapsed.
    """
    if not title:
        return ""

    normalized = plain_title(title).lower()
    normalized = re.sub(r"[^\w\s]", "", normalized)
    return re.sub(r"\s+", " ", normalized).strip()


def _without_mark(title: str) -> str:
    return normalize_article_title(_TITLE_PREFIX_RE.sub("", title))


def equal_article_title(first: str, second: str) -> bool:
    """Whether two titles have the same letters: case, punctuation, spaces and a mark of retraction do not count."""
    one, other = (_without_mark(title).replace(" ", "") for title in (first, second))
    return bool(one) and one == other


def same_article_title(first: str, second: str) -> bool:
    """Whether two titles can be of one article: spelling, a subtitle and a mark of retraction do not count."""
    one, other = _without_mark(first), _without_mark(second)
    if not (one and other):
        return False
    return one in other or other in one or SequenceMatcher(None, one, other).ratio() >= _SAME_TITLE


def normalize_article_identifier(kind: str, value: str | int | None) -> str:
    """Normalize a provider identifier for cross-source identity matching."""
    # Adapter payloads use strings (and occasionally integer CORE ids). Reject
    # arbitrary truthy objects so mocks or malformed provider values cannot
    # become accidental canonical identities.
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return ""

    normalized = str(value).strip()
    if not normalized:
        return ""

    kind = kind.strip().lower()
    lowered = normalized.lower()
    if kind == "pmc":
        # Anything but a PMCID is no identity: a malformed value would make two
        # copies of one article look like two articles.
        match = _PMCID.fullmatch(lowered)
        return f"PMC{match.group(1)}" if match else ""
    if kind == "openalex":
        return lowered.removeprefix("https://openalex.org/").upper()
    if kind == "arxiv":
        lowered = lowered.removeprefix("https://arxiv.org/abs/").removeprefix("arxiv:")
        return re.sub(r"v\d+$", "", lowered)
    return lowered


def canonical_article_key(article: Any) -> str:
    """Build a deterministic canonical key for an article-like object.

    Args:
        article: Object exposing article attributes such as ``pmid``, ``doi``,
            ``title``, ``primary_source``, ``journal``, and ``year``.

    Returns:
        Canonical identity key for set operations, ranking, and diagnostics.
    """
    doi = normalize_article_doi(getattr(article, "doi", None))
    if doi:
        return f"doi:{doi}"

    pmid = str(getattr(article, "pmid", "") or "").strip()
    if pmid:
        return f"pmid:{pmid}"

    for attr, kind in (
        ("pmc", "pmc"),
        ("openalex_id", "openalex"),
        ("s2_id", "s2"),
        ("core_id", "core"),
        ("arxiv_id", "arxiv"),
    ):
        identifier = normalize_article_identifier(kind, getattr(article, attr, None))
        if identifier:
            return f"{kind}:{identifier}"

    title = normalize_article_title(getattr(article, "title", None))
    if title:
        return f"title:{title}"

    authors = []
    for author in getattr(article, "authors", None) or []:
        authors.append(str(getattr(author, "full_name", None) or getattr(author, "name", None) or author))
    source_records = []
    for source in getattr(article, "sources", None) or []:
        source_records.append(
            {
                "source": getattr(source, "source", None),
                "raw_data": getattr(source, "raw_data", None),
            }
        )
    fallback_payload = {
        "primary_source": getattr(article, "primary_source", None),
        "journal": getattr(article, "journal", None),
        "year": getattr(article, "year", None),
        "publication_date": getattr(article, "publication_date", None),
        "volume": getattr(article, "volume", None),
        "issue": getattr(article, "issue", None),
        "pages": getattr(article, "pages", None),
        "publisher": getattr(article, "publisher", None),
        "abstract": getattr(article, "abstract", None),
        "authors": authors,
        "sources": source_records,
    }
    serialized = json.dumps(fallback_payload, sort_keys=True, default=str, ensure_ascii=False)
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:24]
    return f"fallback:{digest}"
