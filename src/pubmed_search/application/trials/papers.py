"""The papers tied to registered trials, each with where the tie comes from.

Design:
    No single link is reliable. The registry's ``DERIVED`` references are made
    by machine from PubMed's databank list, which also names trials a paper
    merely mentions, and it misses papers that give the number only in their
    abstract. ``RESULT`` and ``BACKGROUND`` references are the sponsor's own
    statement, and neither can be relied on: some sponsors enter their whole
    reading list as results, others the trial's own report as background.
    So the registry's references are combined with a PubMed search for the
    number, and every pair keeps all of its sources, what the paper says it is,
    and how many registrations the paper lists. The type the sponsor chose is a
    source and never replaces what the paper says.

    PubMed also finds the number in parts of the record that say little about
    the paper, such as an author's competing interests in another trial. Such a
    pair is only ``mentioned``. Every trial is searched on its own terms: a paper
    tied to one trial by its databank list may still mention another one asked for.

    No paper is called the primary report: nothing here can establish that.

    :func:`reported_results` answers the narrower question which papers report
    a trial, for a table of trials: the papers whose databank list, title or
    abstract has the number and that :func:`trial_papers` would call a
    ``trial_report``. That a paper is typed as a trial does not make it the
    report of this one's results, so what speaks against it is said with it: it
    appeared before the primary completion (an interim or baseline report at
    best) or names other trials. The papers the sponsor entered as results are
    read for the same signs, with or without the number: guidelines, letters and
    protocols are among them. A paper with neither is not found, so nothing here
    shows that a trial is unpublished.

Maintenance:
    PubMed does not hold full texts. A paper that gives the number only there
    is not found, and callers have to say so.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pubmed_search.application.records import Reading, failure_reason, read_articles
from pubmed_search.domain.services.partial_dates import appeared_before, iso_period, period
from pubmed_search.domain.services.study_design import classify_study_design
from pubmed_search.domain.services.trial_report import stated_role
from pubmed_search.domain.value_objects.trial_numbers import (
    has_digits_only,
    is_ambiguous,
    parse_trial_number,
    registrations,
    spellings,
    trial_numbers,
)
from pubmed_search.shared.exceptions import PubMedSearchError

from .registry import BEFORE_COMPLETION, completion, older_than_trial, result_pmids, started

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from pubmed_search.application.records import RecordSource
    from pubmed_search.domain.services.partial_dates import Period
    from pubmed_search.domain.value_objects.trial_numbers import TrialNumber

#: Registration numbers looked for in one search, and the most papers one search hands out.
_NUMBERS_PER_SEARCH = 40
_TRIALS_PER_RESULT_SEARCH = 100
_WINDOW = 9_999
#: Papers looked at in one search for the number of one trial.
_PAPERS_PER_SEARCH = 200

RESULT, DERIVED, BACKGROUND = "registry:RESULT", "registry:DERIVED", "registry:BACKGROUND"
DATABANK, TEXT, ELSEWHERE = "pubmed:databank", "pubmed:abstract", "pubmed:other"
_REPORT = "trial_report"
#: Sources in the order a pair names them.
_SOURCES = (RESULT, DERIVED, DATABANK, TEXT, ELSEWHERE, BACKGROUND)


@dataclass(frozen=True)
class TrialPaper:
    """One paper tied to one trial.

    Attributes:
        pmid: ``None`` for a registry reference without a PubMed record.
        links: Where the tie comes from.
        role: What the paper states it is, with ``?`` when read from its text; ``None`` when it does not
            say. ``before_start`` cannot report the trial, and ``mentioned`` has the number only outside
            its title, abstract and databank list.
        registrations: Trial registrations the paper's databank list, title and abstract name in the
            registry of the trial; ``None`` when the record was not read.
        citation: The registry's citation, for a reference without a PMID.
        order_known: Whether the dates say if a paper that was read is older than the trial.
    """

    nct: str
    pmid: str | None
    links: tuple[str, ...]
    role: str | None = None
    registrations: int | None = None
    citation: str | None = None
    order_known: bool = True


@dataclass(frozen=True)
class TrialPapers:
    """Every pair found, the PubMed records behind them, and what could not be looked up.

    Attributes:
        unsearched: Trials PubMed could not be searched for; only registry references are listed for them.
        reason: Why the last of these searches failed.
        background: Trials with references left out because the sponsor entered them as background and
            nothing else ties them to the trial, with how many.
        later_background: How many of these are not older than their trial, or may not be, so that one
            could be its report.
        digits_only: ``(trial, PMID)`` where title or abstract have the trial's digits without its registry's name or letters.
            These are not among the pairs.
    """

    pairs: list[TrialPaper]
    articles: Reading
    unsearched: list[str] = field(default_factory=list)
    reason: str = ""
    background: dict[str, int] = field(default_factory=dict)
    later_background: int = 0
    digits_only: list[tuple[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class ReportedResults:
    """The papers that report each trial as far as PubMed's records tell.

    Attributes:
        pmids: By trial, the papers PubMed holds with its number; a trial without one is absent.
        qualifiers: By trial and PMID, also for papers the sponsor entered as results, what speaks against it as
            the report of this trial's results: the role it states, ``before_completion``, that it names several
            trials (``3_trials``) or not this one but another (``another_trial``), or that PubMed has no record
            of it (``not_in_pubmed``).
        unread: Trials whose papers PubMed could not be searched for, or did not all return.
        reason: Why the last of these requests failed.
        digits_only: ``(trial, PMID)`` where title or abstract have the trial's digits without its registry's name or letters.
    """

    pmids: dict[str, list[str]] = field(default_factory=dict)
    qualifiers: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)
    unread: list[str] = field(default_factory=list)
    reason: str = ""
    digits_only: list[tuple[str, str]] = field(default_factory=list)


def _numbers(trial: Mapping[str, Any]) -> tuple[str, ...]:
    """The trial's number, its earlier ones, which older papers cite, and those of other registries asked for."""
    return (trial["nct"], *trial.get("aliases", ()), *trial.get("other_numbers", ()))


def _clause(trials: Sequence[Mapping[str, Any]], *, anywhere: bool = False, loose: bool = True) -> str:
    """A search for the numbers of *trials* in the forms PubMed may hold.

    It covers databank list, title and abstract, or the whole record with *anywhere*, but never the whole record
    for a number that is also something else: Dutch ones are postal codes in addresses. A *loose* form is
    never searched there, and :func:`_named` has to confirm it.
    """
    clauses = []
    for number in dict.fromkeys(number for trial in trials for number in _numbers(trial)):
        fields = ("all",) if anywhere and not is_ambiguous(number) else ("si", "tiab")
        for form in spellings(number):
            if form.within is not None:
                clauses += [f'"{form.text}"[tiab:~{form.within}]'] if loose else []
            elif form.loose:
                clauses += [f'"{form.text}"[{name}]' for name in ("si", "tiab")] if loose else []
            else:
                clauses += [f'"{form.text}"[{name}]' for name in fields]
    return " OR ".join(clauses)


async def _search(source: RecordSource, query: str) -> list[str]:
    snapshot = await source.esearch_snapshot(query, retmax=_WINDOW, use_history=False)
    pmids = list(dict.fromkeys(map(str, snapshot["pmids"])))
    if len(pmids) != snapshot["count"]:
        raise PubMedSearchError(f"PubMed counted {snapshot['count']} papers and listed {len(pmids)}")
    return pmids


def _named(article: Mapping[str, Any]) -> tuple[set[TrialNumber], set[TrialNumber]]:
    """Registration numbers in the databank list, and in title and abstract."""
    text = f"{article.get('title') or ''}\n{article.get('abstract') or ''}"
    entries = (trial_numbers(entry, listed=True) for entry in article.get("databank_entries") or ())
    return set().union(*entries), trial_numbers(text)


def _trial_by_number(trials: Sequence[Mapping[str, Any]]) -> dict[TrialNumber, str]:
    return {
        number: trial["nct"]
        for trial in reversed(trials)
        for given in reversed(_numbers(trial))
        if (number := parse_trial_number(given))
    }


def _ties(
    named: Mapping[str, tuple[set[TrialNumber], set[TrialNumber]]], current: Mapping[TrialNumber, str]
) -> list[tuple[str, str, str]]:
    """``(trial, PMID, link)`` for every one of the *current* numbers a record names."""
    return [
        (current[number], pmid, link)
        for pmid, sides in named.items()
        for link, numbers in zip((DATABANK, TEXT), sides, strict=True)
        for number in numbers
        if number in current
    ]


def _digits_only(
    articles: Mapping[str, Mapping[str, Any]],
    named: Mapping[str, tuple[set[TrialNumber], set[TrialNumber]]],
    current: Mapping[TrialNumber, str],
) -> list[tuple[str, str]]:
    """``(trial, PMID)`` for records that have the digits of a *current* number and not the number itself."""
    by_digits: dict[str, list[TrialNumber]] = {}
    for number in current:
        by_digits.setdefault(re.sub(r"\D", "", number.value), []).append(number)
    pairs: dict[tuple[str, str], None] = {}
    for pmid, sides in named.items():
        text = f"{articles[pmid].get('title') or ''}\n{articles[pmid].get('abstract') or ''}"
        for digits in sorted(by_digits.keys() & set(re.findall(r"\d+", text))):
            for number in by_digits[digits]:
                if number not in sides[0] | sides[1] and has_digits_only(number, text):
                    pairs[current[number], pmid] = None
    return list(pairs)


async def reported_results(source: RecordSource, trials: Sequence[Mapping[str, Any]]) -> ReportedResults:
    """The papers of each trial that carry its number and are typed as a trial, protocols and the like apart.

    Those the sponsor entered as results are read too. One search covers many trials, and a search that fails
    leaves only its own trials unread.
    """
    found: dict[str, None] = {}
    unread: list[str] = []
    reason = ""
    for start in range(0, len(trials), _TRIALS_PER_RESULT_SEARCH):
        batch = trials[start : start + _TRIALS_PER_RESULT_SEARCH]
        try:
            found.update(dict.fromkeys(await _search(source, _clause(batch))))
        except PubMedSearchError as exc:
            unread += [trial["nct"] for trial in batch]
            reason = failure_reason(exc)
    links: dict[tuple[str, str], set[str]] = {
        (trial["nct"], pmid): {RESULT} for trial in trials for pmid in result_pmids(trial)[0]
    }
    found.update(dict.fromkeys(pmid for _nct, pmid in links))
    articles = await read_articles(source, list(found), needs=["databank_entries"])
    if articles.failed:
        # Which trial an unread paper belongs to is unknown.
        unread, reason = [trial["nct"] for trial in trials], articles.reason
    named = {pmid: _named(article) for pmid, article in articles.rows.items()}
    starts = {trial["nct"]: started(trial) for trial in trials}
    current = _trial_by_number(trials)
    for nct, pmid, link in _ties(named, current):
        links.setdefault((nct, pmid), set()).add(link)
    completed = {trial["nct"]: completion(trial) for trial in trials}
    pmids: dict[str, list[str]] = {}
    qualifiers: dict[str, dict[str, tuple[str, ...]]] = {}
    for (nct, pmid), sources in links.items():
        if pmid not in articles.rows:
            if pmid in articles.absent:
                qualifiers.setdefault(nct, {})[pmid] = ("not_in_pubmed",)
            continue
        pair = _pair(nct, pmid, sources, articles.rows[pmid], named[pmid], starts[nct])
        if {DATABANK, TEXT} & sources and (pair.role or "").removesuffix("?") == _REPORT:
            pmids.setdefault(nct, []).append(pmid)
        if said := _qualifiers(pair, articles.rows[pmid], completed[nct]):
            qualifiers.setdefault(nct, {})[pmid] = said
    return ReportedResults(
        {nct: sorted(papers, key=int) for nct, papers in pmids.items()},
        qualifiers,
        unread,
        reason,
        _digits_only(articles.rows, named, current),
    )


async def trial_papers(
    source: RecordSource, trials: Sequence[Mapping[str, Any]], *, background: bool = False
) -> TrialPapers:
    """The papers tied to each of *trials* (rows of :mod:`.registry`) in PMID order.

    Those that only the sponsor names, as background, come last, and only with *background*: most are the
    protocol's reading list. They are counted otherwise.
    """
    links: dict[str, dict[str, set[str]]] = {trial["nct"]: {} for trial in trials}
    uncatalogued: list[TrialPaper] = []
    left_out: list[tuple[Mapping[str, Any], Mapping[str, Any]]] = []
    for trial in trials:
        for reference in trial["references"]:
            link = f"registry:{reference['type'] or 'UNSTATED'}"
            if link == BACKGROUND and not background:
                left_out.append((trial, reference))
            elif reference["pmid"]:
                links[trial["nct"]].setdefault(reference["pmid"], set()).add(link)
            else:
                uncatalogued.append(TrialPaper(trial["nct"], None, (link,), citation=reference["citation"]))

    unsearched: list[str] = []
    reason = ""
    batches: list[tuple[Sequence[Mapping[str, Any]], list[str]]] = []
    for start in range(0, len(trials), _NUMBERS_PER_SEARCH):
        batch = trials[start : start + _NUMBERS_PER_SEARCH]
        try:
            batches.append((batch, await _search(source, _clause(batch, anywhere=True))))
        except PubMedSearchError as exc:
            unsearched += [trial["nct"] for trial in batch]
            reason = failure_reason(exc)

    pmids = dict.fromkeys(pmid for papers in links.values() for pmid in papers)
    pmids.update(dict.fromkeys(pmid for _batch, found in batches for pmid in found))
    articles = await read_articles(source, list(pmids), needs=["databank_entries"])
    named = {pmid: _named(article) for pmid, article in articles.rows.items()}

    current = _trial_by_number(trials)
    for nct, pmid, link in _ties(named, current):
        links[nct].setdefault(pmid, set()).add(link)

    for searched, found in batches:
        # What is also the name of other things counts nowhere but in title, abstract and databank list.
        batch = [trial for trial in searched if not is_ambiguous(trial["nct"])]
        if not found or not batch:
            continue
        tied = {
            trial["nct"]: [pmid for pmid in found if links[trial["nct"]].get(pmid, set()) & {DATABANK, TEXT}]
            for trial in batch
        }
        # The number is elsewhere in the record, such as the competing interests, or the record could not be read.
        try:
            for nct, pmid in await _elsewhere(source, batch, tied):
                links[nct].setdefault(pmid, set()).add(ELSEWHERE)
        except PubMedSearchError as exc:
            unsearched += [trial["nct"] for trial in batch]
            reason = failure_reason(exc)

    alone: Counter[str] = Counter()
    later = 0
    for trial, reference in left_out:
        if reference["pmid"] in links[trial["nct"]]:
            links[trial["nct"]][reference["pmid"]].add(BACKGROUND)
        else:
            alone[trial["nct"]] += 1
            later += older_than_trial(trial, reference) is not True

    starts = {trial["nct"]: started(trial) for trial in trials}
    pairs = [
        _pair(nct, pmid, sources, articles.rows.get(pmid), named.get(pmid), starts[nct])
        for nct, papers in links.items()
        for pmid, sources in papers.items()
    ]
    order = {trial["nct"]: index for index, trial in enumerate(trials)}
    pairs = sorted(
        [*pairs, *uncatalogued],
        key=lambda pair: (order[pair.nct], pair.links == (BACKGROUND,), pair.pmid is None, int(pair.pmid or 0)),
    )
    return TrialPapers(
        pairs,
        articles,
        list(dict.fromkeys(unsearched)),
        reason,
        dict(alone),
        later,
        [pair for pair in _digits_only(articles.rows, named, current) if pair[1] not in links[pair[0]]],
    )


async def _elsewhere(
    source: RecordSource, trials: Sequence[Mapping[str, Any]], tied: Mapping[str, Sequence[str]]
) -> list[tuple[str, str]]:
    """``(trial, PMID)`` for the papers PubMed finds for a trial's number beside those in *tied*."""
    groups: list[list[Mapping[str, Any]]] = [[]]
    size = 0
    for trial in trials:
        known = len(tied[trial["nct"]])
        if groups[-1] and size + known > _PAPERS_PER_SEARCH:
            groups.append([])
            size = 0
        groups[-1].append(trial)
        size += known

    def others(trial: Mapping[str, Any]) -> str:
        known = " OR ".join(f"{pmid}[uid]" for pmid in tied[trial["nct"]])
        number = f"({_clause([trial], anywhere=True, loose=False)})"
        return f"({number} NOT ({known}))" if known else number

    found: list[tuple[str, str]] = []
    for group in groups:
        if pmids := await _search(source, " OR ".join(map(others, group))):
            found += await _located(source, group, pmids)
    return [(nct, pmid) for nct, pmid in found if pmid not in tied[nct]]


async def _located(
    source: RecordSource, trials: Sequence[Mapping[str, Any]], pmids: Sequence[str]
) -> list[tuple[str, str]]:
    """Which of *pmids* PubMed finds for the number of which trial: the trials are halved until one is left."""
    found: list[str] = []
    for start in range(0, len(pmids), _PAPERS_PER_SEARCH):
        among = " OR ".join(f"{pmid}[uid]" for pmid in pmids[start : start + _PAPERS_PER_SEARCH])
        found += await _search(source, f"({_clause(trials, anywhere=True, loose=False)}) AND ({among})")
    if not found or len(trials) == 1:
        return [(trials[0]["nct"], pmid) for pmid in found]
    half = len(trials) // 2
    return await _located(source, trials[:half], found) + await _located(source, trials[half:], found)


def _appeared(article: Mapping[str, Any]) -> tuple[Period | None, Period | None]:
    return period(article.get("year"), article.get("month")), iso_period(article.get("epub_date"))


def _qualifiers(pair: TrialPaper, article: Mapping[str, Any], completion: Period | None) -> tuple[str, ...]:
    """What speaks against a paper reporting the results of its trial, or of its trial alone."""
    role = (pair.role or "").removesuffix("?")
    several = pair.registrations or 0
    named = f"{several}_trials" if {DATABANK, TEXT} & {*pair.links} else "another_trial"
    return (
        *([] if role in {"", _REPORT} else [role]),
        *([BEFORE_COMPLETION] if appeared_before(_appeared(article), completion) else []),
        *([named] if several > 1 or (several and named == "another_trial") else []),
    )


def _pair(
    nct: str,
    pmid: str,
    sources: set[str],
    article: Mapping[str, Any] | None,
    named: tuple[set[TrialNumber], set[TrialNumber]] | None,
    start: Period | None,
) -> TrialPaper:
    links = tuple(sorted(sources, key=lambda link: _SOURCES.index(link) if link in _SOURCES else len(_SOURCES)))
    if article is None or named is None:
        return TrialPaper(nct, pmid, links)
    title, abstract = str(article.get("title") or ""), str(article.get("abstract") or "")
    design = classify_study_design(
        article.get("publication_types"), article.get("mesh_terms"), title=title, abstract=abstract
    )
    role, from_text = stated_role(design, title=title, abstract=abstract)
    stated: str | None = f"{role}?" if role and from_text else role
    older = False if role == "protocol" else appeared_before(_appeared(article), start)
    if older:
        stated = "before_start"
    elif links == (ELSEWHERE,):
        stated = "mentioned"
    own = parse_trial_number(nct)
    named_trials = registrations(named[0] | named[1], own.registry) if own else None
    return TrialPaper(nct, pmid, links, stated, named_trials, order_known=older is not None)


__all__ = ["ReportedResults", "TrialPaper", "TrialPapers", "reported_results", "trial_papers"]
