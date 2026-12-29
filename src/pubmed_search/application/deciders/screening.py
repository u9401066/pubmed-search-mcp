"""Screening priority from several deciders: priors until the screeners' own decisions can teach.

Why this combination. Replaying evidence-ledger batches on seven CLEF TAR 2017
reviews (docs/reports/decision_model_difference_2026-12-09.md and the 0.17.0
addendum) gave WSS@95:

- insertion order -0.002; BM25 against the question 0.467;
- a TF-IDF logistic regression retrained on the decisions made so far 0.657,
  but it cannot start before one include and one exclude exist, so it found
  only 36% of includes in the first 10% screened;
- BM25 until then, the learner afterwards: 0.647 with 59% in the first 10%;
- adding a zero-shot decision model to the prior: 0.693 with 68%;
- fusing the learner with BM25 after labels exist lowered WSS@95 (0.627).

So priors (BM25, and the external model when configured) are fused by mean
rank only while the learner has nothing to learn from; afterwards the learner
ranks alone. Every decider is deterministic given the ledger's records and
decisions, so the same ledger state gives the same order.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from pubmed_search.application.deciders.text_models import (
    bm25_scores,
    fit_logistic,
    logistic_margins,
    mean_rank,
    tfidf_matrix,
    tokenize,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from pubmed_search.application.deciders.logistic import SparseRows

LEXICAL = "lexical"
LEARNED = "learned"
MODEL = "model"
LOCAL_DECIDERS = (LEXICAL, LEARNED)
#: Version of the ranking rules; changes when a decider or the combination changes.
POLICY_VERSION = "screening-priority/2"
#: The learner needs at least this many decided records of each class.
MIN_LABELS_PER_CLASS = 1
#: Learned scores equal to this many decimals are a tie, which queue order
#: decides: the fit is not more exact than that, and the last bits of a float
#: may differ between machines.
SCORE_DECIMALS = 6


@dataclass(frozen=True)
class ScreeningDeciders:
    """Which local deciders order the screening queue (``PUBMED_SCREENING_DECIDERS``)."""

    lexical: bool = True
    learned: bool = True

    @classmethod
    def parse(cls, value: str | None) -> ScreeningDeciders:
        names = {part.strip().lower() for part in (value or "").split(",") if part.strip()}
        if names in ({"off"}, {"none"}, set()):
            return cls(lexical=False, learned=False)
        unknown = names - set(LOCAL_DECIDERS)
        if unknown:
            msg = f"unknown screening deciders: {', '.join(sorted(unknown))} (use {', '.join(LOCAL_DECIDERS)} or off)"
            raise ValueError(msg)
        return cls(lexical=LEXICAL in names, learned=LEARNED in names)

    @property
    def names(self) -> list[str]:
        return [name for name, on in ((LEXICAL, self.lexical), (LEARNED, self.learned)) if on]


@dataclass(frozen=True)
class ScreeningRanking:
    """An order for open records and how it was made."""

    order: list[str]
    basis: str  # "learned" or "priors"
    deciders: list[str]
    labels: dict[str, int] = field(default_factory=dict)

    def describe(self, *, open_count: int) -> dict[str, Any]:
        if self.basis == LEARNED:
            how = (
                "Ranked by a classifier retrained on this ledger's own screening decisions "
                f"({self.labels.get('include', 0)} include, {self.labels.get('exclude', 0)} exclude)."
            )
        else:
            how = (
                "Ranked by "
                + " and ".join(
                    {"lexical": "word overlap with the ledger question (BM25)", "model": "the decision model"}[name]
                    for name in self.deciders
                )
                + "; a classifier takes over once the ledger holds at least one include and one exclude."
            )
        return {
            "policy": POLICY_VERSION,
            "basis": self.basis,
            "deciders": self.deciders,
            "labels": self.labels,
            "open": open_count,
            "note": how + " Order only: nothing was excluded and every record still needs your decision.",
        }


def rank_screening(
    texts: Mapping[str, str],
    open_items: Sequence[str],
    labels: Mapping[str, int],
    question: str,
    deciders: ScreeningDeciders,
    *,
    model_scores: Mapping[str, float] | None = None,
) -> ScreeningRanking | None:
    """Order *open_items*; ``None`` when no decider applies.

    *texts* maps PMIDs to title plus abstract: the open and decided records, and
    any others whose words should count when the learner weighs a word by how
    rare it is. The work on the texts is reused while they stay the same.
    *labels* maps decided PMIDs to 1 (include) or 0 (exclude). *model_scores* are external
    decision-model scores for some open records; records it did not score rank
    after those it did within that prior.
    """
    open_list = list(open_items)
    if not open_list:
        return None
    counts = {
        "include": sum(1 for value in labels.values() if value),
        "exclude": sum(1 for v in labels.values() if not v),
    }
    if deciders.learned and min(counts.values()) >= MIN_LABELS_PER_CLASS:
        decided = [pmid for pmid in labels if pmid in texts]
        # Sorted, so that a decision moves no row: the same texts give the same matrix.
        row_of = {pmid: row for row, pmid in enumerate(sorted({*texts, *open_list}))}
        matrix = _text_matrix(tuple(texts.get(pmid, "") for pmid in row_of))
        if matrix.n_features:
            model = fit_logistic(matrix.take(row_of[pmid] for pmid in decided), [labels[pmid] for pmid in decided])
            scores = logistic_margins(matrix.take(row_of[pmid] for pmid in open_list), model)
            keyed = [-round(score, SCORE_DECIMALS) for score in scores]
            return ScreeningRanking(_order(open_list, keyed), LEARNED, [LEARNED], counts)
    priors: list[list[float]] = []
    used: list[str] = []
    if deciders.lexical:
        lexical = bm25_scores([tokenize(texts.get(pmid, "")) for pmid in open_list], tokenize(question))
        if any(lexical):
            priors.append(lexical)
            used.append(LEXICAL)
    if model_scores:
        # Unscored records sort after scored ones within this prior.
        priors.append([float(model_scores.get(pmid, -1.0)) for pmid in open_list])
        used.append(MODEL)
    if not priors:
        return None
    return ScreeningRanking(_order(open_list, mean_rank(*priors)), "priors", used, counts)


@lru_cache(maxsize=1)
def _text_matrix(texts: tuple[str, ...]) -> SparseRows:
    """The TF-IDF rows of *texts*; the last ones are kept for the next batch."""
    return tfidf_matrix([tokenize(text) for text in texts])


def _order(items: list[str], keys: Sequence[float]) -> list[str]:
    """Lower key first; ties keep insertion order."""
    return [items[index] for index in sorted(range(len(items)), key=lambda index: (keys[index], index))]


__all__ = [
    "LEARNED",
    "LEXICAL",
    "LOCAL_DECIDERS",
    "MIN_LABELS_PER_CLASS",
    "MODEL",
    "POLICY_VERSION",
    "ScreeningDeciders",
    "ScreeningRanking",
    "rank_screening",
]
