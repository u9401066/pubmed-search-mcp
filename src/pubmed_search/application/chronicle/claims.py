"""Mechanical checks of historical claims against a chronicle revision.

An agent writing the history of a field makes claims of a few recurring
shapes: one paper came before another, a paper built on another, a paper lies
on the field's main line, the field rests on a paper outside the query, a paper
was already published by some year, or a paper was the earliest of the topic.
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

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .knowledge_flow import CitationRecord

#: Claim kinds and the fields each one uses besides ``pmid``.
CLAIM_KINDS: dict[str, tuple[str, ...]] = {
    "precedes": ("other",),
    "builds_on": ("other",),
    "on_main_path": ("path",),
    "root": (),
    "published_by": ("year",),
    "earliest_in_population": (),
}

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
            for ``builds_on`` the citing paper.
        other: The second paper: the later one (``precedes``) or the paper
            built on (``builds_on``).
        path: Main path for ``on_main_path`` (default ``all_literature``).
        year: Year for ``published_by``.
    """

    kind: str
    pmid: str
    other: str | None = None
    path: str | None = None
    year: int | None = None

    def __post_init__(self) -> None:
        """Reject a claim whose kind or fields do not fit together."""
        if self.kind not in CLAIM_KINDS:
            raise ValueError(f"Unknown claim kind {self.kind!r}; expected one of {', '.join(CLAIM_KINDS)}")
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
        return (self.pmid,) if self.other is None else (self.pmid, self.other)


def _result(claim: HistoricalClaim, verdict: str, reason: str, **evidence: Any) -> dict[str, Any]:
    stated: dict[str, Any] = {"kind": claim.kind, "pmid": claim.pmid}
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
    earlier_year, later_year = _year(records, claim.pmid), _year(records, later)
    evidence = {"years": {claim.pmid: earlier_year, later: later_year}, "source": "iCite publication year"}
    if earlier_year is None or later_year is None:
        return _result(claim, "unverifiable", "A publication year is unknown.", **evidence)
    if earlier_year < later_year:
        return _result(
            claim, "supported", f"{claim.pmid} ({earlier_year}) precedes {later} ({later_year}).", **evidence
        )
    if earlier_year > later_year:
        return _result(
            claim, "contradicted", f"{claim.pmid} ({earlier_year}) follows {later} ({later_year}).", **evidence
        )
    return _result(
        claim,
        "unverifiable",
        f"Both were published in {earlier_year}; publication years cannot order papers within a year.",
        **evidence,
    )


def _check_builds_on(claim: HistoricalClaim, records: Mapping[str, CitationRecord]) -> dict[str, Any]:
    cited = claim.other or ""
    citing = records.get(claim.pmid)
    cited_year = _year(records, cited)
    if citing is None:
        return _result(claim, "unverifiable", f"iCite has no record of {claim.pmid}.", source="iCite references")
    evidence = {
        "years": {claim.pmid: citing.year, cited: cited_year},
        "references_with_pmid": len(citing.references),
        "source": "iCite references (fixed at publication)",
    }
    if citing.year is not None and cited_year is not None and cited_year > citing.year:
        return _result(
            claim,
            "contradicted",
            f"{cited} ({cited_year}) was published after {claim.pmid} ({citing.year}), so it cannot be built on.",
            **evidence,
        )
    if cited in citing.references:
        return _result(claim, "supported", f"{claim.pmid} cites {cited} directly.", **evidence)
    if not citing.references:
        return _result(claim, "unverifiable", f"iCite lists no PMID-resolved references for {claim.pmid}.", **evidence)
    return _result(
        claim,
        "not_supported",
        f"{claim.pmid} does not cite {cited} among its {len(citing.references)} PMID-resolved references; "
        "references without a PMID and indirect influence are not checked.",
        **evidence,
    )


def _check_on_main_path(claim: HistoricalClaim, structure: Mapping[str, Any]) -> dict[str, Any]:
    name = claim.path or "all_literature"
    raw_paths = structure.get("main_path")
    paths: Mapping[str, Any] = raw_paths if isinstance(raw_paths, dict) else {}
    path = [str(pmid) for pmid in paths.get(name) or []]
    other = "primary_studies" if name == "all_literature" else "all_literature"
    on_other = claim.pmid in {str(pmid) for pmid in paths.get(other) or []}
    evidence = {"path": name, "path_length": len(path), f"on_{other}": on_other, "source": "stored structure"}
    if claim.pmid in path:
        return _result(
            claim,
            "supported",
            f"Position {path.index(claim.pmid) + 1} of {len(path)} on the {name} main path.",
            **evidence,
        )
    return _result(claim, "contradicted", f"Not on this revision's {name} main path.", **evidence)


def _check_root(claim: HistoricalClaim, structure: Mapping[str, Any]) -> dict[str, Any]:
    roots = [item for item in structure.get("roots") or [] if isinstance(item, dict)]
    for rank, item in enumerate(roots, start=1):
        if str(item.get("pmid")) == claim.pmid:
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
    year = _year(records, claim.pmid)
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
    year = _year(records, claim.pmid)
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


def verify_claims(
    claims: Sequence[HistoricalClaim],
    *,
    structure: Mapping[str, Any] | None,
    records: Mapping[str, CitationRecord],
    records_available: bool = True,
) -> dict[str, Any]:
    """Return a verdict with evidence for each claim, plus counts and limits.

    Args:
        claims: Claims to check, at most :data:`MAX_CLAIMS`.
        structure: The revision's stored knowledge-flow structure, if any.
        records: iCite records of every PMID the claims name (missing PMIDs
            make year- and reference-based claims unverifiable).
        records_available: ``False`` when iCite could not be read at all.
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
        elif not records_available:
            result = _result(claim, "unverifiable", "iCite could not be read; retry the check later.")
        elif claim.kind == "precedes":
            result = _check_precedes(claim, records)
        elif claim.kind == "builds_on":
            result = _check_builds_on(claim, records)
        elif claim.kind == "published_by":
            result = _check_published_by(claim, records)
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
    "MAIN_PATHS",
    "MAX_CLAIMS",
    "VERDICTS",
    "HistoricalClaim",
    "verify_claims",
]
