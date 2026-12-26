"""Search ClinicalTrials.gov by field, or read registrations by number, always with the registry's total.

``unified_search`` shows a few related trials beside a literature search. This
module answers the other question, "which trials exist", for which the set has
to be complete: every page is read or the reader is told what is missing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pubmed_search.domain.services.partial_dates import appeared_before, cited_periods, iso_period
from pubmed_search.domain.value_objects.trial_numbers import (
    CLINICAL_TRIALS_GOV,
    parse_trial_number,
    trial_address,
    trial_numbers,
)
from pubmed_search.shared.exceptions import PublicRequestError

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from pubmed_search.application.search.source_models import SourceSearchPage
    from pubmed_search.domain.services.partial_dates import Period
    from pubmed_search.domain.value_objects.trial_numbers import TrialNumber

TrialDate = Literal["start", "primary-completion", "completion", "registered", "results"]

#: Largest set read; more is a search to narrow, or a job for the registry's bulk download.
MAX_SET = 100_000
_PAGE = 1_000
_NUMBERS_PER_REQUEST = 100

STATUSES = (
    "RECRUITING",
    "NOT_YET_RECRUITING",
    "ENROLLING_BY_INVITATION",
    "ACTIVE_NOT_RECRUITING",
    "COMPLETED",
    "SUSPENDED",
    "TERMINATED",
    "WITHDRAWN",
    "UNKNOWN",
    "AVAILABLE",
    "NO_LONGER_AVAILABLE",
    "TEMPORARILY_NOT_AVAILABLE",
    "APPROVED_FOR_MARKETING",
    "WITHHELD",
)
ALLOCATIONS = ("RANDOMIZED", "NON_RANDOMIZED", "NA")
PHASES = ("EARLY_PHASE1", "PHASE1", "PHASE2", "PHASE3", "PHASE4", "NA")
_ALIASES = {
    "ACTIVE": "ACTIVE_NOT_RECRUITING",
    "RANDOMISED": "RANDOMIZED",
    "NONRANDOMIZED": "NON_RANDOMIZED",
    "NON_RANDOMISED": "NON_RANDOMIZED",
    "NONRANDOMISED": "NON_RANDOMIZED",
    "EARLY1": "EARLY_PHASE1",
    "EARLY_1": "EARLY_PHASE1",
    "EARLY_PHASE_1": "EARLY_PHASE1",
    **{form: f"PHASE{number}" for number in "1234" for form in (number, f"PHASE_{number}")},
}


#: What a row shows as the registry has it: single values, and lists, which are ``None`` when empty.
_VALUES = (
    "nct",
    "status",
    "allocation",
    "enrollment",
    "enrollment_type",
    "study_type",
    "intervention_model",
    "masking",
    "sponsor",
    "title",
    "official_title",
    "start_date",
    "start_date_type",
    "primary_completion_date",
    "primary_completion_date_type",
    "completion_date",
    "completion_date_type",
    "submitted_date",
    "registered_date",
    "results_date",
    "org_study_id",
    "acronym",
)
_LISTS = (
    "conditions",
    "interventions",
    "intervention_descriptions",
    "arms",
    "arm_descriptions",
    "primary_outcomes",
    "secondary_outcomes",
    "primary_outcome_descriptions",
    "secondary_outcome_descriptions",
    "countries",
    "keywords",
    "secondary_ids",
)


#: Said of a paper from before the primary completion: an interim or baseline report at best.
BEFORE_COMPLETION = "before_completion"


def _year(date: Any) -> int | None:
    return int(date[:4]) if isinstance(date, str) and re.match(r"\d{4}", date) else None


def reference_pmids(trial: Mapping[str, Any], kind: str) -> list[str]:
    """PMIDs the registry lists with one type: ``RESULT`` and ``BACKGROUND`` by the sponsor, ``DERIVED`` by machine."""
    found = (item["pmid"] for item in trial["references"] if item["type"] == kind and item["pmid"])
    return list(dict.fromkeys(found))


def started(trial: Mapping[str, Any]) -> Period | None:
    """The month the trial started, or was planned to start."""
    return iso_period(trial["start_date"])


def completion(trial: Mapping[str, Any]) -> Period | None:
    """The month of the trial's primary completion, which may be an estimate."""
    return iso_period(trial["primary_completion_date"])


def older_than_trial(trial: Mapping[str, Any], reference: Mapping[str, Any]) -> bool | None:
    """Whether a registry reference is from before the month the trial started; ``None`` when nobody can say."""
    return appeared_before(cited_periods(reference["citation"] or ""), started(trial))


def result_pmids(trial: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """The papers the sponsor entered as results: those the dates allow, and the others.

    Some sponsors enter their whole reading list as results. A paper from before the month the trial
    started cannot report it. One whose order is unknown, such as a citation with only the year the
    trial started, is not supported either.
    """
    since = {item["pmid"] for item in trial["references"] if item["pmid"] and older_than_trial(trial, item) is False}
    entered = reference_pmids(trial, "RESULT")
    return [pmid for pmid in entered if pmid in since], [pmid for pmid in entered if pmid not in since]


def result_sources(
    trial: Mapping[str, Any], in_pubmed: Sequence[str] = (), qualifiers: Mapping[str, Sequence[str]] | None = None
) -> dict[str, tuple[str, ...]]:
    """The result papers of a trial, each with its source and what speaks against it.

    These are the references the sponsor entered as results and the dates allow (:func:`result_pmids`),
    and the papers *in_pubmed*. *qualifiers* are those PubMed's records gave. A paper that could not be read
    there is still known by its citation to be from before the primary completion.
    """
    supported, _doubtful = result_pmids(trial)
    read = qualifiers or {}
    early = {
        item["pmid"]
        for item in trial["references"]
        if appeared_before(cited_periods(item["citation"] or ""), completion(trial))
    }
    return {
        pmid: (
            "+".join(name for name, found in (("registry", supported), ("pubmed", in_pubmed)) if pmid in found),
            *dict.fromkeys((*read.get(pmid, ()), *([BEFORE_COMPLETION] if pmid in early else ()))),
        )
        for pmid in dict.fromkeys((*supported, *in_pubmed))
    }


def trial_values(
    trial: Mapping[str, Any], sources: Mapping[str, Sequence[str]] | None = None, *, pubmed_read: bool = True
) -> dict[str, Any]:
    """Every value a row can show, in the registry's own codes; what it does not state is ``None``.

    *sources* are the result papers (:func:`result_sources`); without them, those of the registry.
    ``pubmed_read=False`` is said in ``result_sources`` too, because the list may then lack papers. Papers
    the registry derived by machine are in ``derived_pmids``: they may be about something else.
    """
    posted = trial["has_results"]
    sources = result_sources(trial) if sources is None else sources
    return {
        **{name: trial[name] for name in _VALUES},
        **{name: trial[name] or None for name in _LISTS},
        "phase": trial["phases"] or None,
        "start_year": _year(trial["start_date"]),
        "completion_year": _year(trial["completion_date"]),
        "results_posted": None if posted is None else "yes" if posted else "no",
        "result_pmids": list(sources),
        "result_sources": [
            *(":".join((pmid, *said)) for pmid, said in sources.items()),
            *([] if pubmed_read else ["pubmed incomplete"]),
        ],
        "doubtful_pmids": [pmid for pmid in result_pmids(trial)[1] if pmid not in sources],
        "derived_pmids": reference_pmids(trial, "DERIVED"),
        "background_pmids": reference_pmids(trial, "BACKGROUND"),
        "collaborators": trial["collaborators"],
        "aliases": trial["aliases"],
        "url": trial_address(trial["nct"]),
    }


def registry_values(option: str, given: Sequence[str], known: Sequence[str]) -> tuple[str, ...]:
    """The registry's codes for ``recruiting,completed`` in any case, with spaces, hyphens or underscores.

    Raises:
        PublicRequestError: A value is none of *known*.
    """
    found = []
    for part in ",".join(given).split(","):
        code = re.sub(r"[\s/-]+", "_", part.strip().upper())
        if not code:
            continue
        code = _ALIASES.get(code, code)
        if code not in known:
            choices = ", ".join(item.lower() for item in known)
            raise PublicRequestError(f"{option}: {part.strip()!r} is not one of {choices}")
        found.append(code)
    if given and not found:
        raise PublicRequestError(f"{option} names no value")
    return tuple(dict.fromkeys(found))


@dataclass(frozen=True)
class TrialQuery:
    """A registry search; every restriction applies, and the values of one restriction are alternatives.

    Attributes:
        since: First year of *date*, inclusive; ``until`` is the last.
        undated: Instead of the years: only registrations without that date.
    """

    condition: str = ""
    intervention: str = ""
    term: str = ""
    sponsor: str = ""
    status: tuple[str, ...] = ()
    allocation: tuple[str, ...] = ()
    phase: tuple[str, ...] = ()
    results: bool | None = None
    date: TrialDate = "start"
    since: int | None = None
    until: int | None = None
    undated: bool = False

    @property
    def restricted(self) -> bool:
        """Whether anything is asked for; an empty search matches the whole registry."""
        return self != TrialQuery(date=self.date)

    def described(self) -> str:
        """The search in words, for the line that says what was run."""
        parts = [
            f"{name} {value!r}"
            for name in ("condition", "intervention", "term", "sponsor")
            if (value := getattr(self, name))
        ]
        parts += [
            f"{name} {' or '.join(value)}"
            for name in ("status", "allocation", "phase")
            if (value := getattr(self, name))
        ]
        if self.results is not None:
            parts.append("with posted results" if self.results else "without posted results")
        if self.since or self.until:
            parts.append(f"{self.date} date {self.since or '...'} to {self.until or '...'}")
        return " AND ".join(parts)


class TrialRegistry(Protocol):
    """The registry operations this module needs."""

    async def registered_page(
        self, query: TrialQuery, *, size: int, token: str | None = None, count_only: bool = False
    ) -> SourceSearchPage[dict[str, Any]]: ...

    async def registered_studies(self, nct_ids: Sequence[str]) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class TrialSet:
    """Registrations, and how complete they are.

    Attributes:
        trials: One mapping per registration, without repeats.
        total: The registry's count of the search, or how many numbers were asked for.
        undated: Trials the years left out because the registry has no such date; ``None`` when not counted.
        unknown: Numbers the registry has no record for.
        elsewhere: Numbers of other registries, and the registry's name. ``trials`` has a row for each that
            holds the number alone: their records are not read.
        renamed: Earlier numbers and the one the registration has now.
        folded: Numbers of other registries that a registration in ``trials`` lists as its own, and its number.
        passed_over: Other numbers of other registries that were only named beside one of ClinicalTrials.gov.
    """

    trials: list[dict[str, Any]]
    total: int | None
    undated: int | None = 0
    unknown: list[str] = field(default_factory=list)
    renamed: dict[str, str] = field(default_factory=dict)
    elsewhere: dict[str, str] = field(default_factory=dict)
    folded: dict[str, str] = field(default_factory=dict)
    passed_over: list[str] = field(default_factory=list)


async def search_trials(registry: TrialRegistry, query: TrialQuery, *, limit: int | None) -> TrialSet:
    """The most relevant *limit* registrations, or every one.

    Raises:
        PublicRequestError: The search is empty, too large to read whole, or the registry cannot read it.
    """
    if not query.restricted:
        raise PublicRequestError("give NCT numbers or a search, such as --condition or --intervention")
    trials: dict[str, dict[str, Any]] = {}
    total: int | None = None
    token: str | None = None
    while limit is None or len(trials) < limit:
        size = _PAGE if limit is None else min(_PAGE, limit)
        page = await registry.registered_page(query, size=size, token=token)
        if page.total is not None and total is None:
            total = page.total
            if limit is None and total > MAX_SET:
                raise PublicRequestError(
                    f"the registry matches {total:,} trials; the complete set is read up to {MAX_SET:,}. Narrow the search"
                )
        for trial in page.items:
            trials.setdefault(trial["nct"], trial)
        token = str(page.next_token) if page.next_token else None
        if token is None or not page.items:
            break
    undated: int | None = 0
    if query.since or query.until:
        without = replace(query, since=None, until=None, undated=True)
        undated = (await registry.registered_page(without, size=1, count_only=True)).total
    return TrialSet(list(trials.values())[:limit], total, undated)


async def read_trials(
    registry: TrialRegistry, numbers: Sequence[str], *, together: Sequence[Collection[str]] = ()
) -> TrialSet:
    """The registrations with these numbers, in the order given; an earlier number leads to the current one.

    A trial can be registered twice. A number of another registry that a registration read here lists as its
    own stands for that one, and the papers of both numbers are its papers. *together* are numbers one paper
    names: one of another registry beside one of ClinicalTrials.gov is most often the same trial, also where
    the registration does not say so, and is left to the caller to report.
    """
    known = {number: parsed for number in numbers if (parsed := parse_trial_number(number))}
    # One number may be given in two spellings; the first one stands for both.
    first: dict[TrialNumber, str] = {}
    for number, parsed in known.items():
        first.setdefault(parsed, number)
    asked = list(first.values())
    other = {number: parsed.registry for parsed, number in first.items() if parsed.registry != CLINICAL_TRIALS_GOV}
    found: dict[str, dict[str, Any]] = {}
    here = [number for number in asked if number not in other]
    for start in range(0, len(here), _NUMBERS_PER_REQUEST):
        for trial in await registry.registered_studies(here[start : start + _NUMBERS_PER_REQUEST]):
            for number in trial["aliases"]:
                found.setdefault(number, trial)
            found[trial["nct"]] = trial
    folded: dict[str, str] = {}
    for trial in {trial["nct"]: trial for trial in found.values()}.values():
        listed = trial_numbers("\n".join(trial["secondary_ids"]), listed=True)
        for number in [number for number in other if known[number] in listed and number not in folded]:
            folded[number] = trial["nct"]
            trial.setdefault("other_numbers", []).append(number)
    beside: set[str] = set()
    alone: set[str] = set()
    for group in ({first[known[number]] for number in cell if number in known} for cell in together):
        (alone if other.keys() >= group else beside).update(other.keys() & group)
    passed_over = [number for number in other if number in beside - alone and number not in folded]
    elsewhere = {n: name for n, name in other.items() if n not in folded and n not in passed_over}
    found |= {number: _unread(number) for number in elsewhere}
    found |= {number: found[nct] for number, nct in folded.items()}
    trials = {found[number]["nct"]: found[number] for number in asked if number in found}
    return TrialSet(
        list(trials.values()),
        len(asked) - len(passed_over) - len(folded),
        unknown=[number for number in here if number not in found],
        renamed={number: found[number]["nct"] for number in here if number in found and found[number]["nct"] != number},
        elsewhere=elsewhere,
        folded=folded,
        passed_over=passed_over,
    )


def _unread(number: str) -> dict[str, Any]:
    """A registration of which only the number is known."""
    return {
        **dict.fromkeys((*_VALUES, "has_results")),
        **{name: [] for name in (*_LISTS, "collaborators", "aliases", "phases", "references")},
        "nct": number,
    }


__all__ = [
    "ALLOCATIONS",
    "BEFORE_COMPLETION",
    "PHASES",
    "STATUSES",
    "TrialDate",
    "TrialQuery",
    "TrialRegistry",
    "TrialSet",
    "completion",
    "older_than_trial",
    "read_trials",
    "reference_pmids",
    "registry_values",
    "result_pmids",
    "result_sources",
    "search_trials",
    "started",
    "trial_values",
]
