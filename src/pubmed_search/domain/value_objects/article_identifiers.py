"""Strict biomedical article identifier value objects.

The public tools previously normalized identifiers by deleting arbitrary
characters.  That could turn a DOI, typo, or prose fragment into a different
PMID.  These parsers are deliberately fail-closed: a value is either a valid
identifier in its entirety or it is rejected.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import unquote, urlsplit

MAX_IDENTIFIER_CHARS = 512
MAX_PMID_DIGITS = 20
MAX_PMIDS_PER_REQUEST = 1_000
MAX_PMID_BATCH_CHARS = 100_000
_ASCII_CONTROL_LIMIT = 0x20

_PMID_RE = re.compile(rf"[1-9][0-9]{{0,{MAX_PMID_DIGITS - 1}}}")
_PMID_PREFIX_RE = re.compile(r"^(?:pmid|pubmed)\s*:\s*", re.IGNORECASE)
_PMCID_RE = re.compile(rf"(?:pmcid\s*:\s*)?(?:pmc)?([1-9][0-9]{{0,{MAX_PMID_DIGITS - 1}}})", re.IGNORECASE)
# Wiley and others built DOIs from SICIs, for example
# ``10.1002/(sici)1097-0258(19980430)17:8<841::aid-sim781>3.0.co;2-d``. The
# pattern is spelled out so that markup after a plain DOI is still rejected.
SICI_DOI_PATTERN = r"10\.[0-9]{4,9}/[-._;()/:A-Z0-9+]+<[0-9][^<>\s]*>[-._;()/:A-Z0-9]+?;2-[A-Z0-9#+]"
_DOI_RE = re.compile(rf"{SICI_DOI_PATTERN}|10\.[0-9]{{4,9}}/[-._;()/:A-Z0-9]+", re.IGNORECASE)
# 10.64898 replaced 10.1101 for new bioRxiv and medRxiv preprints.
_OPENRXIV_DOI_RE = re.compile(r"10\.(?:1101|64898)/(?:[0-9]{4}\.[0-9]{2}\.[0-9]{2}\.)?([0-9]{8}|[0-9]{6})(?:v[0-9]+)?")
_MEDRXIV_NUMBER_DIGITS = 8
_PMID_BATCH_ITEM = rf"(?:(?:pmid|pubmed)\s*:\s*)?[1-9][0-9]{{0,{MAX_PMID_DIGITS - 1}}}"
_PMID_BATCH_RE = re.compile(rf"{_PMID_BATCH_ITEM}(?:[,;|，；、\s]+{_PMID_BATCH_ITEM})*", re.IGNORECASE)
_PMID_BATCH_ITEM_RE = re.compile(_PMID_BATCH_ITEM, re.IGNORECASE)


class IdentifierValidationError(ValueError):
    """Raised when an article identifier is malformed or ambiguous."""


@dataclass(frozen=True, slots=True)
class ArticleIdentifier:
    """A validated, canonical article identifier."""

    kind: Literal["pmid", "pmcid", "doi"]
    value: str


def _bounded_text(value: object, *, label: str) -> str:
    if not isinstance(value, str):
        raise IdentifierValidationError(f"{label} must be a string")
    text = value.strip()
    if not text:
        raise IdentifierValidationError(f"{label} is empty")
    if len(text) > MAX_IDENTIFIER_CHARS:
        raise IdentifierValidationError(f"{label} exceeds {MAX_IDENTIFIER_CHARS} characters")
    if any(ord(char) < _ASCII_CONTROL_LIMIT or char == "\x7f" for char in text):
        raise IdentifierValidationError(f"{label} contains control characters")
    return text


def _article_url_path(text: str, *, hosts: set[str]) -> str:
    """Read an allowlisted article URL without ever performing network I/O."""
    try:
        parsed = urlsplit(text)
        port = parsed.port
    except ValueError:
        raise IdentifierValidationError("Article URL is malformed") from None
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or (parsed.hostname or "").lower() not in hosts
        or parsed.username is not None
        or parsed.password is not None
        or port is not None
        or parsed.query
        or parsed.fragment
        or "?" in text
        or "#" in text
    ):
        raise IdentifierValidationError("Use an official article URL without credentials, port, query or fragment")
    return parsed.path


def normalize_pmid(value: object) -> str:
    """Return one canonical PMID or raise on malformed/ambiguous input."""
    if isinstance(value, bool):
        raise IdentifierValidationError("PMID must not be boolean")
    if isinstance(value, int):
        text = str(value)
    else:
        text = _bounded_text(value, label="PMID")
        if "://" in text:
            path = _article_url_path(text, hosts={"pubmed.ncbi.nlm.nih.gov"})
            match = re.fullmatch(r"/([1-9][0-9]{0,19})/?", path)
            if match is None:
                raise IdentifierValidationError("PubMed URL must identify exactly one article")
            text = match.group(1)
        else:
            text = _PMID_PREFIX_RE.sub("", text, count=1)
    if _PMID_RE.fullmatch(text) is None:
        raise IdentifierValidationError("PMID must be positive ASCII digits with an optional PMID: prefix")
    return text


def try_normalize_pmid(value: object) -> str | None:
    """Return a canonical PMID, or ``None`` for invalid input."""
    try:
        return normalize_pmid(value)
    except IdentifierValidationError:
        return None


def normalize_pmcid(value: object) -> str:
    """Return a canonical ``PMC<digits>`` identifier."""
    if isinstance(value, bool):
        raise IdentifierValidationError("PMCID must not be boolean")
    text = str(value) if isinstance(value, int) else _bounded_text(value, label="PMCID")
    if "://" in text:
        path = _article_url_path(text, hosts={"pmc.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov"})
        # The modern host uses /articles/, the legacy host /pmc/articles/.
        host = (urlsplit(text).hostname or "").lower()
        prefix = "/articles/" if host == "pmc.ncbi.nlm.nih.gov" else "/pmc/articles/"
        if not path.startswith(prefix):
            raise IdentifierValidationError("PMC URL must identify exactly one article")
        text = path.removeprefix(prefix).removesuffix("/")
        # The legacy path also names an article by its bare number, e.g. OpenAlex ``ids.pmcid``.
        bare_legacy_number = prefix == "/pmc/articles/" and text.isdigit()
        if not text.startswith("PMC") and not bare_legacy_number:
            raise IdentifierValidationError("PMC URL must contain a PMC identifier")
    match = _PMCID_RE.fullmatch(text.strip())
    if match is None:
        raise IdentifierValidationError("PMCID must be positive ASCII digits with an optional PMC/PMCID: prefix")
    return f"PMC{match.group(1)}"


def try_normalize_pmcid(value: object) -> str | None:
    """Return a canonical PMCID, or ``None`` for invalid input."""
    try:
        return normalize_pmcid(value)
    except IdentifierValidationError:
        return None


def normalize_doi(value: object) -> str:
    """Return a canonical DOI while rejecting URL parameters and fragments."""
    text = _bounded_text(value, label="DOI")
    lowered = text.lower()
    if lowered.startswith("doi:"):
        text = text[4:].strip()
    elif "://" in text:
        try:
            parsed = urlsplit(text)
            port = parsed.port
        except ValueError:
            raise IdentifierValidationError("DOI URL is malformed") from None
        if parsed.scheme.lower() not in {"http", "https"}:
            raise IdentifierValidationError("DOI URL must use HTTP or HTTPS")
        if parsed.username is not None or parsed.password is not None or port is not None:
            raise IdentifierValidationError("DOI URL must not contain credentials or a port")
        if (parsed.hostname or "").lower() not in {"doi.org", "dx.doi.org"}:
            raise IdentifierValidationError("DOI URL host must be doi.org")
        if parsed.query or parsed.fragment or "?" in text or "#" in text:
            raise IdentifierValidationError("DOI URL must not contain a query or fragment")
        text = unquote(parsed.path.lstrip("/"))

    text = text.strip().lower()
    if len(text) > MAX_IDENTIFIER_CHARS or _DOI_RE.fullmatch(text) is None:
        raise IdentifierValidationError("DOI does not match the canonical 10.<registrant>/<suffix> form")
    return text


def try_normalize_doi(value: object) -> str | None:
    """Return a canonical DOI, or ``None`` for invalid input."""
    try:
        return normalize_doi(value)
    except IdentifierValidationError:
        return None


def preprint_server_for_doi(value: object) -> Literal["biorxiv", "medrxiv"] | None:
    """Return which openRxiv server issued a DOI, or ``None`` for any other DOI.

    Both registrant prefixes are shared, so the suffix decides: ``10.1101`` is
    also the Cold Spring Harbor Laboratory Press journal prefix (for example
    ``10.1101/gr.107524.110``), and medRxiv numbers have 8 digits where
    bioRxiv numbers have 6.
    """
    match = _OPENRXIV_DOI_RE.fullmatch(try_normalize_doi(value) or "")
    if match is None:
        return None
    return "medrxiv" if len(match.group(1)) == _MEDRXIV_NUMBER_DIGITS else "biorxiv"


def normalize_pmid_batch(value: object, *, allow_last: bool = True) -> list[str]:
    """Parse a bounded PMID batch without silently dropping malformed tokens."""
    if value is None:
        return []
    if isinstance(value, bool):
        raise IdentifierValidationError("PMID batch must not contain booleans")
    if isinstance(value, int):
        return [normalize_pmid(value)]
    if isinstance(value, (list, tuple)):
        if len(value) > MAX_PMIDS_PER_REQUEST:
            raise IdentifierValidationError(f"PMID batch exceeds {MAX_PMIDS_PER_REQUEST} values")
        combined: list[str] = []
        for item in value:
            combined.extend(normalize_pmid_batch(item, allow_last=allow_last))
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if len(text) > MAX_PMID_BATCH_CHARS:
            raise IdentifierValidationError(f"PMID batch exceeds {MAX_PMID_BATCH_CHARS} characters")
        if text.casefold() == "last":
            if not allow_last:
                raise IdentifierValidationError("last is not a PMID")
            return ["last"]
        if _PMID_BATCH_RE.fullmatch(text) is None:
            raise IdentifierValidationError(
                "PMIDs must be positive ASCII digits with optional PMID: prefixes and separators"
            )
        tokens = [match.group() for match in _PMID_BATCH_ITEM_RE.finditer(text)]
        combined = [normalize_pmid(token) for token in tokens]
    else:
        raise IdentifierValidationError("PMID batch must be a string, integer, or list")

    if len(combined) > MAX_PMIDS_PER_REQUEST:
        raise IdentifierValidationError(f"PMID batch exceeds {MAX_PMIDS_PER_REQUEST} values")
    if "last" in combined and len(combined) != 1:
        raise IdentifierValidationError("last cannot be combined with explicit PMIDs")
    return list(dict.fromkeys(combined))


def parse_article_identifier(value: object) -> ArticleIdentifier:
    """Parse one PMID, PMCID, or DOI without extracting substrings."""
    if isinstance(value, bool) or value is None:
        raise IdentifierValidationError("article identifier is missing")
    if isinstance(value, int):
        return ArticleIdentifier("pmid", normalize_pmid(value))
    text = _bounded_text(value, label="article identifier")
    lowered = text.casefold()
    if "://" in text:
        try:
            host = (urlsplit(text).hostname or "").lower()
        except ValueError:
            raise IdentifierValidationError("Article URL is malformed") from None
        if host == "pubmed.ncbi.nlm.nih.gov":
            return ArticleIdentifier("pmid", normalize_pmid(text))
        if host in {"pmc.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov"}:
            return ArticleIdentifier("pmcid", normalize_pmcid(text))
    if lowered.startswith(("pmc", "pmcid")):
        return ArticleIdentifier("pmcid", normalize_pmcid(text))
    if lowered.startswith(("10.", "doi:")) or "://" in text:
        return ArticleIdentifier("doi", normalize_doi(text))
    return ArticleIdentifier("pmid", normalize_pmid(text))


__all__ = [
    "ArticleIdentifier",
    "IdentifierValidationError",
    "MAX_IDENTIFIER_CHARS",
    "MAX_PMID_BATCH_CHARS",
    "MAX_PMID_DIGITS",
    "MAX_PMIDS_PER_REQUEST",
    "normalize_doi",
    "normalize_pmcid",
    "normalize_pmid",
    "normalize_pmid_batch",
    "parse_article_identifier",
    "try_normalize_doi",
    "try_normalize_pmcid",
    "try_normalize_pmid",
]
