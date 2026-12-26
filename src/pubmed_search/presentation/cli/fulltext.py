"""``fulltext``: open-access articles as plain Markdown, or the part of them that was asked for."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pubmed_search.application.fulltext import FulltextRequest
from pubmed_search.application.fulltext.cited_items import tables_elsewhere
from pubmed_search.application.fulltext.explain import (
    article_page,
    best_links,
    missing_parts,
    no_figures,
    notices_of,
    other_version,
    table_gap_notes,
    text_notes,
    why_no_text,
)
from pubmed_search.application.fulltext.images import read_images
from pubmed_search.application.fulltext.notices import retrieve_with_status
from pubmed_search.application.fulltext.sections import (
    AnyPattern,
    FulltextSection,
    find_sections,
    find_tables,
    reference_section,
    render_sections,
    search_sections,
)
from pubmed_search.application.fulltext.service import DEFAULT_STRUCTURED_HEDGE_SECONDS
from pubmed_search.application.record_filter import text_pattern
from pubmed_search.application.records import failure_reason, read_abstract
from pubmed_search.domain.value_objects.article_identifiers import parse_article_identifier
from pubmed_search.infrastructure.http.safe_outbound import untrusted_proxy_in_use
from pubmed_search.infrastructure.sources import (
    get_core_client,
    get_europe_pmc_client,
    get_unpaywall_client,
)
from pubmed_search.infrastructure.sources.figure_client import get_figure_client
from pubmed_search.infrastructure.sources.fulltext_builder import build_fulltext_service
from pubmed_search.shared.exceptions import PublicRequestError, PubMedSearchError
from pubmed_search.shared.settings import load_settings

from .inputs import read_identifiers
from .options import GREP_FIELDS, GREP_OPTIONAL_FIELDS
from .output import (
    EXIT_INCOMPLETE,
    HeaderLine,
    Output,
    chosen_columns,
    make_directory,
    some,
    table,
    tsv_line,
    write_image,
)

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
    patterns = {regex: text_pattern(regex) for regex in args.grep or ()}
    if args.fields is not None and not patterns:
        raise PublicRequestError("--fields goes with --grep")
    columns = chosen_columns(args.fields, GREP_FIELDS, (*GREP_FIELDS, *GREP_OPTIONAL_FIELDS))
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
    _prepare_directory(args, batch=batch)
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
    output.lines = _printed(args, searcher, service, given.values, patterns, columns, output)
    return output


def _prepare_directory(args: argparse.Namespace, *, batch: bool) -> None:
    """Make the directory that ``--out`` names by its slash, or for want of an extension; refuse a wrong use of it."""
    whole = args.format == "text" and not (args.toc or args.grep or args.table)
    if args.images:
        is_file_name = args.out is not None and args.out.suffix and not (args.out_is_directory or args.out.is_dir())
        if args.out is None or is_file_name or args.out.is_file():
            raise PublicRequestError("--images needs -o DIR, the directory for the text and the images")
        if not whole or (args.section and not _names_figures(args.section)):
            raise PublicRequestError("--images saves the figures of the text; use it alone or with --section figures")
    if args.out is not None and not args.out.exists():
        several = batch and args.format == "text" and not (args.toc or args.grep) and not args.out.suffix
        if args.out_is_directory or args.images or several:
            make_directory(args.out)


def _names_figures(sections: Sequence[str] | None) -> bool:
    return any(name.lower().startswith("fig") for name in sections or ())


async def _printed(
    args: argparse.Namespace,
    searcher: LiteratureSearcher,
    service: FulltextService,
    identifiers: Sequence[str],
    patterns: dict[str, re.Pattern[str]],
    grep_columns: Sequence[str],
    output: Output,
) -> AsyncGenerator[str]:
    """The lines of each article in the order given, as soon as it and those before it are read.

    *grep_columns* are those of the passages that *pattern* finds. *output* is kept up to date with every article.
    """
    batch = len(identifiers) > 1
    slots = asyncio.Semaphore(_CONCURRENCY)

    form = "grep" if patterns else "toc" if args.toc else "table" if args.table and not args.section else "sections"
    figure_images = form == "sections" and (not (args.section or args.table) or _names_figures(args.section))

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
            result, status = await retrieve_with_status(
                service.retrieve(request), searcher, service, parse_article_identifier(identifier)
            )
            return _Article(result, status.notice, status.checked, status.version)

    headed = form in {"sections", "table"} and args.format == "text" and (batch or not (args.section or args.table))
    several_files = args.out is not None and args.out.is_dir()
    suffix = _SUFFIXES["tsv" if args.format == "text" and form in {"grep", "toc"} else args.format]
    columns = grep_columns if form == "grep" else _COLUMNS[form]
    header = HeaderLine(tsv_line(columns)) if form in {"grep", "toc"} and args.format != "jsonl" else None
    done = matches = abstracts = printed = 0
    matched = dict.fromkeys(patterns, 0)
    wanted = AnyPattern(tuple(patterns.values()))
    with_supplements: list[str] = []
    unlinked: dict[str, list[str]] = {}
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
            notes = [
                f"{identifier}: {note}"
                for note in (article.version, *text_notes(article.result), article.notice)
                if note
            ]
            if selection is None or not selection.body_available:
                output.problems.append(f"{identifier}: {_why_not(article.result, batch=batch)}")
                output.problems += notes
                output.code = EXIT_INCOMPLETE
                output.done = _progress(done, abstracts, len(identifiers))
                sections = _without_text(args, article.result, references)
                if not sections:
                    continue
                abstracts += sections[0] is not references
                names = {section: section.title for section in sections}
            else:
                output.problems += notes
                done += 1
                names = dict(zip(selection.outline, selection.available, strict=True))
                if references:
                    names[references] = references.title
                sections, missing = _asked_for(args, selection, list(names))
                numbers, elsewhere = tables_elsewhere(sections, selection.outline) if args.section else ([], "")
                if numbers:
                    output.problems.append(f"{identifier}: {elsewhere}; add --table {','.join(numbers)}")
                if not headed and not args.section and not args.table:
                    unread = notices_of(article.result, "supplements_not_read")
                    if batch:
                        with_supplements += [identifier] if unread else []
                    else:
                        output.problems += [f"{identifier}: {part}" for part in unread]
            problems += [*missing, *incomplete]
            if form == "table" and not sections and not missing:
                output.problems.append(f"{identifier}: the article has no tables")
            rows: list[dict[str, Any]] = []
            if patterns:
                cited = [section for section in sections if section is references and not args.section]
                searched = [item for item in sections if item not in cited]
                rows = [
                    {**passage.to_dict(), "cites": list(passage.cites) or None}
                    for passage in search_sections(wanted, searched)
                ]
                matches += len(rows)
                if len(patterns) > 1:
                    for regex, pattern in patterns.items():
                        matched[regex] += len(search_sections(pattern, searched))
                if (
                    rows
                    and "cites" in columns
                    and not (selection and any(item.citations for item in selection.outline))
                ):
                    unlinked.setdefault(_why_unlinked(article.result), []).append(identifier)
                if left := len(search_sections(wanted, cited)):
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
                    *([f"{matches} matches{_of_each(matched)}"] if patterns else []),
                    *(["a part asked for is not in the article"] if missing else []),
                    *(["a table is INCOMPLETE"] if incomplete else []),
                    *([] if batch else _provenance(article.result)),
                ]
            )
            if patterns:
                output.summary = [f"matches\t{matches}"]
            else:
                size = f"{sum(len(section.content) for section in sections)} characters"
                kinds = "" if article.result.has_retrieved_text else f"{_lone_part(sections, references)} only, "
                source = article.result.fulltext_source_name
                output.summary.append(tsv_line((identifier, kinds + size, *([source] if source else []))))
            if args.images:
                saved = await read_images(sections, Path(output.part).stem, get_figure_client().read_image)
                sections = saved.sections
                for name, data in saved.files.items():
                    write_image(args.out / name, data)
                output.summary.append(tsv_line(("images", identifier, len(saved.files))))
                output.problems += [f"{identifier}: {problem}" for problem in saved.problems]
                if saved.problems:
                    output.code = EXIT_INCOMPLETE
                if selection and selection.structured and sections and (none := no_figures(sections)):
                    output.problems.append(f"{identifier}: {none}")
            if header and several_files:
                yield header
            if args.format == "text" and form in {"sections", "table"} and sections:
                if printed and not several_files:
                    yield ""
                printed += 1
                if headed:
                    yield f"{_heading(identifier, article, _lone_part(sections, references))}\n"
            for line in _rendered(args, form, columns, identifier, rows, sections):
                yield line
        output.problems += [f"cites is empty, {why}: {some(articles)}" for why, articles in unlinked.items()]
        if with_supplements:
            output.problems.append(f"supplementary files not read: {some(with_supplements)}")
    finally:
        for task in tasks:
            task.cancel()


_SUFFIXES = {"text": ".md", "tsv": ".tsv", "jsonl": ".jsonl"}
_COLUMNS = {
    "toc": ("id", "section", "chars", "table_rows"),
    "table": ("id", "table", "cells"),
    "sections": ("id", "section", "text", "rows"),
}


def _progress(done: int, abstracts: int, asked: int) -> str:
    return f"{done} of {asked} articles read" + (f" | abstract only for {abstracts}" if abstracts else "")


def _rendered(
    args: argparse.Namespace,
    form: str,
    columns: Sequence[str],
    identifier: str,
    rows: Sequence[dict[str, Any]],
    sections: Sequence[FulltextSection],
) -> list[str]:
    """What one article prints in the form asked for."""
    if args.format == "jsonl":
        return table(columns, [{"id": identifier, **row} for row in rows], "jsonl")
    if form == "table" and args.format == "tsv":
        # Tables differ in their columns, so rows of several say which one they belong to.
        several = _names_several_tables(args.table)
        return [tsv_line([row["table"], *row["cells"]] if several else row["cells"]) for row in rows]
    if form in {"grep", "toc"}:
        return [tsv_line({"id": identifier, **row}.get(name) for name in columns) for row in rows]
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


def _why_unlinked(result: FulltextServiceResult) -> str:
    """Why the text says of no passage which references it cites."""
    selection = result.section_selection
    if selection is None or not selection.body_available:
        return "no full text was read"
    if not (result.structured_xml and selection.structured):
        source = result.fulltext_source_name or "another source"
        return f"only the links in the XML of an article are read, and this text is from {source}"
    if any(section.links for section in selection.outline):
        return "none of the links in the text leads to an entry of the reference list"
    return "the source has no links from the text to a reference list"


def _lone_part(sections: Sequence[FulltextSection], references: FulltextSection | None) -> str:
    """What is printed of an article without a body, whose reference list may follow its abstract."""
    return "reference list" if sections and sections[0] is references else "abstract"


def _of_each(matched: dict[str, int]) -> str:
    """How many passages each of several patterns matches; a passage that several match is printed once."""
    if len(matched) < 2:
        return ""
    return f" of any pattern ({', '.join(f'{regex}: {count}' for regex, count in matched.items())})"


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
            names_figures = selection.structured and name.lower() in {"figure", "figures"}
            lacks = (names_figures and no_figures(outline)) or f"no section {name!r}"
            missing.append(f"{lacks}; it has: {headings}")
    return [section for section in outline if section in chosen], missing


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
        *missing_parts(result),
    ]
    return f"# {result.title or identifier}\n\n" + " | ".join(filter(None, facts))


def _why_not(result: FulltextServiceResult, *, batch: bool) -> str:
    """What the reader can do next about this article, and then what stood in the way."""
    page = article_page(result)
    # Its page in PMC is read for one article only.
    alone = "try it alone, or " if batch and "/pmc.ncbi" in page else ""
    links = [
        str(link.get("url")) + (f" ({version})" if (version := other_version(link)) else "")
        for link in best_links(result)
        if link.get("url") != page
    ]
    return "; ".join(
        [
            "no readable full text",
            *([f"{alone}open {page} in a browser"] if page else []),
            *why_no_text(result, behind_proxy=untrusted_proxy_in_use()),
            *([f"links that other sources give, not checked: {', '.join(links[:3])}"] if links else []),
        ]
    )


__all__ = ["fulltext"]
