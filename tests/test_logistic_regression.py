"""The standard-library classifier behind the local screening and study-design deciders.

The problem it solves has one solution, so these tests check the solution by its
definition, computed here the slow and obvious way, instead of pinned numbers.
"""

from __future__ import annotations

import math
import random
from collections import Counter
from itertools import islice
from typing import TYPE_CHECKING

import pytest

from pubmed_search.application.deciders import logistic
from pubmed_search.application.deciders.screening import ScreeningDeciders, rank_screening
from pubmed_search.application.deciders.text_models import (
    fit_logistic,
    logistic_margins,
    predict_logistic,
    tfidf_matrix,
    tokenize,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


def _documents(count: int, *, seed: int = 7, length: int = 40) -> tuple[list[list[str]], list[int]]:
    """Token lists with a long-tailed vocabulary; one in eight is on topic."""
    rng = random.Random(seed)
    documents, labels = [], []
    for index in range(count):
        label = int(index % 8 == 0)
        words = [f"w{int(rng.paretovariate(0.6)) % 3000}" for _ in range(length)]
        words += [f"topic{rng.randrange(30)}" for _ in range(6 if label else 1)]
        rng.shuffle(words)
        documents.append(words)
        labels.append(label)
    return documents, labels


def _defined_rows(documents: Sequence[Sequence[str]]) -> list[dict[str, float]]:
    """TF-IDF as defined: words and word pairs, (1 + ln tf) (ln((1 + n) / (1 + df)) + 1), unit length."""
    counts = [
        Counter([*doc, *(f"{a} {b}" for a, b in zip(doc, islice(doc, 1, None), strict=False))]) for doc in documents
    ]
    df = Counter(term for row in counts for term in row)
    rows = []
    for row in counts:
        weights = {
            term: (1 + math.log(n)) * (math.log((1 + len(documents)) / (1 + df[term])) + 1)
            for term, n in row.items()
            if df[term] >= 2
        }
        length = math.sqrt(sum(value * value for value in weights.values()))
        rows.append({term: value / length for term, value in weights.items()})
    return rows


@pytest.mark.parametrize(("count", "trained"), [(12, 9), (300, 200)])
def test_the_fit_is_the_optimum_of_the_stated_objective(count: int, trained: int) -> None:
    documents, labels = _documents(count)
    matrix, defined = tfidf_matrix(documents), _defined_rows(documents)
    assert matrix.n_features == len({term for row in defined for term in row})

    model = fit_logistic(matrix.take(range(trained)), labels[:trained])
    margins = logistic_margins(matrix, model)

    # Zero gradient: the weights are the training rows, each times its cost and its error.
    positives = sum(labels[:trained])
    weights: Counter[str] = Counter()
    errors = []
    for row, label, margin in zip(defined[:trained], labels[:trained], margins, strict=False):
        cost = trained / (2 * (positives if label else trained - positives))
        errors.append(cost * (label - 1 / (1 + math.exp(-margin))))
        for term, value in row.items():
            weights[term] += errors[-1] * value
    assert sum(errors) == pytest.approx(0, abs=1e-4)
    for row, margin in zip(defined, margins, strict=True):
        assert margin == pytest.approx(sum(weights[t] * v for t, v in row.items()) + model[1], abs=1e-4)


def test_stopping_later_moves_no_score_that_ranking_looks_at(monkeypatch: pytest.MonkeyPatch) -> None:
    documents, labels = _documents(400)
    matrix = tfidf_matrix(documents)
    train, rest = matrix.take(range(250)), matrix.take(range(250, 400))
    shipped = logistic_margins(rest, fit_logistic(train, labels[:250]))
    monkeypatch.setattr(logistic, "TOLERANCE", 1e-10)
    exact = logistic_margins(rest, fit_logistic(train, labels[:250]))
    assert shipped == pytest.approx(exact, abs=5e-6)
    assert sorted(range(150), key=shipped.__getitem__) == sorted(range(150), key=exact.__getitem__)


@pytest.mark.parametrize("positives", [1, 100, 799])
def test_a_fit_needs_few_passes_over_the_records(positives: int, monkeypatch: pytest.MonkeyPatch) -> None:
    # The time of a fit is its passes. Titles and abstracts of real screening topics need 5 to 25.
    passes = 0
    multiply = logistic._RowProducts.__call__

    def counted(self: logistic._RowProducts, vector: Sequence[float]) -> list[float]:
        nonlocal passes
        passes += 1
        return multiply(self, vector)

    monkeypatch.setattr(logistic._RowProducts, "__call__", counted)
    documents, _ = _documents(800)
    fit_logistic(tfidf_matrix(documents), [int(index < positives) for index in range(800)])
    assert 0 < passes <= 30


@pytest.mark.parametrize("seed", [20, 35, 48])
def test_one_include_among_thousands_of_near_copies_still_reaches_the_optimum(seed: int) -> None:
    # Two words and one include in 2,000 records: here a roughly solved Newton step points uphill.
    rng = random.Random(seed)
    documents = [[rng.choice("ab") * 2 for _ in range(rng.randint(1, 3))] for _ in range(2000)]
    labels = [1] + [0] * 1999
    matrix = tfidf_matrix(documents)
    weights, intercept = fit_logistic(matrix, labels)

    errors = [
        (1000 if label else 1000 / 1999) * (label - probability)
        for label, probability in zip(labels, predict_logistic(matrix, (weights, intercept)), strict=True)
    ]
    assert sum(errors) == pytest.approx(0, abs=1e-4)
    assert weights == pytest.approx(matrix.combine(errors), abs=1e-4)


def test_records_without_known_terms_get_the_intercept() -> None:
    documents = [
        ["alpha", "beta"],
        ["alpha", "beta"],
        ["gamma", "delta"],
        ["gamma", "delta"],
        [],
        ["unseen"],
        ["alpha"],
    ]
    matrix = tfidf_matrix(documents)
    model = fit_logistic(matrix.take(range(5)), [1, 1, 0, 0, 0])
    empty, unseen, single = logistic_margins(matrix.take([4, 5, 6]), model)
    assert empty == unseen == model[1]
    assert single > empty


def test_far_away_records_keep_finite_probabilities_and_their_order() -> None:
    documents = [["alpha"] * 5, ["alpha"], ["beta"], ["beta"] * 5]
    rows = tfidf_matrix(documents)
    probabilities = predict_logistic(rows, ([0.0, 5000.0, -5000.0], 0.0))
    assert probabilities == [1.0, 1.0, 0.0, 0.0]
    model = fit_logistic(rows, [1, 1, 0, 0], c=1e4)
    assert all(math.isfinite(margin) for margin in logistic_margins(rows, model))


def test_one_class_is_refused() -> None:
    with pytest.raises(ValueError, match="both classes"):
        fit_logistic(tfidf_matrix([["alpha"], ["alpha"]]), [1, 1])


def test_equal_records_keep_queue_order_and_decision_order_does_not_matter() -> None:
    texts = {
        "9": "statin trial",
        "8": "cancer registry",
        "1": "statin trial",
        "5": "cancer registry",
        "3": "statin trial",
    }
    labels = {"9": 1, "8": 0}
    for queue in (["3", "5", "1"], ["1", "5", "3"]):
        ranking = rank_screening(texts, queue, labels, "statins", ScreeningDeciders())
        assert ranking is not None
        assert ranking.order == [queue[0], queue[2], "5"]
        reversed_state = rank_screening(
            dict(reversed(texts.items())), queue, dict(reversed(labels.items())), "statins", ScreeningDeciders()
        )
        assert reversed_state is not None
        assert reversed_state.order == ranking.order


def test_a_ranking_does_not_depend_on_the_ranking_before_it() -> None:
    documents, labels = _documents(60)
    texts = {str(pmid): " ".join(words) for pmid, words in enumerate(documents, 1)}
    queue = list(texts)[30:]

    def order(decided: int) -> list[str]:
        known = {str(pmid): labels[pmid - 1] for pmid in range(1, decided + 1)}
        ranking = rank_screening(texts, [p for p in texts if p not in known], known, "", ScreeningDeciders())
        assert ranking is not None
        return ranking.order

    first = order(30)
    order(45)  # the same records with more decisions, then other records
    rank_screening({"1": "a b", "2": "c d", "3": "a b"}, ["3"], {"1": 1, "2": 0}, "", ScreeningDeciders())
    assert order(30) == first
    assert sorted(first) == sorted(queue)


@pytest.mark.parametrize(
    ("text", "tokens"),
    [
        ("IL-6/TNF-α, p<0.05", ["il", "tnf", "05"]),
        ("naïve T‐cells\tCOVID\n19", ["na", "ve", "cells", "covid", "19"]),
        ("İstanbul \ud800 K", ["stanbul"]),
        ("", []),
    ],
)
def test_only_ascii_letters_and_digits_form_words(text: str, tokens: list[str]) -> None:
    assert tokenize(text) == tokens
