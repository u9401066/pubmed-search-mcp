"""``trials``: registrations of ClinicalTrials.gov, and the papers tied to them with the source of each tie."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any

from pubmed_search.application.records import METRIC_FIELDS, citation_count, failure_reason, read_metrics, record_values
from pubmed_search.application.trials.adverse_events import read_adverse_events, term_pattern
from pubmed_search.application.trials.outcomes import outcome_filter, read_outcomes
from pubmed_search.application.trials.papers import ReportedResults, reported_results, trial_papers
from pubmed_search.application.trials.registry import (
    ALLOCATIONS,
    PHASES,
    STATUSES,
    TrialQuery,
    TrialSet,
    read_trials,
    reference_pmids,
    registry_values,
    result_pmids,
    result_sources,
    search_trials,
    trial_values,
)
from pubmed_search.domain.value_objects.trial_numbers import is_ambiguous, trial_address
from pubmed_search.infrastructure.sources.base_client import APIRequestError
from pubmed_search.infrastructure.sources.clinical_trials import get_clinical_trials_client
from pubmed_search.shared.async_utils import RetryableOperationError
from pubmed_search.shared.exceptions import PublicRequestError

from .inputs import TRIALS, read_identifiers
from .options import DEFAULT_FIELDS, DEFAULT_PAGE, FIELDS
from .output import (
    EXIT_INCOMPLETE,
    EXIT_OK,
    Output,
    SourceFailedError,
    chosen_columns,
    shortened,
    some,
    table,
    tsv_line,
)
from .records import unlinked_preprints
from .trial_options import (
    ADVERSE_DEFAULT_FIELDS,
    ADVERSE_FIELDS,
    EVENT_DEFAULT_FIELDS,
    EVENT_FIELDS,
    OUTCOME_DEFAULT_FIELDS,
    OUTCOME_FIELDS,
    PAIR_FIELDS,
    TRIAL_DEFAULT_FIELDS,
    TRIAL_FIELDS,
)

if TYPE_CHECKING:
    import argparse

    from pubmed_search.application.trials.adverse_events import PostedAdverseEvents
    from pubmed_search.application.trials.outcomes import PostedOutcomes
    from pubmed_search.infrastructure.ncbi import LiteratureSearcher


#: Rows of outcomes that a table on the screen has at most; a file, jsonl and --outcome have all.
_OUTCOME_ROWS = 60
#: Characters shown there of a time frame and of each note of the sponsor, unless --fields is given.
_TEXT_START = 150


def _query(args: argparse.Namespace) -> TrialQuery:
    return TrialQuery(
        condition=(args.condition or "").strip(),
        intervention=(args.intervention or "").strip(),
        term=(args.term or "").strip(),
        sponsor=(args.sponsor or "").strip(),
        status=registry_values("--status", args.status or (), STATUSES),
        allocation=registry_values("--allocation", args.allocation or (), ALLOCATIONS),
        phase=registry_values("--phase", args.phase or (), PHASES),
        results=None if args.results is None else args.results == "yes",
        date=args.date,
        since=args.since,
        until=args.until,
    )


def _wants_adverse_events(args: argparse.Namespace) -> bool:
    return args.adverse or args.event is not None


def _wants_outcomes(args: argparse.Namespace) -> bool:
    return args.outcomes or args.outcome is not None


def _table_options(args: argparse.Namespace) -> list[str]:
    """The options given that each ask for another table than the one of registrations."""
    asked = (
        ("--papers", args.papers),
        ("--adverse", _wants_adverse_events(args)),
        ("--outcomes", _wants_outcomes(args)),
    )
    return [option for option, given in asked if given]


async def _trials(args: argparse.Namespace) -> tuple[TrialSet, list[str], list[str], bool]:
    """The registrations asked for, what was run, one line per problem, and whether any is missing."""
    registry = get_clinical_trials_client()
    query = _query(args)
    if args.ids:
        if query.restricted or args.all or args.limit:
            raise PublicRequestError("give registration numbers or a search, not both")
        given = read_identifiers(args.ids, kind=TRIALS)
        found = await read_trials(registry, given.values, together=given.together)
        problems = []
        if found.unknown:
            problems.append(f"ClinicalTrials.gov has no record of {len(found.unknown)}: {some(found.unknown)}")
        if found.renamed:
            moved = [f"{old} is now {new}" for old, new in found.renamed.items()]
            problems.append(f"{len(moved)} earlier numbers: {some(moved)}")
        if given.without:
            problems.append(f"{given.without} input rows without a registration number were skipped")
        if given.only_marked:
            problems.append(
                f"{len(given.only_marked)} numbers stand only in a title or abstract (marked ? in registry), which can "
                f"name another trial than the one reported: {some(given.only_marked)}"
            )
        if found.folded:
            same = [f"{number} is {nct}" for number, nct in found.folded.items()]
            problems.append(f"{len(same)} numbers of other registries belong to a trial listed here: {some(same)}")
        if found.passed_over:
            problems.append(
                f"{len(found.passed_over)} numbers of other registries were passed over, because the same paper names "
                f"a ClinicalTrials.gov number too: {some(found.passed_over)} (give one as an argument for its papers)"
            )
        if doubted := [number for number in found.elsewhere if is_ambiguous(number)]:
            problems.append(
                f"{some(doubted)}: NL or NTR and a few digits is also the name of other things, such as a postal code, "
                "so a paper counts only where PubMed lists the number as a registration or title or abstract show it "
                "as one, such as by the word 'register'"
            )
        if found.elsewhere:
            named = [f"{number} ({name}) {trial_address(number)}" for number, name in found.elsewhere.items()]
            unread = f"{len(named)} belong to registries this command does not read"
            problems.append(
                f"{unread}, so what they posted is not known here. Their records: {some(named)}"
                if _wants_adverse_events(args) or _wants_outcomes(args)
                else f"{unread}; only their number and papers are known here, so no paper can be called older than its "
                f"trial. Their records: {some(named)} (--fields nct,url lists every one)"
            )
        read = len(found.trials) - len(found.elsewhere)
        # The papers of a trial do not depend on its record; every other column does.
        missing = bool(found.unknown or (found.elsewhere and not args.papers))
        return found, [f"{read} of {found.total} trials"], problems, missing
    limit = None if args.all else args.limit or DEFAULT_PAGE
    found = await search_trials(registry, query, limit=limit)
    total = "an unknown number of" if found.total is None else found.total
    facts = [f"{len(found.trials)} of {total} trials", f"searched ClinicalTrials.gov: {query.described()}"]
    problems = []
    if found.undated is None:
        problems.append(f"how many trials have no {query.date} date is unknown; the years leave them out")
    elif found.undated:
        problems.append(f"{found.undated} more match but have no {query.date} date, so the years leave them out")
    expected = found.total if limit is None or found.total is None else min(limit, found.total)
    missing = len(found.trials) != expected
    if missing:
        problems.append(f"the registry listed {len(found.trials)} trials of the {expected} it counted")
    return found, facts, problems, missing


def _digits_only(pairs: list[tuple[str, str]]) -> list[str]:
    if not pairs:
        return []
    return [
        f"{len({pmid for _, pmid in pairs})} papers have the digits of a number asked for in title or abstract without "
        "its registry's name before them (for a Dutch number, without its letters), and are not counted: "
        f"{some([f'{pmid} ({nct})' for nct, pmid in pairs])}"
    ]


def _without_events(posted: PostedAdverseEvents) -> list[str]:
    """One line for each reason why a trial has no row."""
    said = []
    if posted.no_results:
        said.append(f"{len(posted.no_results)} have no posted results, so no row: {some(posted.no_results)}")
    if posted.no_events:
        said.append(
            f"{len(posted.no_events)} have posted results without adverse events, so no row: {some(posted.no_events)}"
        )
    if posted.unmatched:
        shares = {nct: share for nct, share in posted.unmatched.items() if share not in {None, "0"}}
        named = [nct + (f" ({shares[nct]}%)" if nct in shares else "") for nct in posted.unmatched]
        meaning = " (N%: events that are not serious are listed only above it)" if shares else ""
        said.append(f"{len(named)} posted no term that matches, so no row{meaning}: {some(named)}")
    if posted.only_in_notes:
        named = [f"{nct} ({term})" for nct, term in posted.only_in_notes]
        said.append(
            f"{len(named)} terms match only in the sponsor's notes on them, so no row (give the term to see it): "
            f"{some(named)}"
        )
    return said


def _without_outcomes(posted: PostedOutcomes) -> list[str]:
    """One line for each reason why something has no row."""
    said = []
    if posted.no_results:
        said.append(f"{len(posted.no_results)} have no posted results, so no row: {some(posted.no_results)}")
    if posted.no_outcomes:
        said.append(
            f"{len(posted.no_outcomes)} have posted results without outcomes, so no row: {some(posted.no_outcomes)}"
        )
    if posted.unmatched:
        named = [f"{nct} (has {count})" for nct, count in posted.unmatched.items()]
        said.append(
            f"{len(named)} have no outcome with that number or with a title, class or category that matches, so no row: "
            f"{some(named)}; --outcomes lists the outcomes of a trial"
        )
    if posted.no_number:
        named = [f"{nct} {', '.join(map(str, numbers))}" for nct, numbers in posted.no_number.items()]
        said.append(f"{len(named)} have no outcome with these numbers: {some(named)}")
    if posted.only_in_text:
        named = [f"{nct} {number}" for nct, number in posted.only_in_text]
        said.append(
            f"{len(named)} outcomes match only in description, population, time frame or statistic, so no row "
            f"(--outcome NUMBER gives one): {some(named, 20)}"
        )
    if posted.left_out:
        count = sum(posted.left_out.values())
        said.append(
            f"{count} outcomes of {len(posted.left_out)} trials, with {posted.rows_left_out} rows, were left out to keep "
            "the table short; the rows of kind left_out say where. --outcome 2,5 or --outcome REGEX (of titles) gives these in full, --outcome . or -o FILE all"
        )
    return said


def _long_texts(rows: list[dict[str, Any]]) -> int:
    return sum(any(len(text or "") > _TEXT_START for text in (row["time_frame"], *row["notes"])) for row in rows)


def _outcome_values(row: dict[str, Any], *, whole: bool) -> dict[str, Any]:
    """The cells of one row, with the start of long texts unless they are wanted *whole*."""
    row = row | {"group": row["groups"], "group_title": row["group_titles"]}
    if not whole:
        row["notes"] = [shortened(note, _TEXT_START) for note in row["notes"]]
        row["time_frame"] = shortened(row["time_frame"] or "", _TEXT_START)
    return row


async def _outcomes(args: argparse.Namespace, here: list[dict[str, Any]], wanted: Any, columns: list[str]) -> Output:
    """The posted outcomes of the registrations *here*."""
    listed = args.format == "jsonl"
    limit = None if listed or args.out is not None or wanted else _OUTCOME_ROWS
    posted = await read_outcomes(get_clinical_trials_client(), here, wanted, limit=limit)
    rows = posted.rows
    problems = _without_outcomes(posted)
    whole = limit is None or args.fields is not None
    if not whole and (count := _long_texts(rows)):
        problems.append(
            f"notes or time frames of {count} rows are cut after {_TEXT_START} characters (a non-inferiority margin can "
            "be behind that): --outcome, -o FILE or --fields +notes gives them in full"
        )
    if listed and args.fields is None:
        columns = list(OUTCOME_FIELDS)
    return Output(
        table(columns, (_outcome_values(row, whole=whole) for row in rows), args.format),
        "",
        summary=[tsv_line(("rows", len(rows)))],
        problems=problems,
        cut=bool(posted.left_out),
    )


async def trials(args: argparse.Namespace, searcher: LiteratureSearcher) -> Output:
    """One line per registration; with ``--papers`` one per trial and paper; with ``--outcomes`` or ``--adverse`` what it
    posted, by arm."""
    adverse, outcomes = _wants_adverse_events(args), _wants_outcomes(args)
    tables = _table_options(args)
    if len(tables) > 1:
        count = {2: "two", 3: "three"}[len(tables)]
        raise PublicRequestError(f"{' and '.join(tables)} are {count} tables: ask for one at a time")
    if (adverse or outcomes) and not args.ids:
        raise PublicRequestError(
            f"{tables[0]} takes registration numbers: search with --results yes --all --fields nct -o nct.tsv, and "
            "give that file"
        )
    if args.background and not args.papers:
        raise PublicRequestError("--background goes with --papers; the column background_pmids has them per trial")
    if args.papers:
        columns = chosen_columns(args.fields, DEFAULT_FIELDS[1:], (*PAIR_FIELDS, *FIELDS[1:]))
        # What ties a paper to its trial comes first in every row, also when --fields names it.
        columns = list(dict.fromkeys((*PAIR_FIELDS, *columns)))
    elif args.event is not None:
        columns = chosen_columns(args.fields, EVENT_DEFAULT_FIELDS, EVENT_FIELDS)
    elif adverse:
        columns = chosen_columns(args.fields, ADVERSE_DEFAULT_FIELDS, ADVERSE_FIELDS)
    elif outcomes:
        columns = chosen_columns(args.fields, OUTCOME_DEFAULT_FIELDS, OUTCOME_FIELDS)
    else:
        columns = chosen_columns(args.fields, TRIAL_DEFAULT_FIELDS, TRIAL_FIELDS)
    pattern = None if args.event is None else term_pattern(args.event)
    wanted = None if args.outcome is None else outcome_filter(args.outcome)
    posted = None
    try:
        found, facts, problems, incomplete = await _trials(args)
        here = [trial for trial in found.trials if trial["nct"] not in found.elsewhere]
        if outcomes:
            output = await _outcomes(args, here, wanted, columns)
            output.done = " | ".join(facts)
            output.summary.insert(0, tsv_line(("trials", len(found.trials))))
            output.problems = [*problems, *output.problems]
            output.code = EXIT_INCOMPLETE if incomplete else EXIT_OK
            return output
        if adverse:
            posted = await read_adverse_events(get_clinical_trials_client(), here, pattern)
    except (APIRequestError, RetryableOperationError) as exc:
        advice = "try again later"
        if getattr(exc, "status_code", None) == 429:
            advice = (
                "it takes about 50 requests a minute from one address; wait a minute with nothing else asking it, "
                "or narrow the search, such as with --since and --until"
            )
        raise SourceFailedError(f"ClinicalTrials.gov failed ({failure_reason(exc)}): {advice}") from exc
    if posted is not None:
        return Output(
            table(columns, posted.rows, args.format),
            " | ".join(facts),
            summary=[tsv_line(("trials", len(found.trials))), tsv_line(("rows", len(posted.rows)))],
            problems=[*problems, *_without_events(posted)],
            code=EXIT_INCOMPLETE if incomplete else EXIT_OK,
        )
    if args.papers:
        return await _papers(args, searcher, found, columns, facts, problems, incomplete)
    if estimated := sum(1 for trial in found.trials if trial["completion_date_type"] == "ESTIMATED"):
        facts.append(f"the completion date of {estimated} is an estimate")
    if doubtful := [trial["nct"] for trial in found.trials if result_pmids(trial)[1]]:
        problems.append(
            f"{len(doubtful)} have papers entered as results that are older than the trial, or whose citation does "
            f"not show the order: they are in doubtful_pmids, and in result_pmids only if PubMed supports them: "
            f"{some(doubtful, 5)}"
        )
    results = ReportedResults()
    if {"result_pmids", "result_sources"} & {*columns}:
        results = await reported_results(searcher, found.trials)
        incomplete = incomplete or bool(results.unread)
        if results.unread:
            problems.append(
                f"PubMed did not answer for all papers of {len(results.unread)} trials ({results.reason}): "
                f"result_sources says 'pubmed incomplete', and result_pmids may lack papers there"
            )
        problems += _digits_only(results.digits_only)
    unread = {*results.unread}
    sources = {
        trial["nct"]: result_sources(trial, results.pmids.get(trial["nct"], ()), results.qualifiers.get(trial["nct"]))
        for trial in found.trials
    }
    rows = [
        trial_values(trial, sources[trial["nct"]], pubmed_read=trial["nct"] not in unread) for trial in found.trials
    ]
    # The first part of each names the source.
    weak = [nct for nct, papers in sources.items() if papers and all(len(said) > 1 for said in papers.values())]
    if weak and {"result_pmids", "result_sources"} & {*columns}:
        problems.append(
            f"{len(weak)} have only result papers that may not report the trial's outcome, because they are from "
            f"before its primary completion, name other trials or are no trial report (result_sources says which "
            f"of these): {some(weak, 5)}"
        )
    if "result_pmids" in columns:
        empty = [(trial, row) for trial, row in zip(found.trials, rows, strict=True) if not row["result_pmids"]]
        if empty:
            facts.append(
                f"{len(empty)} without a result paper: none is linked to the registration, which does not mean that "
                "none is published"
            )
        if unsupported := [trial["nct"] for trial, _row in empty if reference_pmids(trial, "DERIVED")]:
            problems.append(
                f"{len(unsupported)} have no supported result paper, only some the registry linked by machine, which "
                f"are not in result_pmids: {some(unsupported)} (--papers lists and types them)"
            )
    statuses = Counter(trial["status"] or "not stated" for trial in found.trials)
    return Output(
        table(columns, rows, args.format),
        " | ".join(facts),
        summary=[
            tsv_line(("trials", len(found.trials))),
            *(tsv_line(("status", status, count)) for status, count in statuses.most_common()),
        ],
        problems=problems,
        code=EXIT_INCOMPLETE if incomplete else EXIT_OK,
        cut=found.total is None or len(found.trials) < found.total,
    )


async def _papers(
    args: argparse.Namespace,
    searcher: LiteratureSearcher,
    found: TrialSet,
    columns: list[str],
    facts: list[str],
    problems: list[str],
    incomplete: bool,
) -> Output:
    papers = await trial_papers(searcher, found.trials, background=args.background)
    articles = papers.articles
    if papers.unsearched:
        incomplete = True
        problems.append(
            f"PubMed was not searched for {len(papers.unsearched)} trials ({papers.reason}); "
            f"only the registry's references are listed: {some(papers.unsearched)}"
        )
    if articles.failed:
        incomplete = True
        problems.append(
            f"PubMed did not return {len(articles.failed)} records ({articles.reason}): {some(articles.failed)}"
        )
    if articles.absent:
        problems.append(
            f"the registry refers to {len(articles.absent)} PMIDs PubMed has no record of: {some(articles.absent)}"
        )
    problems += _digits_only(papers.digits_only)
    if papers.background:
        problems.append(
            f"{sum(papers.background.values())} references of {len(papers.background)} trials that the sponsor entered "
            f"as background only were left out, {papers.later_background} of them not shown to be older than the trial "
            "(--background lists them)"
        )
    if unordered := [
        f"{pair.pmid} ({pair.nct})" for pair in papers.pairs if not pair.order_known and pair.nct not in found.elsewhere
    ]:
        problems.append(
            f"{len(unordered)} links are to papers that may be older than the trial: PubMed or the registry gives too "
            f"little of a date to tell: {some(unordered)}"
        )
    metrics = None
    if METRIC_FIELDS & {*columns}:
        metrics = await read_metrics(searcher, list(articles.rows))
        if metrics.failed:
            incomplete = True
            problems.append(f"NIH iCite did not answer for {len(metrics.failed)} records ({metrics.reason})")
        elif without := sum(1 for pmid in articles.rows if citation_count(metrics.rows.get(pmid)) is None):
            facts.append(f"{without} without an iCite citation count")

    completion = {trial["nct"]: trial["primary_completion_date"] for trial in found.trials}
    rows: list[dict[str, Any]] = []
    for pair in papers.pairs:
        values: dict[str, Any] = {"title": pair.citation}
        if pair.pmid:
            values = record_values(articles.rows.get(pair.pmid), metrics.rows.get(pair.pmid) if metrics else None)
        rows.append(
            {
                **values,
                "nct": pair.nct,
                "pmid": pair.pmid,
                "link": list(pair.links),
                "role": pair.role,
                "registrations": pair.registrations,
                "primary_completion": completion[pair.nct],
            }
        )
    tied = {pair.nct for pair in papers.pairs}
    alone = [nct for nct in completion if nct not in tied]
    unsearched = set(papers.unsearched)
    rows += [
        {
            "nct": nct,
            "link": [
                "not_searched" if nct in unsearched else "background_only" if nct in papers.background else "none_found"
            ],
            "primary_completion": completion[nct],
        }
        for nct in alone
    ]
    # Every trial keeps its place, also one without a paper.
    order = {nct: index for index, nct in enumerate(completion)}
    rows.sort(key=lambda row: order[row["nct"]])
    distinct = len({pair.pmid for pair in papers.pairs if pair.pmid})
    listed = {pair.pmid: articles.rows[pair.pmid] for pair in papers.pairs if pair.pmid in articles.rows}
    facts += unlinked_preprints(listed, columns)
    facts.append(f"{len(papers.pairs)} links to {distinct} papers, {len(alone)} trials without one")
    unfound = [nct for nct in alone if nct not in unsearched]
    in_full_text = f' (Europe PMC also searches full texts: "{unfound[0]}")' if unfound else ""
    facts.append(
        f"a paper that names its trial only in the full text{in_full_text} or misspells its number is not found, so a "
        "trial without one may still be published; none is called the primary report"
    )
    roles = Counter(pair.role or "not stated" for pair in papers.pairs)
    return Output(
        table(columns, rows, args.format),
        " | ".join(facts),
        summary=[
            tsv_line(("trials", len(found.trials))),
            tsv_line(("papers", distinct)),
            tsv_line(("without a paper", len(alone))),
            *(tsv_line(("role", role, count)) for role, count in roles.most_common()),
        ],
        problems=problems,
        code=EXIT_INCOMPLETE if incomplete else EXIT_OK,
        cut=found.total is None or len(found.trials) < found.total,
    )


__all__ = ["trials"]
