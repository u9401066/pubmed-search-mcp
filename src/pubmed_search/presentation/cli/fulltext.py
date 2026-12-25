"""``fulltext``: open-access articles as plain Markdown, or the part of them that was asked for."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pubmed_search.application.fulltext import FulltextRequest
from pubmed_search.application.fulltext.explain import (
    best_links,
    table_gap_notes,
    text_notes,
    version_note,
    why_no_text,
)
from pubmed_search.application.fulltext.sections import (
    FulltextSection,
    find_sections,
    find_tables,
    reference_section,
    render_sections,
    search_sections,
)
from pubmed_search.application.fulltext.service import DEFAULT_STRUCTURED_HEDGE_SECONDS
from pubmed_search.application.integrity_report import integrity_text, pubmed_integrity
from pubmed_search.application.record_filter import text_pattern
from pubmed_search.application.records import failure_reason, read_abstract, read_articles, resolve_pmids
from pubmed_search.infrastructure.http.safe_outbound import untrusted_proxy_in_use
from pubmed_search.infrastructure.sources import get_core_client, get_europe_pmc_client, get_unpaywall_client
from pubmed_search.infrastructure.sources.fulltext_builder import build_fulltext_service
from pubmed_search.shared.exceptions import PublicRequestError, PubMedSearchError
from pubmed_search.shared.settings import load_settings

from .inputs import read_identifiers
from .output import EXIT_INCOMPLETE, HeaderLine, Output, table, tsv_line

if TYPE_CHECKING:
    import argparse
    from collections.abc import AsyncGenerator, Sequence

    from pubmed_search.application.fulltext import FulltextService, FulltextServiceResult
    from pubmed_search.application.fulltext.sections import SectionSelection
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
        abstract_reader=lambda pmid: read_abstract(searcher, pmid),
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

    form = "grep" if pattern else "toc" if args.toc else "table" if args.table and not args.section else "sections"
    figure_images = form == "sections" and (
        not (args.section or args.table) or any(name.lower().startswith("fig") for name in args.section or ())
    )

    async def read(identifier: str) -> _Article:
        async with slots:
            request = FulltextRequest(
                identifier=identifier,
                # The public PMC page may be read for one requested article, never for a batch.
                explicit_article_read=not batch,
                # Links are printed only for an article without text, which gets them anyway.
                include_pdf_links=False,
                figure_images=figure_images,
            )
            return await _read(searcher, service, request)

    several_files = args.out is not None and args.out.is_dir()
    suffix = _SUFFIXES["tsv" if args.format == "text" and form in {"grep", "toc"} else args.format]
    header = HeaderLine(tsv_line(_COLUMNS[form])) if form in {"grep", "toc"} and args.format != "jsonl" else None
    done = matches = abstracts = printed = 0
    output.done = _progress(0, 0, len(identifiers))
    if header and not several_files:
        yield header
    tasks = [asyncio.create_task(read(identifier)) for identifier in identifiers]
    try:
        for identifier, task in zip(identifiers, tasks, strict=True):
            output.part = re.sub(r"[^\w.-]+", "_", identifier) + suffix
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
            references = reference_section(article.result.references)
            missing: list[str] = []
            incomplete = table_gap_notes(article.result)
            kind = text_notes(article.result)
            if selection is None or not selection.body_available:
                output.problems.append(f"{identifier}: {_why_not(article.result)}")
                output.code = EXIT_INCOMPLETE
                output.done = _progress(done, abstracts, len(identifiers))
                sections = _without_text(args, article.result, references)
                if not sections:
                    continue
                abstracts += sections[0] is not references
                names = {section: section.title for section in sections}
            else:
                done += 1
                names = dict(zip(selection.outline, selection.available, strict=True))
                if references:
                    names[references] = references.title
                sections, missing = _asked_for(args, selection, list(names))
            output.problems += [f"{identifier}: {note}" for note in (article.version, *kind, article.notice) if note]
            problems += [*missing, *incomplete]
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
                    _progress(done, abstracts, len(identifiers)),
                    *([f"{matches} matches"] if pattern else []),
                    *(["a part asked for is not in the article"] if missing else []),
                    *(["a table is INCOMPLETE"] if incomplete else []),
                    *([] if batch else _provenance(article.result)),
                ]
            )
            if pattern:
                output.summary = [f"matches\t{matches}"]
            else:
                size = f"{sum(len(section.content) for section in sections)} characters"
                kinds = "" if article.result.has_retrieved_text else f"{_lone_part(sections, references)} only, "
                output.summary.append(tsv_line((identifier, kinds + size)))
            if header and several_files:
                yield header
            if args.format == "text" and form in {"sections", "table"} and sections:
                if printed and not several_files:
                    yield ""
                printed += 1
                if batch or not (args.section or args.table):
                    yield f"{_heading(identifier, article, _lone_part(sections, references))}\n"
            for line in _rendered(args, form, identifier, rows, sections):
                yield line
    finally:
        for task in tasks:
            task.cancel()


_SUFFIXES = {"text": ".md", "tsv": ".tsv", "jsonl": ".jsonl"}
_COLUMNS = {
    "grep": ("id", "where", "text"),
    "toc": ("id", "section", "chars", "table_rows"),
    "table": ("id", "table", "cells"),
    "sections": ("id", "section", "text", "rows"),
}


def _progress(done: int, abstracts: int, asked: int) -> str:
    return f"{done} of {asked} articles read" + (f" | abstract only for {abstracts}" if abstracts else "")


def _rendered(
    args: argparse.Namespace,
    form: str,
    identifier: str,
    rows: Sequence[dict[str, Any]],
    sections: Sequence[FulltextSection],
) -> list[str]:
    """What one article prints in the form asked for."""
    if args.format == "jsonl":
        return table(_COLUMNS[form], [{"id": identifier, **row} for row in rows], "jsonl")
    if form == "table" and args.format == "tsv":
        # Tables differ in their columns, so rows of several say which one they belong to.
        several = _names_several_tables(args.table)
        return [tsv_line([row["table"], *row["cells"]] if several else row["cells"]) for row in rows]
    if form in {"grep", "toc"}:
        return [tsv_line({"id": identifier, **row}.get(name) for name in _COLUMNS[form]) for row in rows]
    return [render_sections(sections)] if sections else []


def _without_text(
    args: argparse.Namespace, result: FulltextServiceResult, references: FulltextSection | None
) -> list[FulltextSection]:
    """The abstract and the reference list of an article without a body, unless another part was asked for."""
    abstract = FulltextSection(("Abstract only",), result.abstract) if result.abstract else None
    known = [section for section in (abstract, references) if section]
    if args.section:
        named = {section for name in args.section for section in find_sections(name, known)}
        return [section for section in known if section in named]
    return [] if args.table else known


def _lone_part(sections: Sequence[FulltextSection], references: FulltextSection | None) -> str:
    """What is printed of an article without a body, whose reference list may follow its abstract."""
    return "reference list" if sections and sections[0] is references else "abstract"


def _pattern(regex: str | None) -> re.Pattern[str] | None:
    return None if regex is None else text_pattern(regex)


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


async def _read(searcher: LiteratureSearcher, service: FulltextService, request: FulltextRequest) -> _Article:
    result = await service.retrieve(request)
    if not (result.has_retrieved_text or result.abstract):
        return _Article(result)
    try:
        if result.pmid is None:
            # A PMCID or DOI was read without its PMID, under which PubMed lists retractions.
            result.pmid = next(iter((await resolve_pmids(searcher, [str(request.identifier)])).pmids), None)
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


def _heading(identifier: str, article: _Article, part: str) -> str:
    result = article.result
    facts = [
        *([] if result.has_retrieved_text else [f"{part.upper()} ONLY, no readable full text"]),
        *_provenance(result),
        article.version,
        article.notice or "no retraction or correction notice in PubMed",
    ]
    return f"# {result.title or identifier}\n\n" + " | ".join(filter(None, facts))


def _why_not(result: FulltextServiceResult) -> str:
    """What stands between the reader and this article."""
    parts = ["no readable full text", *why_no_text(result, behind_proxy=untrusted_proxy_in_use())]
    if result.pdf_links:
        parts.append("links: " + " ".join(str(link.get("url")) for link in best_links(result)[:3]))
    return "; ".join(parts)


__all__ = ["fulltext"]
