"""``fulltext``: open-access articles as plain Markdown, or the part of them that was asked for."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pubmed_search.application.fulltext import FulltextRequest
from pubmed_search.application.fulltext.explain import version_note, why_no_text
from pubmed_search.application.fulltext.sections import (
    find_sections,
    find_tables,
    reference_section,
    render_sections,
    search_sections,
)
from pubmed_search.application.fulltext.service import DEFAULT_STRUCTURED_HEDGE_SECONDS
from pubmed_search.application.integrity_report import integrity_text, pubmed_integrity
from pubmed_search.application.records import failure_reason, read_articles, resolve_pmids
from pubmed_search.infrastructure.http.safe_outbound import untrusted_proxy_in_use
from pubmed_search.infrastructure.sources import get_core_client, get_europe_pmc_client, get_unpaywall_client
from pubmed_search.infrastructure.sources.fulltext_builder import build_fulltext_service
from pubmed_search.shared.exceptions import PublicRequestError, PubMedSearchError
from pubmed_search.shared.settings import load_settings

from .inputs import read_identifiers
from .output import EXIT_INCOMPLETE, Output, table, tsv_line

if TYPE_CHECKING:
    import argparse
    from collections.abc import AsyncGenerator, Sequence

    from pubmed_search.application.fulltext import FulltextService, FulltextServiceResult
    from pubmed_search.application.fulltext.sections import FulltextSection, SectionSelection
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

#: Articles read at once; the clients keep their own rate limits.
_CONCURRENCY = 4
#: In a batch the next source is asked this soon, so one slow source does not add up over the articles.
_BATCH_HEDGE_SECONDS = 1.0


@dataclass
class _Article:
    """One article as read, what PubMed says about retractions, and whether PubMed describes this version."""

    result: FulltextServiceResult
    notice: str = ""
    checked: bool = True
    version: str = ""


async def fulltext(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    pattern = _pattern(args.grep)
    if args.format == "tsv" and not (args.toc or args.table or args.grep):
        raise PublicRequestError("--format tsv needs --toc, --table or --grep; an article is text or jsonl")
    given = read_identifiers(args.ids)
    if args.format == "tsv" and args.table and (args.section or len(given.values) > 1):
        raise PublicRequestError(
            "--table with --format tsv prints the tables of one article, without --section; use --format jsonl"
        )
    if args.table and not any(name.strip() for request in args.table for name in request.split(",")):
        raise PublicRequestError("--table needs table numbers or labels, such as 1,3 or S1, or all")
    batch = len(given.values) > 1
    service = build_fulltext_service(
        load_settings(),
        europe_pmc_client=get_europe_pmc_client(),
        unpaywall_client_factory=get_unpaywall_client,
        core_client_factory=get_core_client,
        hedge_seconds=_BATCH_HEDGE_SECONDS if batch else DEFAULT_STRUCTURED_HEDGE_SECONDS,
    )
    output = Output((), "")
    if given.without:
        output.problems.append(f"{given.without} input rows without a PMID were skipped")
    output.lines = _printed(args, searcher, service, given.values, pattern, output)
    return output


async def _printed(
    args: argparse.Namespace,
    searcher: LiteratureSearcher,
    service: FulltextService,
    identifiers: Sequence[str],
    pattern: re.Pattern[str] | None,
    output: Output,
) -> AsyncGenerator[str]:
    """The lines of each article in the order given, as soon as it and those before it are read.

    *output* is kept up to date with every article.
    """
    batch = len(identifiers) > 1
    slots = asyncio.Semaphore(_CONCURRENCY)

    async def read(identifier: str) -> _Article:
        async with slots:
            # The public PMC page may be read for one requested article, never for a batch.
            return await _read(searcher, service, identifier, explicit=not batch)

    form = "grep" if pattern else "toc" if args.toc else "table" if args.table and not args.section else "sections"
    as_rows = args.format == "jsonl" or form in {"grep", "toc"} or args.format == "tsv"
    done = matches = 0
    output.done = f"0 of {len(identifiers)} articles read"
    if form in {"grep", "toc"} and args.format != "jsonl":
        yield tsv_line(_COLUMNS[form])
    tasks = [asyncio.create_task(read(identifier)) for identifier in identifiers]
    try:
        for identifier, task in zip(identifiers, tasks, strict=True):
            problems: list[str] = []
            try:
                article = await task
            except PubMedSearchError as exc:
                output.problems.append(f"{identifier}: not read ({failure_reason(exc)})")
                output.code = EXIT_INCOMPLETE
                continue
            except Exception as exc:
                output.problems.append(f"{identifier}: not read, internal error ({type(exc).__name__}: {exc})")
                output.code = EXIT_INCOMPLETE
                continue
            selection = article.result.section_selection
            if selection is None or not selection.body_available:
                output.problems.append(f"{identifier}: {_why_not(article.result)}")
                output.code = EXIT_INCOMPLETE
                continue
            done += 1
            output.problems += [f"{identifier}: {note}" for note in (article.version, article.notice) if note]
            names = dict(zip(selection.outline, selection.available, strict=True))
            if references := reference_section(article.result.references):
                names[references] = references.title
            sections, missing = _asked_for(args, selection, list(names))
            problems += missing
            if form == "table" and not sections and not missing:
                output.problems.append(f"{identifier}: the article has no tables")
            rows: list[dict[str, Any]] = []
            if pattern:
                cited = [section for section in sections if section is references and not args.section]
                rows = [
                    {"where": where, "text": text}
                    for where, text in search_sections(pattern, [item for item in sections if item not in cited])
                ]
                matches += len(rows)
                if left := len(search_sections(pattern, cited)):
                    output.problems.append(f"{identifier}: {left} more in the reference list (--section references)")
            elif form == "toc":
                rows = [
                    {
                        "section": names[section],
                        "chars": len(section.content),
                        "table_rows": len(section.rows) if section.is_table else None,
                    }
                    for section in sections
                ]
            elif form == "table" and args.format != "text":
                if without := [section.title for section in sections if not section.rows]:
                    problems.append(
                        f"no cells from the source for {'; '.join(without)} (perhaps an image there); --format text prints its text"
                    )
                titles = _short_titles(sections)
                rows = [
                    {"table": titles[section], "cells": list(cells)} for section in sections for cells in section.rows
                ]
            elif args.format == "jsonl":
                rows = [
                    {"section": section.title, "text": section.content, "rows": list(section.rows) or None}
                    for section in sections
                ]
            output.problems += [f"{identifier}: {problem}" for problem in problems]
            if problems or not article.checked:
                output.code = EXIT_INCOMPLETE
            output.done = " | ".join(
                [
                    f"{done} of {len(identifiers)} articles read",
                    *([f"{matches} matches"] if pattern else []),
                    *(["a part asked for is not in the article"] if missing else []),
                    *([] if batch else _provenance(article.result)),
                ]
            )
            if pattern:
                output.summary = [f"matches\t{matches}"]
            else:
                size = sum(len(section.content) for section in sections)
                output.summary.append(tsv_line((identifier, f"{size} characters")))
            if as_rows:
                rows = [{"id": identifier, **row} for row in rows]
                if args.format == "jsonl":
                    printed = table(_COLUMNS[form], rows, "jsonl")
                elif form == "table":
                    # Tables differ in their columns, so rows of several say which one they belong to.
                    several = _names_several_tables(args.table)
                    printed = [tsv_line([row["table"], *row["cells"]] if several else row["cells"]) for row in rows]
                else:
                    printed = [tsv_line(row[name] for name in _COLUMNS[form]) for row in rows]
                for line in printed:
                    yield line
            elif sections:
                if done > 1:
                    yield ""
                if batch or not (args.section or args.table):
                    yield f"{_heading(identifier, article)}\n"
                yield render_sections(sections)
    finally:
        for task in tasks:
            task.cancel()


_COLUMNS = {
    "grep": ("id", "where", "text"),
    "toc": ("id", "section", "chars", "table_rows"),
    "table": ("id", "table", "cells"),
    "sections": ("id", "section", "text", "rows"),
}


def _pattern(regex: str | None) -> re.Pattern[str] | None:
    if regex is None:
        return None
    try:
        # As in ripgrep's smart case; the letter of an escape such as \\S is not a capital.
        exact = any(char.isupper() for char in re.sub(r"\\.", "", regex))
        return re.compile(regex, 0 if exact else re.IGNORECASE)
    except re.error as exc:
        raise PublicRequestError(f"--grep {regex!r} is not a regular expression: {exc}") from None


def _names_several_tables(requests: Sequence[str]) -> bool:
    """Whether more than one table is asked for; what the article has does not change the format."""
    names = [name.strip().lower() for request in requests for name in request.split(",") if name.strip()]
    return len(names) > 1 or "all" in names


def _short_titles(sections: Sequence[FulltextSection]) -> dict[FulltextSection, str]:
    """The label of each table, or its whole path where two tables share a label."""
    labels = [section.path[-1] for section in sections]
    return {section: section.title if labels.count(section.path[-1]) > 1 else section.path[-1] for section in sections}


def _asked_for(
    args: argparse.Namespace, selection: SectionSelection, outline: Sequence[FulltextSection]
) -> tuple[list[FulltextSection], list[str]]:
    """The requested sections in article order, and what the article has instead of a request it lacks."""
    if not (args.table or args.section):
        return list(outline), []
    chosen: set[FulltextSection] = set()
    missing: list[str] = []
    if args.table:
        tables, absent = find_tables(args.table, outline)
        chosen.update(tables)
        if not selection.structured:
            missing.append("this text came without table structure, so its tables cannot be picked out; use --grep")
        elif absent:
            titles = "; ".join(section.title for section in outline if section.is_table)
            missing.append(f"no {', '.join(absent)}; " + (f"it has: {titles}" if titles else "it has no tables"))
    for name in args.section or ():
        found = find_sections(name, outline)
        chosen.update(found)
        if not found:
            headings = "; ".join(dict.fromkeys(section.path[0] for section in outline))
            missing.append(f"no section {name!r}; it has: {headings}")
    return [section for section in outline if section in chosen], missing


async def _read(searcher: LiteratureSearcher, service: FulltextService, identifier: str, *, explicit: bool) -> _Article:
    # Links are printed only for an article without text, which gets them anyway.
    request = FulltextRequest(identifier=identifier, explicit_article_read=explicit, include_pdf_links=False)
    result = await service.retrieve(request)
    if not result.has_retrieved_text:
        return _Article(result)
    try:
        if result.pmid is None:
            # A PMCID or DOI was read without its PMID, under which PubMed lists retractions.
            result.pmid = next(iter((await resolve_pmids(searcher, [identifier])).pmids), None)
        if result.pmid is None:
            return _Article(result, "retraction status unknown: no PubMed record found")
        reading = await read_articles(searcher, [result.pmid])
        reason = reading.reason if reading.failed else ""
    except PubMedSearchError as exc:
        reason = failure_reason(exc)
    if reason:
        return _Article(result, f"retraction status not checked: PubMed did not answer ({reason})", checked=False)
    if result.pmid not in reading.rows:
        return _Article(result, f"retraction status unknown: PubMed has no record of PMID {result.pmid}")
    record = reading.rows[result.pmid]
    return _Article(result, integrity_text(pubmed_integrity(record)), version=version_note(result.title, record))


def _provenance(result: FulltextServiceResult) -> list[str]:
    """Which article the text is of, and where it came from."""
    license_info = result.fulltext_license or {}
    extracted = ", text extracted from the PDF" if result.fulltext_provenance == "derived" else ""
    facts = [
        f"PMID {result.pmid}" if result.pmid else "",
        result.pmcid or "",
        f"doi {result.doi}" if result.doi else "",
        f"source {result.fulltext_source_name}{extracted}" if result.fulltext_source_name else "",
        f"license {license_info.get('type') or license_info.get('url') or 'see text'}" if license_info else "",
    ]
    return [fact for fact in facts if fact]


def _heading(identifier: str, article: _Article) -> str:
    result = article.result
    facts = [
        *_provenance(result),
        article.version,
        article.notice or "no retraction or correction notice in PubMed",
    ]
    return f"# {result.title or identifier}\n\n" + " | ".join(filter(None, facts))


def _why_not(result: FulltextServiceResult) -> str:
    """What stands between the reader and this article."""
    parts = ["no readable full text", *why_no_text(result)]
    if untrusted_proxy_in_use():
        parts.append(
            "a proxy is set, and web pages and PDFs are not read through it unless PUBMED_TRUST_OUTBOUND_PROXY=true"
        )
    if result.pdf_links:
        parts.append("links: " + " ".join(dict.fromkeys(str(link.get("url")) for link in result.pdf_links)))
    return "; ".join(parts)


__all__ = ["fulltext"]
