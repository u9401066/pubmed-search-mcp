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

Maintenance:
    PubMed does not hold full texts. A paper that gives the number only there
    is not found, and callers have to say so.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pubmed_search.application.records import Reading, failure_reason, read_articles
from pubmed_search.domain.services.partial_dates import appeared_before, iso_period, period
from pubmed_search.domain.services.study_design import classify_study_design
from pubmed_search.domain.services.trial_report import stated_role
from pubmed_search.shared.exceptions import PubMedSearchError

from .registry import started

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from pubmed_search.application.records import RecordSource
    from pubmed_search.domain.services.partial_dates import Period

#: Registration numbers looked for in one search, and the most papers one search hands out.
_NUMBERS_PER_SEARCH = 40
_WINDOW = 9_999
#: Papers looked at in one search for the number of one trial.
_PAPERS_PER_SEARCH = 200

RESULT, DERIVED, BACKGROUND = "registry:RESULT", "registry:DERIVED", "registry:BACKGROUND"
DATABANK, TEXT, ELSEWHERE = "pubmed:databank", "pubmed:abstract", "pubmed:other"
#: Sources in the order a pair names them.
_SOURCES = (RESULT, DERIVED, DATABANK, TEXT, ELSEWHERE, BACKGROUND)

_NUMBER_RE = re.compile(r"NCT[\s:#-]{0,2}(\d{8})(?!\d)", re.IGNORECASE)


@dataclass(frozen=True)
class TrialPaper:
    """One paper tied to one trial.

    Attributes:
        pmid: ``None`` for a registry reference without a PubMed record.
        links: Where the tie comes from.
        role: What the paper states it is, with ``?`` when read from its text; ``None`` when it does not
            say. ``before_start`` cannot report the trial, and ``mentioned`` has the number only outside
            its title, abstract and databank list.
        registrations: Trial registrations the paper's databank list, title and abstract name;
            ``None`` when the record was not read.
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
    """

    pairs: list[TrialPaper]
    articles: Reading
    unsearched: list[str] = field(default_factory=list)
    reason: str = ""


def _numbers(trial: Mapping[str, Any]) -> tuple[str, ...]:
    """The trial's number and its earlier ones, which older papers cite."""
    return (trial["nct"], *trial.get("aliases", ()))


def _clause(trials: Sequence[Mapping[str, Any]]) -> str:
    return " OR ".join(f'"{number}"[all]' for trial in trials for number in _numbers(trial))


async def _search(source: RecordSource, query: str) -> list[str]:
    snapshot = await source.esearch_snapshot(query, retmax=_WINDOW, use_history=False)
    pmids = list(dict.fromkeys(map(str, snapshot["pmids"])))
    if len(pmids) != snapshot["count"]:
        raise PubMedSearchError(f"PubMed counted {snapshot['count']} papers and listed {len(pmids)}")
    return pmids


def _named(article: Mapping[str, Any]) -> tuple[set[str], set[str]]:
    """Registration numbers in the databank list, and in title and abstract."""
    text = f"{article.get('title') or ''}\n{article.get('abstract') or ''}"
    listed = {f"NCT{digits}" for digits in _NUMBER_RE.findall(" ".join(article.get("accession_numbers") or ()))}
    return listed, {f"NCT{digits}" for digits in _NUMBER_RE.findall(text)}


async def trial_papers(source: RecordSource, trials: Sequence[Mapping[str, Any]]) -> TrialPapers:
    """The papers tied to each of *trials* (rows of :mod:`.registry`) in PMID order.

    Those that only the sponsor names, as background, come last.
    """
    links: dict[str, dict[str, set[str]]] = {trial["nct"]: {} for trial in trials}
    uncatalogued: list[TrialPaper] = []
    for trial in trials:
        for reference in trial["references"]:
            link = f"registry:{reference['type'] or 'UNSTATED'}"
            if reference["pmid"]:
                links[trial["nct"]].setdefault(reference["pmid"], set()).add(link)
            else:
                uncatalogued.append(TrialPaper(trial["nct"], None, (link,), citation=reference["citation"]))

    unsearched: list[str] = []
    reason = ""
    batches: list[tuple[Sequence[Mapping[str, Any]], list[str]]] = []
    for start in range(0, len(trials), _NUMBERS_PER_SEARCH):
        batch = trials[start : start + _NUMBERS_PER_SEARCH]
        try:
            batches.append((batch, await _search(source, _clause(batch))))
        except PubMedSearchError as exc:
            unsearched += [trial["nct"] for trial in batch]
            reason = failure_reason(exc)

    pmids = dict.fromkeys(pmid for papers in links.values() for pmid in papers)
    pmids.update(dict.fromkeys(pmid for _batch, found in batches for pmid in found))
    articles = await read_articles(source, list(pmids), needs=["accession_numbers"])
    named = {pmid: _named(article) for pmid, article in articles.rows.items()}

    current = {number: trial["nct"] for trial in reversed(trials) for number in reversed(_numbers(trial))}
    for pmid, (listed, in_text) in named.items():
        for link, numbers in ((DATABANK, listed), (TEXT, in_text)):
            for number in numbers & current.keys():
                links[current[number]].setdefault(pmid, set()).add(link)

    for batch, found in batches:
        if not found:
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
    return TrialPapers(pairs, articles, list(dict.fromkeys(unsearched)), reason)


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
        return f"(({_clause([trial])}) NOT ({known}))" if known else f"({_clause([trial])})"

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
        found += await _search(source, f"({_clause(trials)}) AND ({among})")
    if not found or len(trials) == 1:
        return [(trials[0]["nct"], pmid) for pmid in found]
    half = len(trials) // 2
    return await _located(source, trials[:half], found) + await _located(source, trials[half:], found)


def _pair(
    nct: str,
    pmid: str,
    sources: set[str],
    article: Mapping[str, Any] | None,
    named: tuple[set[str], set[str]] | None,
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
    appeared = (period(article.get("year"), article.get("month")), iso_period(article.get("epub_date")))
    older = False if role == "protocol" else appeared_before(appeared, start)
    if older:
        stated = "before_start"
    elif links == (ELSEWHERE,):
        stated = "mentioned"
    return TrialPaper(nct, pmid, links, stated, len(named[0] | named[1]), order_known=older is not None)


__all__ = ["TrialPaper", "TrialPapers", "trial_papers"]
