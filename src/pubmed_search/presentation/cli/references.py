"""``check-refs`` and ``check-quotes``: one line per reference or quote, with a verdict and why."""

from __future__ import annotations

import json
import re
import sys
import time
from collections import Counter
from typing import TYPE_CHECKING, Any

from pubmed_search.application.evidence_check import MAX_CHECK_ITEMS, EvidenceCheckService, EvidenceItem
from pubmed_search.application.integrity_report import integrity_text
from pubmed_search.application.quote_sources import MIN_WORDS, QuoteSourceService
from pubmed_search.application.records import failure_reason
from pubmed_search.application.reference_verification import ReferenceVerificationService
from pubmed_search.application.reference_verification.findings import (
    reference_findings,
    reference_verdict,
    repeated_works,
    summary_remarks,
    wrong_fields,
)
from pubmed_search.infrastructure.sources import get_europe_pmc_client
from pubmed_search.infrastructure.sources.crossref import CrossrefTitles
from pubmed_search.infrastructure.sources.jats import parse_jats_article
from pubmed_search.infrastructure.sources.ncbi_pmc import get_ncbi_pmc_client
from pubmed_search.shared.exceptions import PublicRequestError

from .inputs import read_text
from .options import REFERENCE_DEFAULT_FIELDS, REFERENCE_FIELDS
from .output import EXIT_FOUND, EXIT_INCOMPLETE, EXIT_OK, Output, chosen_columns, table, tsv_line

if TYPE_CHECKING:
    import argparse

    from pubmed_search.application.evidence_check import ItemResult
    from pubmed_search.application.quote_sources import QuoteSource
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
                "wrong_fields": wrong_fields(row) or None,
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
    if args.format == "jsonl":
        # The parts of ``detail`` a program would otherwise have to read out of the text.
        columns = columns if args.fields else list(REFERENCE_FIELDS)
    else:
        rows = [_printed(row, whole=bool(args.fields)) for row in rows]
    return Output(
        table(columns, rows, args.format),
        f"{checked} of {len(rows)} references checked | "
        + ", ".join(f"{count} {verdict}" for verdict, count in verdicts.most_common())
        + "".join(f" | {remark}" for remark in summary_remarks(checks))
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


def _quotes(text: str) -> list[EvidenceItem]:
    """One quote per line; its PMID is empty when the line has none."""
    items: list[EvidenceItem] = []
    for number, line in enumerate(text.splitlines(), start=1):
        tabbed = "\t" in line
        pmid, quote = map(str.strip, line.split("\t", 1) if tabbed else ("", line))
        if not line.strip() or (not items and (pmid.lower() == "pmid" or quote.lower() in {"pmid", "quote"})):
            continue
        # A number and a blank are more likely a PMID than the start of a sentence.
        if not quote or (not tabbed and re.match(r"(?:PMID:?\s*)?\d{5,8}(?:\s|$)", quote, re.IGNORECASE)):
            raise PublicRequestError(
                f"line {number}: expected a PMID, a tab and the quote, or the quote alone to find its source; a quote "
                "that begins with a long number needs the tab before it"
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


def _source_row(source: QuoteSource) -> dict[str, Any]:
    """Verdict, PMID and detail for a quote that came without a PMID."""
    many = source.records > source.compared
    compared = f"{source.records} records have words of it, {source.compared} compared" if many else ""
    if source.verbatim:
        best, *others = source.verbatim
        verdict = _quote_verdict(best)
        flagged = [f"{item.pmid} is {said}" for item in others if (said := _quote_verdict(item)) != "OK"]
        return {
            "verdict": "SEVERAL" if others else "FOUND" if verdict == "OK" else verdict,
            "pmid": "|".join(item.pmid for item in source.verbatim),
            "detail": " | ".join(filter(None, (_quote_detail(best), *flagged, compared))) or None,
        }
    if found := source.elsewhere:
        named = found.get("doi") or f"{found['source']} {found['_epmc_id']}"
        return {
            "verdict": "FOUND",
            "pmid": None,
            "detail": f"verbatim in a record that is not in PubMed, retractions not checked: {named} {found['title']}",
        }
    if source.close:
        detail = " | ".join(filter(None, (_quote_detail(source.close), compared)))
        return {"verdict": "CLOSE", "pmid": source.close.pmid, "detail": detail}
    if source.failure is not None:
        return {
            "verdict": "NOT_CHECKED",
            "pmid": None,
            "detail": f"Europe PMC failed ({failure_reason(source.failure)}), so nothing is known: try again",
        }
    if source.too_short:
        return {"verdict": "TOO_SHORT", "pmid": None, "detail": f"needs {MIN_WORDS} plain words to search for"}
    if lead := source.lead:
        name = lead["pmc_id"] or lead["doi"] or f"{lead['source']} {lead['_epmc_id']}"
        text = f"the full text of {name}{f' (PMID {pmid})' if (pmid := lead['pmid']) else ''}"
        if source.lead_verbatim:
            said = f"but word for word in {text}"
        elif source.lead_text:
            said = f'and {text} has only something like it: "{source.lead_text}"'
        elif source.lead_read:
            said = f"and {text} has its words, but no passage like it was found there (tables and captions not read)"
        else:
            said = f'but {text}, which could not be read here, may have it: a search that ignores words like "not" finds it'
        detail = " | ".join(filter(None, (f"not found in a title or abstract, {said}", compared)))
        return {"verdict": "LEAD", "pmid": None, "detail": detail}
    detail = " | ".join(filter(None, ("not found in titles, abstracts or open full texts", compared)))
    return {"verdict": "NO_SOURCE", "pmid": None, "detail": detail}


async def _article_text(pmcid: str) -> str | None:
    """The sections of an open article in PMC as one text."""
    xml = await get_ncbi_pmc_client().get_article_xml(pmcid)
    return (
        " ".join(section["content"] for section in parse_jats_article(xml, source="NCBI PMC")["sections"])
        if xml
        else None
    )


async def _sources(quotes: list[str], service: EvidenceCheckService) -> list[dict[str, Any]]:
    if not quotes:
        return []
    found = await QuoteSourceService(get_europe_pmc_client(), service, _article_text).find(quotes)
    return [_source_row(source) for source in found]


async def check_quotes(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    items = _quotes(read_text(args.file))
    if not items:
        raise PublicRequestError(f"{args.file}: no quotes found")
    started = time.monotonic()
    service = EvidenceCheckService(searcher)
    cited = [item for item in items if item.pmid]
    results: list[ItemResult] = []
    for start in range(0, len(cited), MAX_CHECK_ITEMS):
        results += (await service.check(cited[start : start + MAX_CHECK_ITEMS])).items
    checked = iter(results)
    found = iter(await _sources([item.quote or "" for item in items if not item.pmid], service))
    rows = [
        {
            "n": number,
            "quote": item.quote,
            **(
                {"verdict": _quote_verdict(result), "pmid": result.pmid, "detail": _quote_detail(result)}
                if item.pmid and (result := next(checked))
                else next(found)
            ),
        }
        for number, item in enumerate(items, start=1)
    ]
    verdicts = Counter(row["verdict"] for row in rows)
    problems = []
    if verdicts["CLOSE"]:
        problems.append(
            f"{verdicts['CLOSE']} are only CLOSE: pmid has the most similar text among the records compared, which can "
            "be another study: do not cite it before you have looked"
        )
    if verdicts["NO_SOURCE"]:
        problems.append(
            f"no source was found for {verdicts['NO_SOURCE']}, which does not mean that they are invented: the text may "
            "be reworded, or stand in a full text that is not open or a source that Europe PMC does not have"
        )
    if verdicts["NOT_CHECKED"]:
        problems.append(f"{verdicts['NOT_CHECKED']} were not looked for, because Europe PMC failed")
    return Output(
        table(["n", "verdict", "pmid", "detail", "quote"], rows, args.format),
        f"{len(rows)} quotes checked against PubMed titles and abstracts | "
        + ", ".join(f"{count} {verdict}" for verdict, count in verdicts.most_common())
        + f" | {_elapsed(started)}",
        summary=[tsv_line(("verdict", verdict, count)) for verdict, count in verdicts.most_common()],
        problems=problems,
        code=EXIT_INCOMPLETE
        if verdicts["NOT_CHECKED"]
        else EXIT_OK
        if verdicts.keys() <= {"OK", "FOUND"}
        else EXIT_FOUND,
    )


__all__ = ["check_quotes", "check_refs"]
