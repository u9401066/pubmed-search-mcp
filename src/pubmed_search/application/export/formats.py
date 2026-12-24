"""
Export Formats - Convert article data to various citation formats.

Supported formats:
- RIS: EndNote, Zotero, Mendeley
- BibTeX: LaTeX
- CSV: Excel, data analysis
- MEDLINE: Original PubMed format
- JSON: Programmatic access
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

from pubmed_search.shared.article_identity import doi_resolver_url

logger = logging.getLogger(__name__)

SUPPORTED_FORMATS = ["ris", "bibtex", "csv", "medline", "json"]


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _normalize_author(author: Any) -> str:
    if isinstance(author, str):
        return author
    if isinstance(author, dict):
        for key in ("name", "full_name", "display_name", "author_string"):
            value = author.get(key)
            if value:
                return str(value)
        given = author.get("given_name") or author.get("given") or author.get("fore_name") or author.get("first_name")
        family = author.get("family_name") or author.get("family") or author.get("last_name") or author.get("lastname")
        return " ".join(str(part) for part in (family, given) if part)
    return str(author) if author else ""


def _normalize_string_list(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [_stringify(item) for item in value if item not in (None, "")]
    return [_stringify(value)]


def _normalize_article_for_export(article: dict[str, Any]) -> dict[str, Any]:
    raw_identifiers = article.get("identifiers")
    identifiers: dict[str, Any] = raw_identifiers if isinstance(raw_identifiers, dict) else {}
    raw_urls = article.get("urls")
    urls: dict[str, Any] = raw_urls if isinstance(raw_urls, dict) else {}
    normalized = dict(article)
    normalized["pmid"] = _stringify(article.get("pmid") or identifiers.get("pmid"))
    normalized["doi"] = _stringify(article.get("doi") or identifiers.get("doi"))
    normalized["pmc_id"] = _stringify(
        article.get("pmc_id") or article.get("pmc") or identifiers.get("pmc") or identifiers.get("pmc_id")
    )
    raw_authors = article.get("authors") or []
    if isinstance(raw_authors, (str, dict)):
        raw_authors = [raw_authors]
    normalized["authors"] = [
        name
        for author in (raw_authors if isinstance(raw_authors, (list, tuple)) else [])
        if (name := _normalize_author(author).strip())
    ]
    normalized["keywords"] = _normalize_string_list(article.get("keywords"))
    normalized["mesh_terms"] = _normalize_string_list(article.get("mesh_terms"))
    normalized["publication_types"] = _normalize_string_list(
        article.get("publication_types") or article.get("article_type")
    )
    normalized["pub_date"] = _stringify(article.get("pub_date") or article.get("publication_date"))
    normalized["pubmed_url"] = _stringify(article.get("pubmed_url") or urls.get("pubmed"))
    normalized["doi_url"] = _stringify(article.get("doi_url") or urls.get("doi"))
    normalized["pmc_url"] = _stringify(article.get("pmc_url") or urls.get("pmc"))
    return normalized


def _convert_to_latex(text: str) -> str:
    """
    Convert Unicode special characters to LaTeX commands.

    Uses pylatexenc if available, otherwise falls back to basic mapping.
    """
    if not text:
        return text

    try:
        from pylatexenc.latexencode import unicode_to_latex
    except ImportError:
        pass
    else:
        return str(unicode_to_latex(text))

    # Escape user text before adding accent commands; never escape generated commands twice.
    special = {
        "\\": r"\textbackslash{}",
        "{": r"\{",
        "}": r"\}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
    }
    text = "".join(special.get(char, char) for char in text)
    # Fallback: basic character mapping
    latex_char_map = {
        "ø": r"{\o}",
        "Ø": r"{\O}",
        "æ": r"{\ae}",
        "Æ": r"{\AE}",
        "å": r"{\aa}",
        "Å": r"{\AA}",
        "ö": r"\"o",
        "Ö": r"\"O",
        "ü": r"\"u",
        "Ü": r"\"U",
        "ä": r"\"a",
        "Ä": r"\"A",
        "ß": r"{\ss}",
        "é": r"\'e",
        "É": r"\'E",
        "è": r"\`e",
        "È": r"\`E",
        "ê": r"\^e",
        "Ê": r"\^E",
        "á": r"\'a",
        "Á": r"\'A",
        "à": r"\`a",
        "À": r"\`A",
        "í": r"\'i",
        "Í": r"\'I",
        "ó": r"\'o",
        "Ó": r"\'O",
        "ú": r"\'u",
        "Ú": r"\'U",
        "ñ": r"\~n",
        "Ñ": r"\~N",
        "ç": r"\c{c}",
        "Ç": r"\c{C}",
        "ł": r"{\l}",
        "Ł": r"{\L}",
    }
    for char, latex in latex_char_map.items():
        text = text.replace(char, latex)
    return text


def _strip_html_tags(text: str) -> str:
    """Remove HTML tags from text (e.g., <sup>, <sub>, <i>, <b>)."""
    import re

    if not text:
        return text
    # Remove common HTML tags
    text = re.sub(r"<sup>(.*?)</sup>", r"^\1", text)  # superscript
    text = re.sub(r"<sub>(.*?)</sub>", r"_\1", text)  # subscript
    return re.sub(r"</?[a-zA-Z][^>]*>", "", text)  # all other tags


def _format_author_family_first(author_name: str) -> str:
    """
    Share surname-first ordering; each exporter owns its format-specific escaping.

    Input formats handled:
    - "Kraemer Moritz U G" -> "Kraemer, Moritz U G"
    - "Smith John" -> "Smith, John"
    - "O'Brien Mary Jane" -> "O'Brien, Mary Jane"
    """
    if not author_name:
        return author_name
    author_name = author_name.strip()
    if not author_name:
        return ""

    # If already has comma, assume correct format
    if "," in author_name:
        return author_name

    parts = author_name.strip().split()
    if len(parts) == 1:
        return parts[0]
    # First part is last name, rest are first/middle names
    return f"{parts[0]}, {' '.join(parts[1:])}"


def _book_kind(article: dict[str, Any]) -> str | None:
    """Return ``chapter`` or ``book`` for a book record, ``None`` for an article.

    PubMed book rows carry ``book_accession`` and the book title as ``journal``;
    a whole book repeats that title as its own.
    """
    if article.get("book_accession"):
        return "book" if article.get("title") == article.get("journal") else "chapter"
    return "chapter" if "book-chapter" in _normalize_string_list(article.get("publication_types")) else None


def _authors_family_first(article: dict[str, Any]) -> list[tuple[str, bool]]:
    """Return ("Family, Given", is_group) per author, using ``authors_full`` where it matches.

    Only the split names show that "van der Zee Julie" has a three-word surname
    and that a study group has none.
    """
    names: list[str] = article["authors"]
    details = article.get("authors_full")
    if not isinstance(details, list) or len(details) != len(names):
        details = [None] * len(names)
    formatted: list[tuple[str, bool]] = []
    for name, detail in zip(names, details, strict=True):
        parts = detail if isinstance(detail, dict) else {}
        if parts.get("last_name"):
            given = parts.get("fore_name") or parts.get("initials")
            formatted.append((f"{parts['last_name']}, {given}" if given else str(parts["last_name"]), False))
        elif parts.get("collective_name"):
            formatted.append((name, True))
        else:
            formatted.append((_format_author_family_first(name), False))
    return formatted


def export_ris(articles: list[dict[str, Any]], include_abstract: bool = True) -> str:
    """
    Export articles to RIS format.

    RIS is widely supported by reference managers:
    - EndNote
    - Zotero
    - Mendeley
    - Papers

    RIS Format Specification:
    - TY: Type of reference (JOUR = Journal Article, CHAP = Book Chapter, BOOK = Whole Book)
    - TI/T1: Title
    - AU/A1: Authors (Last, First Middle format)
    - JO/JF: Journal name (full)
    - JA/J2: Journal abbreviation
    - PY/Y1: Publication year
    - VL: Volume
    - IS: Issue
    - SP: Start page
    - EP: End page
    - DO: DOI
    - AN: Accession number (PMID)
    - AB/N2: Abstract
    - KW: Keywords
    - UR: URL
    - SN: ISSN
    - LA: Language
    - DB: Database (PubMed)

    Args:
        articles: List of article dictionaries with metadata.
        include_abstract: Whether to include abstracts (AB field).

    Returns:
        RIS formatted string compatible with EndNote/Zotero/Mendeley.
    """
    lines = []

    for raw_article in articles:
        article = _normalize_article_for_export(raw_article)
        book_kind = _book_kind(article)
        lines.append({"chapter": "TY  - CHAP", "book": "TY  - BOOK"}.get(book_kind or "", "TY  - JOUR"))

        # Title (T1 is more universally supported than TI)
        if article.get("title"):
            lines.append(f"T1  - {article['title']}")
            lines.append(f"TI  - {article['title']}")

        # Authors (one per line, Last, First format)
        for formatted_author, _is_group in _authors_family_first(article):
            lines.append(f"AU  - {formatted_author}")
            lines.append(f"A1  - {formatted_author}")

        # Book title and publisher, or journal (both full and abbreviated)
        if book_kind:
            if book_kind == "chapter" and article.get("journal"):
                lines.append(f"T2  - {article['journal']}")
                lines.append(f"BT  - {article['journal']}")
            if article.get("publisher"):
                lines.append(f"PB  - {article['publisher']}")
        elif article.get("journal"):
            lines.append(f"JO  - {article['journal']}")
            lines.append(f"JF  - {article['journal']}")
            lines.append(f"T2  - {article['journal']}")
        if article.get("journal_abbrev") and not book_kind:
            lines.append(f"JA  - {article['journal_abbrev']}")
            lines.append(f"J2  - {article['journal_abbrev']}")

        # ISSN
        if article.get("issn"):
            lines.append(f"SN  - {article['issn']}")

        # Publication date
        if article.get("year"):
            lines.append(f"PY  - {article['year']}")
            lines.append(f"Y1  - {article['year']}")
            # Add publication date if available
            pub_date = article.get("pub_date", "")
            if pub_date:
                lines.append(f"DA  - {pub_date}")

        # Volume, Issue, Pages
        if article.get("volume"):
            lines.append(f"VL  - {article['volume']}")
        if article.get("issue"):
            lines.append(f"IS  - {article['issue']}")
        if article.get("pages"):
            pages = article["pages"]
            lines.append(f"SP  - {pages.split('-', 1)[0].strip()}")
            # Split pages into start/end if possible
            if "-" in pages:
                _sp, ep = pages.split("-", 1)
                lines.append(f"EP  - {ep.strip()}")

        # Identifiers
        if article.get("pmid"):
            lines.append(f"AN  - {article['pmid']}")
            lines.append(f"C1  - PMID: {article['pmid']}")
            lines.append(f"ID  - {article['pmid']}")
        if article.get("doi"):
            lines.append(f"DO  - {article['doi']}")
        if article.get("pmc_id"):
            lines.append(f"C2  - {article['pmc_id']}")

        # Language
        if article.get("language"):
            lines.append(f"LA  - {article['language']}")
        else:
            lines.append("LA  - eng")

        # Publication type
        if article.get("publication_types"):
            for pub_type in article.get("publication_types", []):
                lines.append(f"M3  - {pub_type}")

        # Abstract
        if include_abstract and article.get("abstract"):
            lines.append(f"AB  - {article['abstract']}")
            lines.append(f"N2  - {article['abstract']}")

        # Keywords (author keywords)
        for kw in article.get("keywords", []):
            lines.append(f"KW  - {kw}")

        # MeSH terms (also as keywords for compatibility)
        for mesh in article.get("mesh_terms", []):
            lines.append(f"KW  - {mesh}")

        # URLs
        if article.get("pmid"):
            lines.append(f"UR  - https://pubmed.ncbi.nlm.nih.gov/{article['pmid']}/")
        if article.get("doi"):
            lines.append(f"L2  - {doi_resolver_url(article['doi'])}")
        if article.get("pmc_id"):
            lines.append(f"L1  - https://www.ncbi.nlm.nih.gov/pmc/articles/{article['pmc_id']}/pdf/")

        # Database
        lines.append("DB  - PubMed")

        # End of record
        lines.append("ER  - ")
        lines.append("")

    # Each list element is one field: continuation-looking provider text cannot create records.
    return "\n".join(" ".join(line.splitlines()) for line in lines)


def export_bibtex(articles: list[dict[str, Any]], include_abstract: bool = True) -> str:
    """
    Export articles to BibTeX format.

    BibTeX is used for LaTeX documents.
    Enhanced format with all fields needed for proper citation.
    Special characters (ø, ü, é, etc.) are converted to LaTeX commands.

    Args:
        articles: List of article dictionaries with metadata.
        include_abstract: Whether to include abstracts.

    Returns:
        BibTeX formatted string compatible with LaTeX/BibLaTeX.
    """
    entries = []
    used_keys: set[str] = set()
    for raw_article in articles:
        article = _normalize_article_for_export(raw_article)
        authors = article["authors"]
        first_author = authors[0].split(",", 1)[0].split()[0] if authors else "Unknown"
        first_author = re.sub(r"[^A-Za-z0-9_-]", "", first_author) or "Unknown"
        year = re.sub(r"[^0-9]", "", _stringify(article.get("year")))
        pmid = re.sub(r"[^A-Za-z0-9_-]", "", article["pmid"])
        identity = pmid or hashlib.sha256(json.dumps(article, sort_keys=True, default=str).encode()).hexdigest()[:12]
        base_key = f"{first_author}{year}_{identity}"
        cite_key = base_key
        suffix = 2
        while cite_key in used_keys:
            cite_key = f"{base_key}_{suffix}"
            suffix += 1
        used_keys.add(cite_key)
        fields: dict[str, str] = {}
        book_kind = _book_kind(article)
        for target, source in (
            ("title", "title"),
            ("journal", "journal"),
            ("shortjournal", "journal_abbrev"),
            ("year", "year"),
            ("month", "month"),
            ("volume", "volume"),
            ("number", "issue"),
            ("issn", "issn"),
            ("doi", "doi"),
            ("pmid", "pmid"),
            ("pmcid", "pmc_id"),
            ("language", "language"),
        ):
            if article.get(source):
                fields[target] = _stringify(article[source])
        if book_kind:
            container = fields.pop("journal", "")
            fields.pop("shortjournal", None)
            if book_kind == "chapter" and container:
                fields["booktitle"] = container
            if article.get("publisher"):
                fields["publisher"] = _stringify(article["publisher"])
        elif article.get("journal_abbrev") and article.get("journal"):
            fields["journaltitle"] = _stringify(article["journal"])
        if article.get("pages"):
            fields["pages"] = re.sub(r"[-–—]+", "--", _stringify(article["pages"]))
        if pmid:
            fields.update(eprint=pmid, eprinttype="pubmed")
        if include_abstract and article.get("abstract"):
            fields["abstract"] = _strip_html_tags(_stringify(article["abstract"]))
        keywords = article["keywords"] + article["mesh_terms"]
        if keywords:
            fields["keywords"] = ", ".join(keywords)
        if article["doi"]:
            fields["url"] = doi_resolver_url(article["doi"])
        elif pmid:
            fields["url"] = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
        # All fields receive one escaping pass, including journal/DOI/author metadata.
        rows = [f"  {name} = {{{_convert_to_latex(value)}}}" for name, value in fields.items()]
        if authors:
            # Braces keep a group name whole; BibTeX would read it as a person.
            names = [
                f"{{{_convert_to_latex(name)}}}" if is_group else _convert_to_latex(name)
                for name, is_group in _authors_family_first(article)
            ]
            rows.append(f"  author = {{{' and '.join(names)}}}")
        entry_type = {"chapter": "incollection", "book": "book"}.get(book_kind or "", "article")
        entries.append(f"@{entry_type}{{{cite_key},\n" + ",\n".join(rows) + "\n}")
    return "\n\n".join(entries)


def export_csv(articles: list[dict[str, Any]], include_abstract: bool = True, delimiter: str = ",") -> str:
    """
    Export articles to CSV format.

    Enhanced CSV with all fields needed for reference management and data analysis.
    Compatible with Excel, EndNote CSV import, and data analysis tools.

    Args:
        articles: List of article dictionaries with metadata.
        include_abstract: Whether to include abstracts.
        delimiter: CSV delimiter (comma or tab).

    Returns:
        CSV formatted string with comprehensive citation data.
    """
    output = io.StringIO()

    # Define comprehensive columns for citation management
    columns = [
        # Core identifiers
        "PMID",
        "DOI",
        "PMC_ID",
        # Title
        "Title",
        # Authors (multiple formats for compatibility)
        "Authors",  # Semicolon-separated full names
        "First_Author",  # For sorting
        "Author_Count",
        # Journal information
        "Journal",
        "Journal_Abbrev",
        "ISSN",
        # Publication details
        "Year",
        "Month",
        "Publication_Date",
        "Volume",
        "Issue",
        "Pages",
        # Content
        "Abstract" if include_abstract else None,
        # Classification
        "Publication_Type",
        "Language",
        # Keywords and indexing
        "Keywords",
        "MeSH_Terms",
        # Links
        "PubMed_URL",
        "DOI_URL",
        "PMC_URL",
    ]
    # Remove None values
    columns = [c for c in columns if c is not None]

    writer = csv.DictWriter(output, fieldnames=columns, delimiter=delimiter, extrasaction="ignore")
    writer.writeheader()

    for raw_article in articles:
        article = _normalize_article_for_export(raw_article)
        authors = article.get("authors", [])
        first_author = authors[0] if authors else ""

        row = {
            # Core identifiers
            "PMID": article.get("pmid", ""),
            "DOI": article.get("doi", ""),
            "PMC_ID": article.get("pmc_id", ""),
            # Title
            "Title": article.get("title", ""),
            # Authors
            "Authors": "; ".join(authors),
            "First_Author": first_author,
            "Author_Count": len(authors),
            # Journal
            "Journal": article.get("journal", ""),
            "Journal_Abbrev": article.get("journal_abbrev", ""),
            "ISSN": article.get("issn", ""),
            # Publication details
            "Year": article.get("year", ""),
            "Month": article.get("month", ""),
            "Publication_Date": article.get("pub_date", ""),
            "Volume": article.get("volume", ""),
            "Issue": article.get("issue", ""),
            "Pages": article.get("pages", ""),
            # Classification
            "Publication_Type": "; ".join(article.get("publication_types", [])),
            "Language": article.get("language", "eng"),
            # Keywords
            "Keywords": "; ".join(article.get("keywords", [])),
            "MeSH_Terms": "; ".join(article.get("mesh_terms", [])),
            # URLs
            "PubMed_URL": f"https://pubmed.ncbi.nlm.nih.gov/{article['pmid']}/" if article.get("pmid") else "",
            "DOI_URL": doi_resolver_url(article["doi"]) if article.get("doi") else "",
            "PMC_URL": f"https://www.ncbi.nlm.nih.gov/pmc/articles/{article['pmc_id']}/"
            if article.get("pmc_id")
            else "",
        }

        if include_abstract:
            row["Abstract"] = article.get("abstract", "")

        writer.writerow(row)  # type: ignore[arg-type]

    return output.getvalue()


def export_medline(articles: list[dict[str, Any]], include_abstract: bool = True) -> str:
    """
    Export articles to MEDLINE format.

    MEDLINE is the original PubMed format.

    Args:
        articles: List of article dictionaries with metadata.

    Returns:
        MEDLINE formatted string.
    """
    lines = []

    for raw_article in articles:
        article = _normalize_article_for_export(raw_article)
        # PMID
        if article.get("pmid"):
            lines.append(f"PMID- {article['pmid']}")

        # Title
        book_kind = _book_kind(article)
        if article.get("title") and book_kind != "book":
            lines.append(f"TI  - {article['title']}")
        if book_kind and article.get("journal"):
            lines.append(f"BTI - {article['journal']}")
        if book_kind and article.get("publisher"):
            lines.append(f"PB  - {article['publisher']}")

        # Authors
        for author in article.get("authors", []):
            lines.append(f"AU  - {author}")

        # Full author info if available
        for author_full in article.get("authors_full") or []:
            if isinstance(author_full, dict):
                full_name = f"{author_full.get('last_name', '')} {author_full.get('fore_name') or author_full.get('first_name', '')}".strip()
                if full_name:
                    lines.append(f"FAU - {full_name}")

        # Journal
        if article.get("journal") and not book_kind:
            lines.append(f"JT  - {article['journal']}")
        if article.get("journal_abbrev") and not book_kind:
            lines.append(f"TA  - {article['journal_abbrev']}")

        # Publication date
        if article.get("year"):
            lines.append(f"DP  - {article['year']}")

        # Volume/Issue/Pages
        if article.get("volume"):
            lines.append(f"VI  - {article['volume']}")
        if article.get("issue"):
            lines.append(f"IP  - {article['issue']}")
        if article.get("pages"):
            lines.append(f"PG  - {article['pages']}")

        # Abstract
        if include_abstract and article.get("abstract"):
            lines.append(f"AB  - {article['abstract']}")

        # DOI
        if article.get("doi"):
            lines.append(f"AID - {article['doi']} [doi]")

        # PMC
        if article.get("pmc_id"):
            lines.append(f"PMC - {article['pmc_id']}")

        # MeSH terms
        for mesh in article.get("mesh_terms", []):
            lines.append(f"MH  - {mesh}")

        # Keywords
        for kw in article.get("keywords", []):
            lines.append(f"OT  - {kw}")

        # Record separator
        lines.append("")

    # Each list element is one field: continuation-looking provider text cannot create records.
    return "\n".join(" ".join(line.splitlines()) for line in lines)


def export_json(articles: list[dict[str, Any]], include_abstract: bool = True, pretty: bool = True) -> str:
    """
    Export articles to JSON format.

    Good for programmatic access and data processing.

    Args:
        articles: List of article dictionaries with metadata.
        include_abstract: Whether to include abstracts.
        pretty: Whether to pretty-print JSON.

    Returns:
        JSON formatted string.
    """
    export_data: dict[str, Any] = {
        "exported_at": datetime.now(tz=timezone.utc).isoformat(),
        "article_count": len(articles),
        "articles": [],
    }

    for raw_article in articles:
        article = _normalize_article_for_export(raw_article)
        export_article = {
            "pmid": article.get("pmid", ""),
            "title": article.get("title", ""),
            "authors": article.get("authors", []),
            "journal": article.get("journal", ""),
            "journal_abbrev": article.get("journal_abbrev", ""),
            "year": article.get("year", ""),
            "volume": article.get("volume", ""),
            "issue": article.get("issue", ""),
            "pages": article.get("pages", ""),
            "doi": article.get("doi", ""),
            "pmc_id": article.get("pmc_id", ""),
            "keywords": article.get("keywords", []),
            "mesh_terms": article.get("mesh_terms", []),
            "urls": {
                "pubmed": f"https://pubmed.ncbi.nlm.nih.gov/{article['pmid']}/" if article.get("pmid") else None,
                "doi": doi_resolver_url(article["doi"]) if article.get("doi") else None,
                "pmc": f"https://www.ncbi.nlm.nih.gov/pmc/articles/{article['pmc_id']}/"
                if article.get("pmc_id")
                else None,
            },
        }

        if include_abstract:
            export_article["abstract"] = article.get("abstract", "")

        export_data["articles"].append(export_article)

    if pretty:
        return json.dumps(export_data, indent=2, ensure_ascii=False)
    return json.dumps(export_data, ensure_ascii=False)


def export_articles(articles: list[dict[str, Any]], fmt: str = "ris", include_abstract: bool = True) -> str:
    """
    Export articles to specified format.

    Args:
        articles: List of article dictionaries.
        fmt: Export format (ris, bibtex, csv, medline, json).
        include_abstract: Whether to include abstracts.

    Returns:
        Formatted string in requested format.

    Raises:
        ValueError: If format is not supported.
    """
    fmt = fmt.lower()

    if fmt not in SUPPORTED_FORMATS:
        raise ValueError(f"Unsupported format: {fmt}. Supported: {SUPPORTED_FORMATS}")

    if fmt == "ris":
        return export_ris(articles, include_abstract)
    if fmt == "bibtex":
        return export_bibtex(articles, include_abstract)
    if fmt == "csv":
        return export_csv(articles, include_abstract)
    if fmt == "medline":
        return export_medline(articles, include_abstract)
    if fmt == "json":
        return export_json(articles, include_abstract)

    raise ValueError(f"Unknown format: {fmt}")
