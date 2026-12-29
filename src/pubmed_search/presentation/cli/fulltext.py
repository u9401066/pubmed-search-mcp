"""``fulltext``: open-access articles as plain Markdown, or the part of them that was asked for."""

from __future__ import annotations

import asyncio
import re
import textwrap
from collections import Counter
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pubmed_search.application.fulltext import FulltextRequest
from pubmed_search.application.fulltext.cited_items import tables_elsewhere, tables_left_out
from pubmed_search.application.fulltext.explain import (
    article_page,
    best_links,
    failures_text,
    free_link,
    has_pmc_page,
    main_reason,
    missing_parts,
    needs_a_browser,
    no_figures,
    other_version,
    reader_settings,
    table_gap_notes,
    temporary_failures,
    text_notes,
    unread_supplements,
    why_no_text,
)
from pubmed_search.application.fulltext.images import PAGE_REFUSED, page_refused, read_images
from pubmed_search.application.fulltext.notices import abstract_with_status, retrieve_with_status
from pubmed_search.application.fulltext.retry import SecondAttempts
from pubmed_search.application.fulltext.sections import (
    AnyPattern,
    FulltextSection,
    caption,
    find_sections,
    find_tables,
    reference_section,
    render_sections,
    search_sections,
    without_sections,
)
from pubmed_search.application.fulltext.service import DEFAULT_STRUCTURED_HEDGE_SECONDS
from pubmed_search.application.fulltext.supplements import SupplementReading, read_supplements
from pubmed_search.application.record_filter import text_pattern
from pubmed_search.application.records import failure_reason, missing_abstract, read_record
from pubmed_search.domain.services.publication_integrity import STATUS_NONE_FOUND
from pubmed_search.domain.value_objects.article_identifiers import parse_article_identifier
from pubmed_search.infrastructure.http.safe_outbound import untrusted_proxy_in_use
from pubmed_search.infrastructure.sources import (
    get_core_client,
    get_europe_pmc_client,
    get_unpaywall_client,
)
from pubmed_search.infrastructure.sources.figure_client import get_figure_client
from pubmed_search.infrastructure.sources.fulltext_builder import build_fulltext_service
from pubmed_search.infrastructure.sources.supplement_files import PMCSupplementFiles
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
    from collections.abc import AsyncGenerator, Mapping, Sequence

    from pubmed_search.application.fulltext import FulltextService, FulltextServiceResult
    from pubmed_search.application.fulltext.sections import SectionSelection
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

#: Articles read at once; the clients keep their own rate limits.
_CONCURRENCY = 4
#: In a batch the next source is asked this soon, so one slow source does not add up over the articles.
_BATCH_HEDGE_SECONDS = 1.0
#: As much of a caption stands in a list of tables.
_CAPTION_CHARS = 100


@dataclass
class _Article:
    """One article as read, what PubMed says about retractions, and whether PubMed describes this version."""

    result: FulltextServiceResult
    notice: str = ""
    checked: bool = True
    version: str = ""
    asked_for_text: bool = True
    """False for an abstract that was asked for alone, once PubMed's record was read."""
    no_abstract: str = ""
    """That the record has no abstract, when it was asked for alone."""
    supplements: SupplementReading | None = None
    """What came of the supplementary files, whose text is the one of the result when they were asked for."""


async def fulltext(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    patterns = {regex: text_pattern(regex) for regex in args.grep or ()}
    if args.fields is not None and not patterns:
        raise PublicRequestError("--fields goes with --grep")
    columns = chosen_columns(args.fields, GREP_FIELDS, (*GREP_FIELDS, *GREP_OPTIONAL_FIELDS))
    asks_for_parts = args.toc or args.table or args.grep
    lists_files = args.supplement == "" and not (asks_for_parts or args.section)
    if args.supplement == "" and not lists_files:
        args.supplement = "all"
    if args.format == "tsv" and not (asks_for_parts or lists_files):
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
        record_reader=partial(read_record, searcher),
    )
    output = Output((), "")
    if given.without:
        output.problems.append(f"{given.without} input rows without a PMID were skipped")
    output.lines = _printed(args, searcher, service, given.values, patterns, columns, output)
    return output


def _prepare_directory(args: argparse.Namespace, *, batch: bool) -> None:
    """Make the directory that ``--out`` names by its slash, or for want of an extension; refuse a wrong use of it."""
    whole = args.format == "text" and not (args.toc or args.grep or args.table)
    if args.images and args.supplement is not None:
        raise PublicRequestError("--images saves the figures of the article; use it without --supplement")
    if args.images:
        is_file_name = args.out is not None and args.out.suffix and not (args.out_is_directory or args.out.is_dir())
        if args.out is None or is_file_name or args.out.is_file():
            raise PublicRequestError("--images needs -o DIR, the directory for the text and the images")
        if not whole or (args.section and not _names_figures(args.section)) or _skips_figures(args):
            raise PublicRequestError("--images saves the figures of the text; use it alone or with --section figures")
    if args.out is not None and not args.out.exists():
        several = batch and args.format == "text" and not (args.toc or args.grep) and not args.out.suffix
        if args.out_is_directory or args.images or several:
            make_directory(args.out)


def _names_figures(sections: Sequence[str] | None) -> bool:
    return any(name.lower().startswith("fig") for name in sections or ())


def _skips_figures(args: argparse.Namespace) -> bool:
    """Whether all figures are to be left out, not only one of them."""
    return any(name.lower() in {"figure", "figures"} for name in _split(args.skip))


def _split(requests: Sequence[str] | None) -> list[str]:
    return [name.strip() for request in requests or () for name in request.split(",") if name.strip()]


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

    whole = not (args.section or args.table)
    form = "grep" if patterns else "toc" if args.toc else "sections" if whole or args.section else "table"
    if args.supplement == "":
        form = "files"
    of_article = args.supplement is None
    figure_images = (
        of_article and form == "sections" and (_names_figures(args.section) or (whole and not _skips_figures(args)))
    )
    abstracts_only = (
        {name.strip().lower() for name in args.section or ()} == {"abstract"}
        and not (args.toc or args.table or args.skip)
        and of_article
        and "cites" not in grep_columns
    )
    second_attempts = SecondAttempts()

    async def read_once(identifier: str) -> _Article:
        async with slots:
            if abstracts_only and (
                found := await abstract_with_status(searcher, service, parse_article_identifier(identifier))
            ):
                result, status = found
                lacking = "" if result.abstract else missing_abstract(status.record)
                return _Article(result, status.notice, status.checked, asked_for_text=False, no_abstract=lacking)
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
            supplements = None if of_article else await read_supplements(result, args.supplement, PMCSupplementFiles())
            return _Article(result, status.notice, status.checked, status.version, supplements=supplements)

    async def read(identifier: str) -> _Article:
        article = await read_once(identifier)
        again = await second_attempts.after(article.result, partial(read_once, identifier)) if batch else None
        return again or article

    headed = form in {"sections", "table"} and args.format == "text" and (batch or whole)
    several_files = args.out is not None and args.out.is_dir()
    suffix = _SUFFIXES["tsv" if args.format == "text" and form in _ROW_FORMS else args.format]
    if not of_article:
        suffix = f"_supplement{suffix}"  # beside the text of the article
    columns = grep_columns if form == "grep" else _COLUMNS[form]
    header = HeaderLine(tsv_line(columns)) if form in _ROW_FORMS and args.format != "jsonl" else None
    matches = printed = 0
    matched = dict.fromkeys(patterns, 0)
    wanted = AnyPattern(tuple(patterns.values()))
    with_supplements: list[str] = []
    unlinked: dict[str, list[str]] = {}
    unread = _Unread()
    imageless: list[str] = []
    skipped: set[str] = set()
    advice = _Advice(args)
    progress = _Progress(len(identifiers), abstracts_only, of_supplements=not of_article)
    output.done = str(progress)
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
            by_words: dict[str, list[FulltextSection]] = {}
            files = article.supplements
            if files is not None:
                problems += files.problems
                notes += [f"{identifier}: {note}" for note in files.notes]
            if files is not None and not (selection and selection.body_available):
                output.problems += notes
                sections, names = [], {}
                progress.read += form == "files" and bool(files.files)
            elif not article.asked_for_text:
                output.problems += notes
                if article.no_abstract:
                    unread.without_abstract.setdefault(article.no_abstract, []).append(identifier)
                    output.code = EXIT_INCOMPLETE
                    output.done = str(progress)
                    continue
                sections = [FulltextSection(("Abstract",), article.result.abstract or "")]
                progress.abstracts += 1
                names = {section: section.title for section in sections}
            elif selection is None or not selection.body_available:
                if not (abstracts_only and article.result.abstract):
                    if batch:
                        unread.add(identifier, article.result, output.problems)
                    else:
                        output.problems.append(f"{identifier}: {_why_not(article.result)}")
                    output.code = EXIT_INCOMPLETE
                    progress.failed += bool(temporary_failures(article.result))
                output.problems += notes
                output.done = str(progress)
                sections, used = without_sections(args.skip or (), _without_text(args, article.result, references))
                skipped.update(name.lower() for name in _split(used))
                if not sections:
                    continue
                progress.abstracts += sections[0] is not references
                names = {section: section.title for section in sections}
            else:
                output.problems += notes
                names = dict(zip(selection.outline, selection.available, strict=True))
                if references:
                    names[references] = references.title
                chosen, missing, by_words = _asked_for(args, selection, list(names))
                progress.read += not (abstracts_only and missing)
                staying, used = without_sections(args.skip or (), list(names))
                skipped.update(name.lower() for name in _split(used))
                sections = [section for section in staying if section in chosen]
                if by_words:
                    picked = "; ".join(
                        f"{words!r}: {', '.join(section.title for section in found)}"
                        for words, found in by_words.items()
                    )
                    output.problems.append(f"{identifier}: picked by caption or heading for {picked}")
                if args.table and (gone := [item.title for item in chosen if item.is_table and item not in sections]):
                    output.problems.append(f"{identifier}: left out by --skip: {'; '.join(gone)}")
                # A table that was itself to be left out is not missed.
                unwanted = [name for name in _split(args.skip) if name.lower().startswith("tab")]
                expected, _ = without_sections(unwanted, selection.outline)
                numbers, elsewhere = tables_elsewhere(sections, expected) if args.section else ([], "")
                if args.skip and whole:
                    numbers, elsewhere = tables_left_out(sections, expected)
                if numbers:
                    # Beside --section a table is added to it; else --table prints the tables alone.
                    how = "add" if args.section else "to read only these:"
                    output.problems.append(f"{identifier}: {elsewhere}; {how} --table {','.join(numbers)}")
                if not headed and whole and of_article:
                    unread_files = unread_supplements(article.result)
                    if batch:
                        with_supplements += [identifier] if unread_files else []
                    else:
                        output.problems += [f"{identifier}: {part}" for part in unread_files]
            if args.table and files is not None and names and files.tables_note:
                missing = [*(note for note in missing if not note.endswith("it has no tables")), files.tables_note]
            problems += [*missing, *incomplete]
            if form == "table" and names and not missing and not any(section.is_table for section in names):
                having = "the article has" if of_article else "these supplementary files have"
                output.problems.append(f"{identifier}: {having} no tables")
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
            elif form == "files":
                rows = [
                    {
                        "number": file.number,
                        "file": file.name,
                        "readable": file.is_readable,
                        "address": file.address or None,
                    }
                    for file in (files.files if files else ())
                ]
            elif form == "toc":
                rows = [
                    {
                        "section": names[section],
                        "chars": len(section.content),
                        "table_rows": len(section.rows) if section.is_table else None,
                        "caption": _short_caption(section) or None,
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
            about: list[str] = []
            if patterns:
                output.summary = [f"matches\t{matches}"]
            elif form == "files":
                about = [f"{len(rows)} supplementary files"]
            else:
                size = f"{sum(len(section.content) for section in sections)} characters"
                kinds = "" if article.result.has_retrieved_text else f"{_lone_part(sections, references)} only, "
                source = article.result.fulltext_source_name if article.asked_for_text else "PubMed"
                about = [kinds + size, *([source] if source else [])]
            refused = page_refused(sections)
            if refused:
                output.problems.append(
                    f"{identifier}: {PAGE_REFUSED}, so image addresses are missing; run again in a few minutes"
                )
            if article.result.has_retrieved_text and of_article:
                advice.add(sections, names)
            if args.images:
                saved = await read_images(
                    sections, Path(output.part).stem, get_figure_client().read_image, page_asked=not batch
                )
                sections = saved.sections
                for name, data in saved.files.items():
                    write_image(args.out / name, data)
                about.append(f"{len(saved.files)} image{'' if len(saved.files) == 1 else 's'}")
                output.problems += [f"{identifier}: {problem}" for problem in saved.problems]
                imageless += [identifier] if saved.on_page else []
                if saved.problems or saved.on_page or refused:
                    output.code = EXIT_INCOMPLETE
                    progress.without_images += 1
                if selection and selection.body_available and selection.structured and (none := no_figures(sections)):
                    output.problems.append(f"{identifier}: {none}")
            if batch and not several_files:
                output.summary += [tsv_line((identifier, *about))] if about else []
            else:
                output.about[output.part] = about
            output.done = " | ".join(
                [
                    str(progress),
                    *([f"{matches} matches{_of_each(matched)}"] if patterns else []),
                    *(["a part asked for is not in the article"] if missing else []),
                    *(["a table is INCOMPLETE"] if incomplete else []),
                    *([] if batch else _provenance(article.result)),
                ]
            )
            if header and several_files:
                yield header
            if args.format == "text" and form in {"sections", "table"} and sections:
                if printed and not several_files:
                    yield ""
                printed += 1
                if headed:
                    yield f"{_heading(identifier, article, _lone_part(sections, references), batch=batch)}\n"
            # Tables differ in their columns, so rows of several say which one they belong to.
            labelled = _names_several_tables(args.table) or any(len(found) > 1 for found in by_words.values())
            for line in _rendered(args, form, columns, identifier, rows, sections, labelled=labelled):
                yield line
        output.hint = str(advice)
        output.problems += [f"cites is empty, {why}: {some(articles)}" for why, articles in unlinked.items()]
        if with_supplements:
            output.problems.append(
                f"supplementary files not read: {some(with_supplements)}; --supplement all reads them"
            )
        if imageless:
            output.problems.append(
                f"image addresses are missing for {some(imageless)}; run each alone, which also looks on its page in "
                f"PMC: pubmed-search fulltext {imageless[0]} -o {args.out}/ --images"
            )
        if progress.read and (
            idle := [name for name in dict.fromkeys(_split(args.skip)) if name.lower() not in skipped]
        ):
            output.problems.append(f"--skip left nothing out for {some(idle)}; --toc lists the names")
        output.problems[:0] = unread.first()
        output.problems += unread.last()
    finally:
        for task in tasks:
            task.cancel()


_SUFFIXES = {"text": ".md", "tsv": ".tsv", "jsonl": ".jsonl"}
#: What is printed as rows with a header, unless as JSON Lines.
_ROW_FORMS = frozenset({"grep", "toc", "files"})
_COLUMNS = {
    "files": ("id", "number", "file", "readable", "address"),
    "toc": ("id", "section", "chars", "table_rows", "caption"),
    "table": ("id", "table", "cells"),
    "sections": ("id", "section", "text", "rows"),
}


@dataclass
class _Progress:
    """How many of the articles were read, for the last line."""

    asked: int
    abstracts_only: bool
    read: int = 0
    abstracts: int = 0
    failed: int = 0
    without_images: int = 0
    of_supplements: bool = False

    def __str__(self) -> str:
        if self.of_supplements:
            return f"supplementary files of {self.read} of {self.asked} articles"
        if self.abstracts_only:
            return f"{self.read + self.abstracts} of {self.asked} abstracts read"
        others = {
            "abstract only for": self.abstracts,
            "temporary failure for": self.failed,
            "images missing for": self.without_images,
        }
        return " | ".join(
            [f"{self.read} of {self.asked} articles read", *(f"{what} {n}" for what, n in others.items() if n)]
        )


class _Advice:
    """The options of use for the articles that were written, said once in a run: only those that apply."""

    _PARTS = ("introduction", "discussion", "references")

    def __init__(self, args: argparse.Namespace) -> None:
        of_text = not (args.toc or args.table or args.grep)
        self._for_images = of_text and args.format == "text" and not args.images
        self._for_parts = of_text and not (args.section or args.skip)
        self._images = "--images" if args.out is not None and args.out.is_dir() else "-o DIR/ --images"
        self._read = self._pictured = 0
        self._found: set[str] = set()

    def add(self, sections: Sequence[FulltextSection], names: Mapping[FulltextSection, str]) -> None:
        self._read += 1
        self._pictured += any(url.startswith("http") for section in sections for url in section.images or ())
        for part in self._PARTS:
            self._found |= {part} if without_sections([part], list(names))[1] else set()

    def __str__(self) -> str:
        """One line, empty when nothing applies."""
        parts = ",".join(part for part in self._PARTS if part in self._found)
        whose = f" of {self._pictured} texts" if self._pictured > 1 else ""
        less = f"to read less: {f'--skip {parts} or ' if parts else ''}--grep REGEX"
        return "; ".join(
            [
                *([f"{self._images} also saves the figures{whose}"] if self._for_images and self._pictured else []),
                *([less] if self._for_parts and self._read else []),
            ]
        )


class _Unread:
    """The articles of a batch without text: one line each, and what several have in common once."""

    def __init__(self) -> None:
        self.without_abstract: dict[str, list[str]] = {}
        self._failed: list[str] = []
        self._checked: list[str] = []
        self._alone: list[str] = []
        self._settings: Counter[str] = Counter()

    def add(self, identifier: str, result: FulltextServiceResult, problems: list[str]) -> None:
        """Keep what is said at the end, and add to *problems* the reason why there is no text."""
        if needs_a_browser(result):
            self._checked.append(article_page(result))
            return
        if failures := temporary_failures(result):
            self._failed.append(f"{identifier} ({failures_text(failures)})")
            return
        self._settings.update(reader_settings(result, behind_proxy=untrusted_proxy_in_use()))
        place = ""
        if has_pmc_page(result):
            self._alone.append(identifier)
        elif link := free_link(result):
            place = f"free copy, not checked: {_address(link)}"
        else:
            place = article_page(result)
        problems.append(f"{identifier}: {'; '.join(filter(None, (main_reason(result), place)))}")

    def first(self) -> list[str]:
        return [
            *([f"temporary failure, not read, run again: {some(self._failed)}"] if self._failed else []),
            *(
                [f"PMC asked for a browser check, not read, open in a browser: {some(self._checked)}"]
                if self._checked
                else []
            ),
        ]

    def last(self) -> list[str]:
        return [
            *(f"{why}: {some(ids)}; run fulltext ID for the text" for why, ids in self.without_abstract.items()),
            *(
                [f"run fulltext ID for each alone, which also reads its page in PMC: {some(self._alone)}"]
                if self._alone
                else []
            ),
            *(f"{setting}: {count} article{'s' if count > 1 else ''}" for setting, count in self._settings.items()),
        ]


def _address(link: Mapping[str, Any]) -> str:
    return str(link.get("url")) + (f" ({version})" if (version := other_version(link)) else "")


def _rendered(
    args: argparse.Namespace,
    form: str,
    columns: Sequence[str],
    identifier: str,
    rows: Sequence[dict[str, Any]],
    sections: Sequence[FulltextSection],
    *,
    labelled: bool,
) -> list[str]:
    """What one article prints in the form asked for; *labelled* rows of tables begin with the label of theirs."""
    if args.format == "jsonl":
        return table(columns, [{"id": identifier, **row} for row in rows], "jsonl")
    if form == "table" and args.format == "tsv":
        return [tsv_line([row["table"], *row["cells"]] if labelled else row["cells"]) for row in rows]
    if form in _ROW_FORMS:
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


def _names_several_tables(requests: Sequence[str] | None) -> bool:
    """Whether more than one table is asked for; what the article has does not change the format."""
    names = _split(requests)
    return len(names) > 1 or "all" in [name.lower() for name in names]


def _short_titles(sections: Sequence[FulltextSection]) -> dict[FulltextSection, str]:
    """The label of each table, or its whole path where two tables share a label."""
    labels = [section.path[-1] for section in sections]
    return {section: section.title if labels.count(section.path[-1]) > 1 else section.path[-1] for section in sections}


def _short_caption(section: FulltextSection) -> str:
    return textwrap.shorten(caption(section), _CAPTION_CHARS, placeholder=" ...")


def _asked_for(
    args: argparse.Namespace, selection: SectionSelection, outline: Sequence[FulltextSection]
) -> tuple[list[FulltextSection], list[str], dict[str, list[FulltextSection]]]:
    """The requested sections in article order, what the article has instead of a request it lacks, and the tables
    that words of a caption or heading stand for.
    """
    chosen: set[FulltextSection] = set()
    missing: list[str] = []
    by_words: dict[str, list[FulltextSection]] = {}
    if args.table:
        tables, absent, by_words = find_tables(args.table, outline)
        chosen.update(tables)
        if not selection.structured:
            missing.append("this text came without table structure, so its tables cannot be picked out; use --grep")
        elif absent:
            titles = "; ".join(
                section.title + (f" ({words})" if (words := _short_caption(section)) else "")
                for section in outline
                if section.is_table
            )
            missing.append(f"no {', '.join(absent)}; " + (f"it has: {titles}" if titles else "it has no tables"))
    for name in args.section or ():
        found = find_sections(name, outline)
        chosen.update(found)
        if not found:
            headings = "; ".join(dict.fromkeys(section.path[0] for section in outline))
            names_figures = selection.structured and name.lower() in {"figure", "figures"}
            lacks = (names_figures and no_figures(outline)) or f"no section {name!r}"
            missing.append(f"{lacks}; it has: {headings}")
    if not (args.section or args.table):
        chosen.update(outline)
    return [section for section in outline if section in chosen], missing, by_words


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


def _heading(identifier: str, article: _Article, part: str, *, batch: bool) -> str:
    result = article.result
    lacking = "no readable full text"
    if batch and has_pmc_page(result):
        lacking = f"its page in PMC was not tried; run fulltext {identifier} alone"
    if needs_a_browser(result):
        lacking = f"the full text was not read: PMC asked for a browser check; open {article_page(result)} in a browser"
    elif temporary_failures(result):
        lacking = "the full text was not read: temporary failure, run again"
    if not article.asked_for_text:
        lacking = "from PubMed, the full text was not asked for"
    facts = [
        *([] if result.has_retrieved_text else [f"{part.upper()} ONLY, {lacking}"]),
        *_provenance(result),
        article.version,
        # A search of saved texts for "retract" or "correct" shall find only articles that have such a notice.
        article.notice or f"integrity in PubMed: {STATUS_NONE_FOUND}",
        *missing_parts(result),
    ]
    return f"# {result.title or identifier}\n\n" + " | ".join(filter(None, facts))


def _why_not(result: FulltextServiceResult) -> str:
    """What the reader can do next about this article, and then what stood in the way."""
    page = article_page(result)
    reasons = why_no_text(result, behind_proxy=untrusted_proxy_in_use())
    # A failure of the moment comes first: asking again helps more than a browser.
    temporary = [reasons.pop(0)] if temporary_failures(result) else []
    links = [_address(link) for link in best_links(result) if link.get("url") != page]
    return "; ".join(
        [
            *(["not read", *temporary] if temporary else ["no readable full text"]),
            *([f"open {page} in a browser"] if page else []),
            *reasons,
            *([f"links that other sources give, not checked: {', '.join(links[:3])}"] if links else []),
        ]
    )


__all__ = ["fulltext"]
