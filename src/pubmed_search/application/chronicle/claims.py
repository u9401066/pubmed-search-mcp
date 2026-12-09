"""Mechanical checks of historical claims against a chronicle revision.

An agent writing the history of a field makes claims of a few recurring
shapes: one paper came before another, a paper built on another, a paper lies
on the field's main line, the field rests on a paper outside the query, a paper
was already published by some year, or a paper was the earliest of the topic.
An agent naming a research gap makes two more: no paper has yet connected two
pieces of work, or no study of some kind existed by some year.
Each shape has a record that settles it, so the server can check it instead of
trusting the narrative. This is the historical counterpart of
``evidence_check``: the agent writes, the server verifies.

Sources and their stance:

- Publication years and reference lists come from iCite. A reference list is
  fixed when the paper is published (contemporaneous). It holds only the
  references that resolve to a PMID, so a missing citation is "not supported",
  never "contradicted".
- Main paths, roots and the population's first year come from the stored
  knowledge-flow structure of the revision being checked, so the verdict is
  about that revision, not about today's literature.
- Gap claims are absences. ``never_cocited`` intersects the two papers'
  citing-paper lists in iCite; ``no_study_before`` counts PubMed records of
  the chronicle's topic. "Supported" means the record shows none, which is not
  proof that none exist: iCite holds only citations that resolve to a PMID,
  and a PubMed count depends on the words searched (the query is returned).

Verdicts:

- ``supported``: the record shows the claim.
- ``contradicted``: the record shows the opposite, or the claim is impossible
  (a paper citing one published after it).
- ``not_supported``: the record that would show it does not, but the record is
  incomplete (reference lists, top-N roots).
- ``unverifiable``: the record is missing or too coarse (same publication
  year, no iCite row, no structure).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pubmed_search.domain.value_objects.publication_types import SECONDARY_FILTER

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .citation_source import CitationLinks, MatchCount
    from .knowledge_flow import CitationRecord

#: Claim kinds and the fields each one uses besides ``pmid``.
CLAIM_KINDS: dict[str, tuple[str, ...]] = {
    "precedes": ("other",),
    "builds_on": ("other",),
    "on_main_path": ("path",),
    "root": (),
    "published_by": ("year",),
    "earliest_in_population": (),
    "never_cocited": ("other",),
    "no_study_before": ("terms", "year"),
}

#: Study designs a ``no_study_before`` claim may restrict the count to, as PubMed clauses.
DESIGN_FILTERS: dict[str, str] = {
    "any": "",
    "rct": '"randomized controlled trial"[pt]',
    "primary": f"NOT ({SECONDARY_FILTER})",
    "secondary": f"({SECONDARY_FILTER})",
}

#: Longest PubMed clause a ``no_study_before`` claim may carry.
MAX_CLAIM_TERMS_CHARS = 300

#: Co-citing papers listed as evidence against a ``never_cocited`` claim.
_COCITING_SHOWN = 5

#: Main paths a claim may name.
MAIN_PATHS = ("all_literature", "primary_studies")

#: Verdict values, in report order.
VERDICTS = ("supported", "contradicted", "not_supported", "unverifiable")

#: Claims accepted in one check.
MAX_CLAIMS = 25

#: Claim kinds that need the revision's stored structure.
_STRUCTURE_KINDS = frozenset({"on_main_path", "root", "earliest_in_population"})


@dataclass(frozen=True)
class HistoricalClaim:
    """One historical claim about papers of a chronicle.

    Attributes:
        kind: One of :data:`CLAIM_KINDS`.
        pmid: The paper the claim is about. For ``precedes`` the earlier paper;
            for ``builds_on`` the citing paper. ``None`` for ``no_study_before``.
        other: The second paper: the later one (``precedes``), the paper built
            on (``builds_on``) or the paper never cited together (``never_cocited``).
        path: Main path for ``on_main_path`` (default ``all_literature``).
        year: Year for ``published_by`` and ``no_study_before``; optional
            last year of citing papers for ``never_cocited``.
        terms: PubMed clause for ``no_study_before``, ANDed with the topic.
        design: Design restriction for ``no_study_before`` (see :data:`DESIGN_FILTERS`).
    """

    kind: str
    pmid: str | None
    other: str | None = None
    path: str | None = None
    year: int | None = None
    terms: str | None = None
    design: str | None = None

    def __post_init__(self) -> None:
        """Reject a claim whose kind or fields do not fit together."""
        if self.kind not in CLAIM_KINDS:
            raise ValueError(f"Unknown claim kind {self.kind!r}; expected one of {', '.join(CLAIM_KINDS)}")
        if self.kind == "no_study_before":
            if self.pmid is not None or self.other is not None:
                raise ValueError("A no_study_before claim names terms and a year, not PMIDs")
            if self.year is None or not (self.terms or "").strip():
                raise ValueError("A no_study_before claim needs terms and a year")
            if len(self.terms or "") > MAX_CLAIM_TERMS_CHARS:
                raise ValueError(f"terms must have at most {MAX_CLAIM_TERMS_CHARS} characters")
            if (self.design or "any") not in DESIGN_FILTERS:
                raise ValueError(f"design must be one of {', '.join(DESIGN_FILTERS)}")
            return
        if self.pmid is None:
            raise ValueError(f"A {self.kind} claim needs a PMID")
        for value in (self.pmid, self.other):
            if value is not None and not (value.isascii() and value.isdigit() and value.lstrip("0")):
                raise ValueError(f"PMIDs must be positive ASCII digits, got {value!r}")
        if "other" in CLAIM_KINDS[self.kind] and self.other is None:
            raise ValueError(f"A {self.kind} claim needs a second PMID")
        if self.kind == "published_by" and self.year is None:
            raise ValueError("A published_by claim needs a year")
        if self.path is not None and self.path not in MAIN_PATHS:
            raise ValueError(f"path must be one of {', '.join(MAIN_PATHS)}")

    @property
    def pmids(self) -> tuple[str, ...]:
        """Return the PMIDs the claim names."""
        return tuple(pmid for pmid in (self.pmid, self.other) if pmid is not None)

    @property
    def paper(self) -> str:
        """Return the claim's PMID (every kind but ``no_study_before`` names one)."""
        if self.pmid is None:
            raise ValueError(f"A {self.kind} claim names no PMID")
        return self.pmid

    def pubmed_query(self, topic_query: str) -> str:
        """Return the PubMed query a ``no_study_before`` claim is counted with."""
        design = DESIGN_FILTERS[self.design or "any"]
        query = f"({topic_query}) AND ({(self.terms or '').strip()})"
        if design.startswith("NOT "):
            return f"{query} {design}"
        return f"{query} AND {design}" if design else query


def _result(claim: HistoricalClaim, verdict: str, reason: str, **evidence: Any) -> dict[str, Any]:
    stated: dict[str, Any] = {"kind": claim.kind}
    if claim.pmid is not None:
        stated["pmid"] = claim.pmid
    if claim.terms is not None:
        stated["terms"] = claim.terms
        stated["design"] = claim.design or "any"
    if claim.other is not None:
        stated["other"] = claim.other
    if claim.kind == "on_main_path":
        stated["path"] = claim.path or "all_literature"
    if claim.year is not None:
        stated["year"] = claim.year
    return {"claim": stated, "verdict": verdict, "reason": reason, "evidence": evidence}


def _year(records: Mapping[str, CitationRecord], pmid: str) -> int | None:
    record = records.get(pmid)
    return record.year if record is not None else None


def _check_precedes(claim: HistoricalClaim, records: Mapping[str, CitationRecord]) -> dict[str, Any]:
    later = claim.other or ""
    earlier_year, later_year = _year(records, claim.paper), _year(records, later)
    evidence = {"years": {claim.paper: earlier_year, later: later_year}, "source": "iCite publication year"}
    if earlier_year is None or later_year is None:
        return _result(claim, "unverifiable", "A publication year is unknown.", **evidence)
    if earlier_year < later_year:
        return _result(
            claim, "supported", f"{claim.paper} ({earlier_year}) precedes {later} ({later_year}).", **evidence
        )
    if earlier_year > later_year:
        return _result(
            claim, "contradicted", f"{claim.paper} ({earlier_year}) follows {later} ({later_year}).", **evidence
        )
    return _result(
        claim,
        "unverifiable",
        f"Both were published in {earlier_year}; publication years cannot order papers within a year.",
        **evidence,
    )


def _check_builds_on(claim: HistoricalClaim, records: Mapping[str, CitationRecord]) -> dict[str, Any]:
    cited = claim.other or ""
    citing = records.get(claim.paper)
    cited_year = _year(records, cited)
    if citing is None:
        return _result(claim, "unverifiable", f"iCite has no record of {claim.paper}.", source="iCite references")
    evidence = {
        "years": {claim.paper: citing.year, cited: cited_year},
        "references_with_pmid": len(citing.references),
        "source": "iCite references (fixed at publication)",
    }
    if citing.year is not None and cited_year is not None and cited_year > citing.year:
        return _result(
            claim,
            "contradicted",
            f"{cited} ({cited_year}) was published after {claim.paper} ({citing.year}), so it cannot be built on.",
            **evidence,
        )
    if cited in citing.references:
        return _result(claim, "supported", f"{claim.paper} cites {cited} directly.", **evidence)
    if not citing.references:
        return _result(claim, "unverifiable", f"iCite lists no PMID-resolved references for {claim.paper}.", **evidence)
    return _result(
        claim,
        "not_supported",
        f"{claim.paper} does not cite {cited} among its {len(citing.references)} PMID-resolved references; "
        "references without a PMID and indirect influence are not checked.",
        **evidence,
    )


def _check_on_main_path(claim: HistoricalClaim, structure: Mapping[str, Any]) -> dict[str, Any]:
    name = claim.path or "all_literature"
    raw_paths = structure.get("main_path")
    paths: Mapping[str, Any] = raw_paths if isinstance(raw_paths, dict) else {}
    path = [str(pmid) for pmid in paths.get(name) or []]
    other = "primary_studies" if name == "all_literature" else "all_literature"
    on_other = claim.paper in {str(pmid) for pmid in paths.get(other) or []}
    evidence = {"path": name, "path_length": len(path), f"on_{other}": on_other, "source": "stored structure"}
    if claim.paper in path:
        return _result(
            claim,
            "supported",
            f"Position {path.index(claim.paper) + 1} of {len(path)} on the {name} main path.",
            **evidence,
        )
    return _result(claim, "contradicted", f"Not on this revision's {name} main path.", **evidence)


def _check_root(claim: HistoricalClaim, structure: Mapping[str, Any]) -> dict[str, Any]:
    roots = [item for item in structure.get("roots") or [] if isinstance(item, dict)]
    for rank, item in enumerate(roots, start=1):
        if str(item.get("pmid")) == claim.paper:
            return _result(
                claim,
                "supported",
                f"Root {rank} of {len(roots)}: cited by {item.get('citing_papers')} papers of the population "
                f"(share {item.get('share')}).",
                root=dict(item),
                source="stored structure",
            )
    return _result(
        claim,
        "not_supported",
        f"Not among this revision's {len(roots)} top roots (references outside the query that the population cites "
        "most); a less-cited root is not listed.",
        source="stored structure",
    )


def _check_published_by(claim: HistoricalClaim, records: Mapping[str, CitationRecord]) -> dict[str, Any]:
    year = _year(records, claim.paper)
    evidence = {"publication_year": year, "source": "iCite publication year"}
    if year is None:
        return _result(claim, "unverifiable", "The publication year is unknown.", **evidence)
    if year <= int(claim.year or 0):
        return _result(claim, "supported", f"Published in {year}.", **evidence)
    return _result(claim, "contradicted", f"Published in {year}, after {claim.year}.", **evidence)


def _check_earliest(
    claim: HistoricalClaim, structure: Mapping[str, Any], records: Mapping[str, CitationRecord]
) -> dict[str, Any]:
    raw_population = structure.get("population")
    population: Mapping[str, Any] = raw_population if isinstance(raw_population, dict) else {}
    raw_years = population.get("years")
    years = raw_years if isinstance(raw_years, list) else None
    first = years[0] if years else None
    year = _year(records, claim.paper)
    evidence = {"publication_year": year, "population_first_year": first, "source": "stored structure and iCite"}
    if first is None or year is None:
        return _result(claim, "unverifiable", "The paper's or the population's first year is unknown.", **evidence)
    if year > first:
        return _result(
            claim, "contradicted", f"Published in {year}; the population has papers from {first}.", **evidence
        )
    if year < first:
        return _result(
            claim,
            "unverifiable",
            f"Published in {year}, before the population starts ({first}): not in it.",
            **evidence,
        )
    return _result(
        claim,
        "supported",
        f"Published in {year}, the population's first year; other papers from {year} may exist and the query may "
        "miss earlier work (see roots).",
        **evidence,
    )


def _check_never_cocited(
    claim: HistoricalClaim,
    links: Mapping[str, CitationLinks],
    citer_years: Mapping[str, int | None],
    by_year: int | None,
) -> dict[str, Any]:
    first, second = claim.pmid or "", claim.other or ""
    missing = [pmid for pmid in (first, second) if pmid not in links]
    if missing:
        return _result(claim, "unverifiable", f"iCite has no record of {', '.join(missing)}.")
    common = set(links[first].cited_by) & set(links[second].cited_by)
    counts: dict[str, Any] = {
        "cited_by": {first: len(links[first].cited_by), second: len(links[second].cited_by)},
        "co_citing_any_year": len(common),
    }
    limit = f" by {by_year}" if by_year is not None else ""
    if common and by_year is None:
        # Without a year limit any common citing paper disproves the claim, dated or not.
        known = sorted(
            (pmid for pmid in common if citer_years.get(pmid) is not None), key=lambda p: (citer_years[p] or 0, int(p))
        )
        return _result(
            claim,
            "contradicted",
            f"{len(common)} paper(s) in iCite cite both {first} and {second}.",
            co_citing=len(common),
            earliest=[{"pmid": pmid, "year": citer_years[pmid]} for pmid in known[:_COCITING_SHOWN]],
            **counts,
        )
    dated = sorted(
        (
            pmid
            for pmid in common
            if (year := citer_years.get(pmid)) is not None and by_year is not None and year <= by_year
        ),
        key=lambda pmid: (citer_years[pmid] or 0, int(pmid)),
    )
    if dated:
        return _result(
            claim,
            "contradicted",
            f"{len(dated)} paper(s) cite both{limit}; the earliest is PMID {dated[0]} ({citer_years[dated[0]]}).",
            co_citing=len(dated),
            earliest=[{"pmid": pmid, "year": citer_years[pmid]} for pmid in dated[:_COCITING_SHOWN]],
            **counts,
        )
    # Years are read for a capped number of co-citing papers per check; a paper
    # whose year was not read, or has none, may predate the limit.
    unknown = sorted((pmid for pmid in common if citer_years.get(pmid) is None), key=int)
    if unknown:
        return _result(
            claim,
            "not_supported",
            f"{len(unknown)} paper(s) citing both have no year on record here; they may predate {by_year}.",
            undated_co_citing=unknown[:_COCITING_SHOWN],
            **counts,
        )
    return _result(
        claim,
        "supported",
        f"No paper in iCite cites both {first} and {second}{limit} (citations that resolve to a PMID only).",
        **counts,
    )


def _check_no_study_before(claim: HistoricalClaim, match: MatchCount | None, problem: str | None) -> dict[str, Any]:
    if match is None:
        return _result(claim, "unverifiable", problem or "PubMed could not be searched.")
    evidence: dict[str, Any] = {"query": match.query, "max_year": claim.year, "count": match.count}
    if match.ignored:
        return _result(
            claim,
            "unverifiable",
            f"PubMed did not run the query as written ({', '.join(match.ignored)}); rephrase the terms.",
            **evidence,
        )
    if match.count:
        return _result(
            claim,
            "contradicted",
            f"PubMed finds {match.count} record(s) of the topic matching the terms by {claim.year}.",
            first_pmids=match.pmids,
            **evidence,
        )
    return _result(
        claim,
        "supported",
        f"PubMed finds no record of the topic matching the terms by {claim.year}; the count depends on the words "
        "searched.",
        **evidence,
    )


def verify_claims(
    claims: Sequence[HistoricalClaim],
    *,
    structure: Mapping[str, Any] | None,
    records: Mapping[str, CitationRecord],
    records_available: bool = True,
    links: Mapping[str, CitationLinks] | None = None,
    citer_years: Mapping[str, int | None] | None = None,
    pubmed_counts: Mapping[int, MatchCount] | None = None,
    problems: Mapping[int, str] | None = None,
) -> dict[str, Any]:
    """Return a verdict with evidence for each claim, plus counts and limits.

    Args:
        claims: Claims to check, at most :data:`MAX_CLAIMS`.
        structure: The revision's stored knowledge-flow structure, if any.
        records: iCite records of every PMID the claims name (missing PMIDs
            make year- and reference-based claims unverifiable).
        records_available: ``False`` when iCite could not be read at all.
        links: iCite citing-paper lists of the papers ``never_cocited`` claims name.
        citer_years: Publication years of the papers citing both of a pair.
        pubmed_counts: PubMed counts of ``no_study_before`` claims, by claim index.
        problems: Why a claim's PubMed count is missing, by claim index.
    """
    if not claims:
        raise ValueError("Pass at least one claim to check")
    if len(claims) > MAX_CLAIMS:
        raise ValueError(f"At most {MAX_CLAIMS} claims can be checked at once")
    usable = structure if isinstance(structure, dict) and structure.get("status") == "ok" else None
    time_model = usable.get("time_model") if usable is not None else None
    valid_time = time_model.get("valid_time") if isinstance(time_model, dict) else None
    cut_year = valid_time.get("cut_year") if isinstance(valid_time, dict) else None

    results: list[dict[str, Any]] = []
    for index, claim in enumerate(claims):
        if claim.kind in _STRUCTURE_KINDS and usable is None:
            result = _result(claim, "unverifiable", "This revision has no computed knowledge-flow structure.")
        elif claim.kind == "on_main_path":
            result = _check_on_main_path(claim, usable or {})
        elif claim.kind == "root":
            result = _check_root(claim, usable or {})
        elif claim.kind == "no_study_before":
            result = _check_no_study_before(claim, (pubmed_counts or {}).get(index), (problems or {}).get(index))
        elif not records_available:
            result = _result(claim, "unverifiable", "iCite could not be read; retry the check later.")
        elif claim.kind == "precedes":
            result = _check_precedes(claim, records)
        elif claim.kind == "builds_on":
            result = _check_builds_on(claim, records)
        elif claim.kind == "published_by":
            result = _check_published_by(claim, records)
        elif claim.kind == "never_cocited":
            by_year = claim.year if claim.year is not None else cut_year
            result = _check_never_cocited(claim, links or {}, citer_years or {}, by_year)
        else:
            result = _check_earliest(claim, usable or {}, records)
        if cut_year is not None:
            later = [pmid for pmid in claim.pmids if (year := _year(records, pmid)) is not None and year > cut_year]
            if later:
                result["after_cut"] = later
        results.append({"index": index, **result})

    counts = Counter(result["verdict"] for result in results)
    limits: list[str] = []
    if cut_year is not None and any("after_cut" in result for result in results):
        limits.append(
            f"This chronicle reconstructs the topic as of {cut_year}; claims naming papers published later "
            "('after_cut') use hindsight and do not belong in an account of that time."
        )
    if usable is None:
        limits.append("Structure claims need a revision with a computed knowledge-flow structure; rebuild it.")
    return {
        "claims": results,
        "counts": {verdict: counts.get(verdict, 0) for verdict in VERDICTS},
        "cut_year": cut_year,
        "limits": limits,
    }


__all__ = [
    "CLAIM_KINDS",
    "DESIGN_FILTERS",
    "MAX_CLAIM_TERMS_CHARS",
    "MAIN_PATHS",
    "MAX_CLAIMS",
    "VERDICTS",
    "HistoricalClaim",
    "verify_claims",
]
