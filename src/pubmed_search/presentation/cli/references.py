"""``check-refs`` and ``check-quotes``: one line per reference or quote, with a verdict and why."""

from __future__ import annotations

import json
import sys
import time
from collections import Counter
from typing import TYPE_CHECKING, Any

from pubmed_search.application.evidence_check import MAX_CHECK_ITEMS, EvidenceCheckService, EvidenceItem
from pubmed_search.application.integrity_report import integrity_text
from pubmed_search.application.reference_verification import ReferenceVerificationService
from pubmed_search.application.reference_verification.findings import (
    reference_findings,
    reference_verdict,
    repeated_works,
)
from pubmed_search.infrastructure.sources.crossref import CrossrefTitles
from pubmed_search.shared.exceptions import PublicRequestError

from .inputs import read_text
from .options import REFERENCE_DEFAULT_FIELDS, REFERENCE_FIELDS
from .output import EXIT_FOUND, EXIT_INCOMPLETE, EXIT_OK, Output, chosen_columns, table, tsv_line

if TYPE_CHECKING:
    import argparse

    from pubmed_search.application.evidence_check import ItemResult
    from pubmed_search.application.reference_verification.findings import Verdict
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher

#: References verified together; each batch has a time limit of its own.
_BATCH = 50
_BATCH_SECONDS = 600.0
_FOLLOW_UP_SECONDS = 300.0
#: Characters of a reference that tell the reader which one it is.
_REFERENCE_START = 60


async def check_refs(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    started = time.monotonic()
    columns = chosen_columns(args.fields, REFERENCE_DEFAULT_FIELDS, REFERENCE_FIELDS)
    service = ReferenceVerificationService(
        searcher,
        crossref=CrossrefTitles(),
        total_timeout_seconds=_BATCH_SECONDS,
        follow_up_timeout_seconds=_FOLLOW_UP_SECONDS,
    )
    entries = service.split_references(read_text(args.file))
    if not entries:
        raise PublicRequestError(f"{args.file}: no references found")
    rows: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    failed_sources: set[str] = set()
    for start in range(0, len(entries), _BATCH):
        if start and not args.quiet:
            sys.stderr.write(f"pubmed-search: {start} of {len(entries)} references checked | {_elapsed(started)}\n")
        report = await service.verify_references(entries[start : start + _BATCH])
        failed_sources.update(report["degraded_sources"])
        checks += report["results"]
        rows += [
            {
                "n": start + row["index"],
                "verdict": verdict,
                "wrong_fields": _wrong_fields(row, verdict),
                "pmid": (row["matched_article"] or {}).get("pmid") or None,
                "detail": " | ".join(reference_findings(row)) or None,
                "reference": row["input_reference"],
                "number": row.get("number"),
                "corrections": row["corrections"],
                # Of a match PubMed cannot confirm: another paper's values are no corrections.
                "differences": row.get("differences") or [],
                "notices": row["integrity"]["notices"],
                "record": row["matched_article"],
            }
            for row in report["results"]
            for verdict in [reference_verdict(row)]
        ]
    verdicts = Counter(row["verdict"] for row in rows)
    problems = []
    if repeated := repeated_works(checks):
        named = [f"n {', '.join(map(str, places))} {work}" for work, places in repeated.items()]
        problems.append(f"{len(repeated)} works match more than one reference: {'; '.join(named)}")
    if failed_sources:
        problems.append(f"not every source answered: {', '.join(sorted(failed_sources))}")
    if verdicts["NOT_CHECKED"] or failed_sources:
        code = EXIT_INCOMPLETE
    else:
        code = EXIT_OK if verdicts.keys() <= {"OK", "CORRECTED"} else EXIT_FOUND
    checked = len(rows) - verdicts["NOT_CHECKED"]
    online = sum(1 for row in checks if row.get("cites_online_year") and "corrections_withheld_reason" not in row)
    also_wrong = sum(1 for row in rows if row["wrong_fields"] and row["verdict"] != "FIX")
    if args.format == "jsonl":
        # The parts of ``detail`` a program would otherwise have to read out of the text.
        columns = columns if args.fields else list(REFERENCE_FIELDS)
    else:
        rows = [_printed(row, whole=bool(args.fields)) for row in rows]
    return Output(
        table(columns, rows, args.format),
        f"{checked} of {len(rows)} references checked | "
        + ", ".join(f"{count} {verdict}" for verdict, count in verdicts.most_common())
        + (f" | {online} cite the year of the online publication, not of the issue" if online else "")
        + (f" | {also_wrong} with a notice also have a wrong field" if also_wrong else "")
        + f" | {_elapsed(started)}",
        summary=[tsv_line(("verdict", verdict, count)) for verdict, count in verdicts.most_common()],
        problems=problems,
        code=code,
    )


def _elapsed(started: float) -> str:
    return f"{time.monotonic() - started:.0f} s"


def _printed(row: dict[str, Any], *, whole: bool) -> dict[str, Any]:
    """One row as TSV: lists of records as JSON, and the reference by its first words unless it is asked for."""
    text = row["reference"]
    if not whole and len(text) > _REFERENCE_START:
        row = row | {"reference": f"{text[:_REFERENCE_START].rsplit(None, 1)[0]} ..."}
    structured = {
        name: json.dumps(row[name], ensure_ascii=False) if row[name] else None
        for name in REFERENCE_FIELDS[len(REFERENCE_DEFAULT_FIELDS) :]
    }
    return row | structured


def _wrong_fields(row: dict[str, Any], verdict: Verdict) -> list[str] | None:
    """The fields that differ from the record a verdict is about; ``None`` where the match itself is in doubt.

    A retraction is reported for the record at the cited place or identifier, so every difference from it counts.
    """
    differing = row["corrections"] or (row.get("differences", []) if verdict in {"RETRACTED", "CONCERN"} else [])
    return [item["field"] for item in differing] or None


def _quotes(text: str) -> list[EvidenceItem]:
    items: list[EvidenceItem] = []
    for number, line in enumerate(text.splitlines(), start=1):
        pmid, _, quote = map(str.strip, line.partition("\t"))
        if not line.strip() or (not items and pmid.lower() == "pmid"):
            continue
        if not quote:
            raise PublicRequestError(
                f"line {number}: expected a PMID, a tab and the quote; to find the PMID of a quote, search a few "
                "words of it that stand together: pubmed-search search '\"four words of it\"[tiab:~0]'"
            )
        items.append(EvidenceItem(pmid, quote))
    return items


def _quote_detail(item: ItemResult) -> str | None:
    """Why the item failed and its notices; a verdict about the record does not say that the quote is right."""
    verbatim = "quote is verbatim" if item.quote == "ok" and _quote_verdict(item) != "OK" else ""
    return " | ".join(filter(None, (verbatim, *item.problems, integrity_text(item.integrity)))) or None


def _quote_verdict(item: ItemResult) -> str:
    if item.integrity["caution"]:
        return str(item.integrity["status"]).upper()
    if not item.in_pubmed:
        return "NOT_FOUND"
    if item.integrity.get("is_notice"):
        return "NOTICE"
    return "FAIL" if item.problems else "OK"


async def check_quotes(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    items = _quotes(read_text(args.file))
    if not items:
        raise PublicRequestError(f"{args.file}: no quotes found")
    started = time.monotonic()
    service = EvidenceCheckService(searcher)
    rows: list[dict[str, Any]] = []
    passed = True
    for start in range(0, len(items), MAX_CHECK_ITEMS):
        batch = items[start : start + MAX_CHECK_ITEMS]
        report = await service.check(batch)
        passed = passed and report.passed
        rows += [
            {
                "n": start + result.index,
                "verdict": _quote_verdict(result),
                "pmid": result.pmid,
                "detail": _quote_detail(result),
                "quote": item.quote,
            }
            for item, result in zip(batch, report.items, strict=True)
        ]
    verdicts = Counter(row["verdict"] for row in rows)
    return Output(
        table(["n", "verdict", "pmid", "detail", "quote"], rows, args.format),
        f"{len(rows)} quotes checked against PubMed titles and abstracts | "
        + ", ".join(f"{count} {verdict}" for verdict, count in verdicts.most_common())
        + f" | {_elapsed(started)}",
        summary=[tsv_line(("verdict", verdict, count)) for verdict, count in verdicts.most_common()],
        code=EXIT_OK if passed else EXIT_FOUND,
    )


__all__ = ["check_quotes", "check_refs"]
