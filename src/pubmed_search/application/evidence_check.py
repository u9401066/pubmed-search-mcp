"""Check an agent's evidence before it is delivered.

Design:
    The R1 harness graded agents' answers deterministically: quotes verbatim in
    the source, numbers inside their quotes, every expected study covered once,
    no invented or out-of-set records. Those checks are what a reader needs
    before trusting an answer, so they are a product service here, not only an
    evaluation. Strong models rarely fail them; the point is that a check turns
    "the model said so" into a statement the reader can verify, and that weaker
    models catch their own slips before delivery.

    The report has a verdict for every item, not only for the failing ones: a
    reader who sees six passes and two failures knows what was checked. An
    erratum or a newer version is reported but does not fail the check.

Maintenance:
    Matching rules live in ``domain.services.quote_grounding`` (shared with the
    harness graders). Quotes are matched against PubMed titles and abstracts;
    full-text quotes are reported as unverifiable, never as wrong.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from pubmed_search.application.cochrane_versions import read_review_versions
from pubmed_search.application.integrity_report import add_notice_titles, integrity_not_checked, pubmed_integrity
from pubmed_search.domain.services.publication_integrity import newer_versions
from pubmed_search.domain.services.quote_grounding import (
    closest_passage,
    cut_word,
    merged_number,
    number_in_text,
    quote_in_source,
    quote_pieces,
    shared_runs,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pubmed_search.application.search.source_models import SourceSearchPage

Verdict = Literal["ok", "fail", "not_given", "not_checked"]

MAX_CHECK_ITEMS = 200
MAX_QUOTE_CHARS = 2_000
_FETCH_BATCH = 200
# The newest version of a review is a remark on a quote, and must not hold back its verdict.
_VERSIONS_SECONDS = 10.0
_NOTHING_LIKE_IT = "nothing there is like it"


class EvidenceCheckInputError(ValueError):
    """The answer to check is malformed or too large."""


@dataclass(frozen=True)
class EvidenceItem:
    """One cited record of an answer, with the quote and number it relies on."""

    pmid: str
    quote: str | None = None
    number: int | None = None
    label: str | None = None


@dataclass(frozen=True)
class ItemResult:
    """The verdicts on one item; ``problems`` is empty when it passed."""

    index: int
    pmid: str
    label: str | None
    in_pubmed: bool
    quote: Verdict
    number: Verdict
    integrity: dict[str, Any]
    problems: tuple[str, ...] = ()


@dataclass
class EvidenceCheckReport:
    checked: int
    items: list[ItemResult] = field(default_factory=list)
    unknown_pmids: list[str] = field(default_factory=list)
    flagged: list[dict[str, str]] = field(default_factory=list)
    expected: int | None = None
    missing: list[str] = field(default_factory=list)
    outside: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)

    @property
    def item_problems(self) -> list[ItemResult]:
        return [item for item in self.items if item.problems]

    @property
    def passed(self) -> bool:
        return not (
            self.item_problems or self.unknown_pmids or self.flagged or self.missing or self.outside or self.duplicates
        )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "passed": self.passed,
            "checked": self.checked,
            "items": [asdict(item) for item in self.items],
            "unknown_pmids": self.unknown_pmids,
            "integrity_flags": self.flagged,
            "scope": "quotes are matched against PubMed titles and abstracts",
        }
        if self.expected is not None:
            payload["coverage"] = {
                "expected": self.expected,
                "missing": self.missing,
                "outside": self.outside,
                "duplicates": self.duplicates,
            }
        return payload


def _source_text(row: dict[str, Any]) -> str:
    return " ".join(str(row.get(key) or "") for key in ("title", "abstract"))


def quote_problem(quote: str, source: str) -> str:
    """Why *quote* does not count as verbatim."""
    if merged := merged_number(quote, source):
        return f"quote has {merged[0]} where the PubMed record has {merged[1]}"
    problem = "quote is not verbatim in the PubMed title or abstract"
    pieces = quote_pieces(quote)
    if len(pieces) > 1:
        absent = [piece for piece in pieces if not quote_in_source(piece, source)]
        if not absent:
            return f"{problem}: its parts are there, but not in this order"
        if len(absent) < len(pieces):
            said = "; ".join(f'"{piece}" ({_nearest(piece, source)})' for piece in absent)
            return f"{problem}; of its {len(pieces)} parts, {len(absent)} not there: {said}"
    nearest = _nearest(quote, source)
    return f"{problem}{', and' if nearest == _NOTHING_LIKE_IT else ';'} {nearest}"


def _nearest(quote: str, source: str) -> str:
    """What *source* has instead of *quote*: a passage like it, or the parts of it that are there."""
    if cut := cut_word(quote, source):
        return f'"{cut[0]}" is cut from "{cut[1]}" there'
    present, added = shared_runs(quote, source)
    closest = closest_passage(quote, source)
    # One passage says less than the parts when all of them are there but it does not hold them all.
    if closest and (added or all(part in closest[0] for part in present)):
        return f'closest there ({closest[1]:.0%} of the words alike): "{closest[0]}"'
    if not present:
        return _NOTHING_LIKE_IT

    def listed(parts: list[str]) -> str:
        return ", ".join(f'"{part}"' for part in parts)

    # A few words are no run of their own, but the record may have them at another place.
    elsewhere = [part for part in added if quote_in_source(part.strip(":()"), source)]
    absent = [part for part in added if part not in elsewhere]
    if not absent:
        return f"its parts are there, but not together in this order: {listed(present + elsewhere)}"
    return (
        f"only this is there: {listed(present)}"
        + (f"; at another place: {listed(elsewhere)}" if elsewhere else "")
        + f"; not there: {listed(absent)}"
    )


def _check_item(
    index: int, pmid: str, item: EvidenceItem, record: dict[str, Any] | None, integrity: dict[str, Any]
) -> ItemResult:
    problems: list[str] = []
    quote: Verdict = "not_given" if item.quote is None else "not_checked"
    number: Verdict = "not_given" if item.number is None else "not_checked"
    if not pmid.isdigit():
        problems.append("not a PubMed ID")
    elif record is not None:
        if item.quote is not None:
            source = _source_text(record)
            quote = "ok" if quote_in_source(item.quote, source) else "fail"
            if quote == "fail":
                problems.append(quote_problem(item.quote, source))
            if item.number is not None:
                number = "ok" if number_in_text(item.number, item.quote) else "fail"
                if number == "fail":
                    problems.append(f"number {item.number} does not appear in its quote")
        elif item.number is not None:
            problems.append("number has no quote to check it against")
    return ItemResult(index, pmid, item.label, record is not None, quote, number, integrity, tuple(problems))


class EvidenceCheckService:
    """Deterministic pre-delivery checks of cited records, quotes and numbers."""

    def __init__(self, searcher: Any) -> None:
        self._searcher = searcher

    async def _records(self, pmids: Sequence[str]) -> dict[str, dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        for offset in range(0, len(pmids), _FETCH_BATCH):
            # Fresh records: a retraction can be newer than any cached copy.
            batch = list(pmids[offset : offset + _FETCH_BATCH])
            for row in await self._searcher.fetch_details(batch, max_age_seconds=0) or []:
                if isinstance(row, dict) and row.get("pmid"):
                    found[str(row["pmid"])] = row
        return found

    async def _search(self, query: str, limit: int) -> SourceSearchPage[dict[str, Any]]:
        page: SourceSearchPage[dict[str, Any]] = await self._searcher.search_page(query, limit=limit)
        return page

    async def check(
        self, items: Sequence[EvidenceItem], *, expected_pmids: Sequence[str] | None = None
    ) -> EvidenceCheckReport:
        if not items:
            msg = "Provide at least one cited record to check"
            raise EvidenceCheckInputError(msg)
        if len(items) > MAX_CHECK_ITEMS:
            msg = f"At most {MAX_CHECK_ITEMS} records per check"
            raise EvidenceCheckInputError(msg)
        cited = [item.pmid.strip() for item in items]
        numeric = list(dict.fromkeys(pmid for pmid in cited if pmid.isdigit()))
        records = await self._records(numeric)
        report = EvidenceCheckReport(checked=len(items))
        report.unknown_pmids = [pmid for pmid in numeric if pmid not in records]
        reviews = await read_review_versions(records.values(), self._search, seconds=_VERSIONS_SECONDS)
        integrity = {pmid: pubmed_integrity(reviews.linked(row)) for pmid, row in records.items()}
        for pmid, row in records.items():
            if reviews.unread(row) and not newer_versions(row):
                integrity[pmid]["versions_not_looked_up"] = True
        await add_notice_titles(integrity.values(), self._searcher.fetch_details, reviews)
        for pmid, found in integrity.items():
            if found["caution"]:
                report.flagged.append({"pmid": pmid, "status": found["status"]})
            elif found.get("is_notice"):
                # A retraction or erratum notice cited as if it were a study.
                report.flagged.append({"pmid": pmid, "status": "notice_record"})
        for index, (pmid, item) in enumerate(zip(cited, items, strict=True), start=1):
            report.items.append(
                _check_item(index, pmid, item, records.get(pmid), integrity.get(pmid) or integrity_not_checked())
            )
        if expected_pmids is not None:
            expected = list(dict.fromkeys(pmid.strip() for pmid in expected_pmids if pmid.strip()))
            cited_set = set(cited)
            report.expected = len(expected)
            report.missing = [pmid for pmid in expected if pmid not in cited_set]
            report.outside = sorted(cited_set - set(expected))
            report.duplicates = sorted(pmid for pmid, count in Counter(cited).items() if count > 1)
        return report


__all__ = [
    "MAX_CHECK_ITEMS",
    "MAX_QUOTE_CHARS",
    "EvidenceCheckInputError",
    "EvidenceCheckReport",
    "EvidenceCheckService",
    "EvidenceItem",
    "ItemResult",
    "quote_problem",
]
