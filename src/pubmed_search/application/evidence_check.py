"""Check an agent's evidence before it is delivered.

Design:
    The R1 harness graded agents' answers deterministically: quotes verbatim in
    the source, numbers inside their quotes, every expected study covered once,
    no invented or out-of-set records. Those checks are what a reader needs
    before trusting an answer, so they are a product service here, not only an
    evaluation. Strong models rarely fail them; the point is that a check turns
    "the model said so" into a statement the reader can verify, and that weaker
    models catch their own slips before delivery.

Maintenance:
    Matching rules live in ``domain.services.quote_grounding`` (shared with the
    harness graders). Quotes are matched against PubMed titles and abstracts;
    full-text quotes are reported as unverifiable, never as wrong.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pubmed_search.domain.services.publication_integrity import assess_integrity
from pubmed_search.domain.services.quote_grounding import number_in_text, quote_in_source

if TYPE_CHECKING:
    from collections.abc import Sequence

MAX_CHECK_ITEMS = 200
MAX_QUOTE_CHARS = 2_000
_FETCH_BATCH = 200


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
class ItemProblem:
    index: int
    pmid: str
    label: str | None
    problems: tuple[str, ...]


@dataclass
class EvidenceCheckReport:
    checked: int
    item_problems: list[ItemProblem] = field(default_factory=list)
    unknown_pmids: list[str] = field(default_factory=list)
    flagged: list[dict[str, str]] = field(default_factory=list)
    expected: int | None = None
    missing: list[str] = field(default_factory=list)
    outside: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not (
            self.item_problems or self.unknown_pmids or self.flagged or self.missing or self.outside or self.duplicates
        )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "passed": self.passed,
            "checked": self.checked,
            "problems": [
                {"index": item.index, "pmid": item.pmid, "label": item.label, "problems": list(item.problems)}
                for item in self.item_problems
            ],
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
        for pmid in numeric:
            row = records.get(pmid)
            if row is None:
                continue
            integrity = assess_integrity([("pubmed", row)])
            if integrity.caution:
                report.flagged.append({"pmid": pmid, "status": integrity.status})
            elif integrity.is_notice:
                # A retraction or erratum notice cited as if it were a study.
                report.flagged.append({"pmid": pmid, "status": "notice_record"})
        for index, item in enumerate(items, start=1):
            pmid = item.pmid.strip()
            problems: list[str] = []
            if not pmid.isdigit():
                problems.append("not a PubMed ID")
            elif pmid in records:
                source = _source_text(records[pmid])
                if item.quote is not None and not quote_in_source(item.quote, source):
                    problems.append("quote is not verbatim in the PubMed title or abstract")
                if item.number is not None:
                    if item.quote is None:
                        problems.append("number has no quote to check it against")
                    elif not number_in_text(item.number, item.quote):
                        problems.append(f"number {item.number} does not appear in its quote")
            if problems:
                report.item_problems.append(ItemProblem(index, pmid, item.label, tuple(problems)))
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
    "ItemProblem",
]
