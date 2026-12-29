"""Study design of records nothing else classified, learned from the same population's indexed records.

Why this decider. PubMed publication types name a record's design only after
indexing, and the text heuristic recognizes a design for about half of the
indexed records it is tried on. A zero-shot decision model was right on 27% of
the rest (docs/reports/decision_model_difference_2026-12-09.md). The
population a chronicle is built from already holds hundreds of indexed
records: publication types are free, plentiful labels. A TF-IDF logistic
regression per design family, trained on them and used only where its top
family beats the runner-up by :data:`MIN_MARGIN`, was right on 96% of the
records it filled in a five-fold replay on three topics, and filled 30% of the
records the heuristic could not classify (0.17.0 addendum).

The cascade a chronicle applies is: PubMed indexing, then text patterns, then
this classifier, then the optional decision model, then unknown. Each later
step sees only what the earlier ones left, and each label says where it came
from (``[heuristic]``, ``[learned]``, ``[model]``).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from operator import itemgetter
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

#: Version of the classifier rules; changes when the features, model or thresholds change.
POLICY_VERSION = "study-design-learned/2"
#: Fewer indexed records than this and the classifier abstains: with 40 it filled
#: 0.5% of records, with 80 it filled 6% at 91% accuracy.
MIN_TRAINING_RECORDS = 100
#: A family needs this many indexed records to be predicted at all.
MIN_PER_FAMILY = 5
#: Smallest lead of the top family's score over the runner-up's for a prediction to be used.
MIN_MARGIN = 0.3


@dataclass(frozen=True)
class LearnedDesign:
    """A family the classifier names for one record and its lead over the runner-up."""

    family: str
    margin: float


@dataclass(frozen=True)
class DesignPredictions:
    """What the classifier did for one population."""

    predictions: dict[str, LearnedDesign] = field(default_factory=dict)
    trained_on: int = 0
    families: dict[str, int] = field(default_factory=dict)
    asked: int = 0
    abstained: str | None = None

    def describe(self) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "policy": POLICY_VERSION,
            "trained_on": self.trained_on,
            "families": self.families,
            "asked": self.asked,
            "filled": len(self.predictions),
            "min_margin": MIN_MARGIN,
        }
        if self.abstained:
            summary["abstained"] = self.abstained
        return summary


def predict_designs(
    training: Sequence[tuple[str, str]],
    targets: Mapping[str, str],
    *,
    min_margin: float = MIN_MARGIN,
) -> DesignPredictions:
    """Predict design families for *targets* (id to text) from *training* (text, family) pairs.

    Returns only predictions whose margin reaches *min_margin*; everything else
    stays unclassified. Deterministic for the same inputs.
    """
    if not targets:
        return DesignPredictions(trained_on=len(training))
    counts = Counter(family for _, family in training)
    families = sorted(family for family, count in counts.items() if count >= MIN_PER_FAMILY)
    if len(training) < MIN_TRAINING_RECORDS or len(families) < 2:
        reason = (
            f"{len(training)} indexed records; at least {MIN_TRAINING_RECORDS} are needed"
            if len(training) < MIN_TRAINING_RECORDS
            else f"fewer than two design families have {MIN_PER_FAMILY} indexed records"
        )
        return DesignPredictions(trained_on=len(training), families=dict(counts), asked=len(targets), abstained=reason)
    # Imported here: a chronicle without unclassified records never needs the models.
    from pubmed_search.application.deciders.text_models import fit_logistic, predict_logistic, tfidf_matrix, tokenize

    target_ids = list(targets)
    documents = [tokenize(text) for text, _ in training] + [tokenize(targets[key]) for key in target_ids]
    matrix = tfidf_matrix(documents)
    if not matrix.n_features:
        return DesignPredictions(
            trained_on=len(training), families=dict(counts), asked=len(targets), abstained="no shared vocabulary"
        )
    train_rows = matrix.take(range(len(training)))
    target_rows = matrix.take(range(len(training), len(training) + len(target_ids)))
    scores = zip(
        *(
            predict_logistic(target_rows, fit_logistic(train_rows, [int(label == family) for _, label in training]))
            for family in families
        ),
        strict=True,
    )
    predictions: dict[str, LearnedDesign] = {}
    for key, by_family in zip(target_ids, scores, strict=True):
        # Families are in name order, which decides an exact tie.
        (top, family), (second, _) = sorted(zip(by_family, families, strict=True), key=itemgetter(0), reverse=True)[:2]
        if top - second >= min_margin:
            predictions[key] = LearnedDesign(family, round(top - second, 4))
    return DesignPredictions(
        predictions=predictions,
        trained_on=len(training),
        families={family: counts[family] for family in families},
        asked=len(targets),
    )


__all__ = [
    "MIN_MARGIN",
    "MIN_PER_FAMILY",
    "MIN_TRAINING_RECORDS",
    "POLICY_VERSION",
    "DesignPredictions",
    "LearnedDesign",
    "predict_designs",
]
