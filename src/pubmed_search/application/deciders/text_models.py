"""Small local text models for decision points: BM25, TF-IDF and logistic regression.

Why local. The decision-model report (docs/reports/decision_model_difference_2026-12-09.md)
found that a TF-IDF logistic regression retrained on the screener's own
decisions ranked CLEF TAR records twice as well as a zero-shot model, and that
BM25 against the review question matched the zero-shot model. Both need no
service, no download and no GPU, so they can run inside every MCP process.

The models are deterministic: the same records and labels give the same
scores, which keeps a ranked screening queue reproducible.
"""

from __future__ import annotations

import itertools
import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Sequence

_TOKEN = re.compile(r"[a-z0-9]+")
# Common English function words; content words in biomedical titles stay.
STOP_WORDS = frozenset(
    """
    a about above after again against all also am an and any are as at be because been before being below
    between both but by can could did do does doing down during each either few for from further had has
    have having he her here hers herself him himself his how however i if in into is it its itself just me
    more most my myself no nor not now of off on once only or other our ours ourselves out over own same
    she should so some such than that the their theirs them themselves then there these they this those
    through to too under until up upon very was we were what when where which while who whom why will
    with within without would you your yours yourself yourselves via vs versus among
    """.split()  # noqa: SIM905 - a word list reads better as text
)


def tokenize(text: str) -> list[str]:
    """Lower-cased alphanumeric tokens without function words or single characters."""
    return [token for token in _TOKEN.findall(text.lower()) if len(token) > 1 and token not in STOP_WORDS]


def bm25_scores(
    documents: Sequence[Sequence[str]], query: Sequence[str], *, k1: float = 1.5, b: float = 0.75
) -> list[float]:
    """Okapi BM25 of each tokenized document against the query terms."""
    if not documents:
        return []
    terms = list(dict.fromkeys(query))
    counts = [Counter(document) for document in documents]
    lengths = [len(document) for document in documents]
    average = (sum(lengths) / len(lengths)) or 1.0
    total = len(documents)
    idf = {}
    for term in terms:
        df = sum(term in count for count in counts)
        idf[term] = math.log(1 + (total - df + 0.5) / (df + 0.5))
    scores = []
    for count, length in zip(counts, lengths, strict=True):
        norm = k1 * (1 - b + b * length / average)
        scores.append(sum(idf[term] * count[term] * (k1 + 1) / (count[term] + norm) for term in terms if term in count))
    return scores


@dataclass(frozen=True)
class SparseRows:
    """Row-compressed sparse matrix (CSR) without a SciPy dependency."""

    data: np.ndarray
    indices: np.ndarray
    indptr: np.ndarray
    n_features: int

    @property
    def n_rows(self) -> int:
        return len(self.indptr) - 1

    def take(self, rows: Sequence[int]) -> SparseRows:
        data, indices, indptr = [], [], [0]
        for row in rows:
            start, end = self.indptr[row], self.indptr[row + 1]
            data.append(self.data[start:end])
            indices.append(self.indices[start:end])
            indptr.append(indptr[-1] + end - start)
        return SparseRows(
            np.concatenate(data) if data else np.zeros(0),
            np.concatenate(indices) if indices else np.zeros(0, dtype=np.int64),
            np.asarray(indptr, dtype=np.int64),
            self.n_features,
        )

    def dot(self, weights: np.ndarray) -> np.ndarray:
        """X @ w."""
        products = self.data * weights[self.indices]
        sums = np.zeros(self.n_rows)
        lengths = np.diff(self.indptr)
        nonempty = lengths > 0
        if products.size:
            sums[nonempty] = np.add.reduceat(products, self.indptr[:-1][nonempty])
        return sums

    def tdot(self, values: np.ndarray) -> np.ndarray:
        """X.T @ v."""
        repeated = np.repeat(values, np.diff(self.indptr))
        return np.bincount(self.indices, weights=self.data * repeated, minlength=self.n_features)


def tfidf_matrix(documents: Sequence[Sequence[str]], *, min_df: int = 2) -> SparseRows:
    """Unigram+bigram TF-IDF rows (sublinear tf, smoothed idf, L2-normalized).

    Terms in fewer than ``min_df`` documents are dropped: a word seen once
    cannot generalize from one record to another.
    """
    grams = [[*document, *(f"{a} {b}" for a, b in itertools.pairwise(document))] for document in documents]
    df: Counter[str] = Counter()
    for gram in grams:
        df.update(set(gram))
    vocabulary = {term: index for index, term in enumerate(sorted(term for term, n in df.items() if n >= min_df))}
    total = len(documents)
    idf = np.zeros(len(vocabulary))
    for term, index in vocabulary.items():
        idf[index] = math.log((1 + total) / (1 + df[term])) + 1
    data: list[float] = []
    indices: list[int] = []
    indptr = [0]
    for gram in grams:
        counts = Counter(term for term in gram if term in vocabulary)
        row = sorted((vocabulary[term], (1 + math.log(n)) * idf[vocabulary[term]]) for term, n in counts.items())
        norm = math.sqrt(sum(value * value for _, value in row)) or 1.0
        indices.extend(index for index, _ in row)
        data.extend(value / norm for _, value in row)
        indptr.append(len(indices))
    return SparseRows(
        np.asarray(data, dtype=float),
        np.asarray(indices, dtype=np.int64),
        np.asarray(indptr, dtype=np.int64),
        len(vocabulary),
    )


def _sigmoid(values: np.ndarray) -> np.ndarray:
    return np.asarray(1.0 / (1.0 + np.exp(-np.clip(values, -35, 35))))


def fit_logistic(
    rows: SparseRows, labels: Sequence[int], *, c: float = 1.0, iterations: int = 300
) -> tuple[np.ndarray, float]:
    """L2-regularized logistic regression with balanced class weights.

    Minimizes the class-weighted mean log loss plus ``||w||^2 / (2 c n)``
    (the scikit-learn objective divided by ``n``) with Nesterov-accelerated
    gradient descent. Rows are L2-normalized, so a fixed step converges.
    """
    y = np.asarray(labels, dtype=float)
    n = len(y)
    positives = float(y.sum())
    if n == 0 or positives in (0.0, float(n)):
        msg = "logistic regression needs both classes"
        raise ValueError(msg)
    sample_weight = np.where(y == 1, n / (2 * positives), n / (2 * (n - positives))) / n
    regularization = 1.0 / (c * n)
    # Weights sum to 1 and rows have unit norm (plus the bias column), so the
    # Hessian's largest eigenvalue is at most 0.25 * 2 + regularization.
    step = 1.0 / (0.5 + regularization)
    weights = np.zeros(rows.n_features)
    bias = 0.0
    previous_weights, previous_bias = weights.copy(), bias
    for iteration in range(1, iterations + 1):
        momentum = (iteration - 1) / (iteration + 2)
        look_weights = weights + momentum * (weights - previous_weights)
        look_bias = bias + momentum * (bias - previous_bias)
        error = (_sigmoid(rows.dot(look_weights) + look_bias) - y) * sample_weight
        gradient = rows.tdot(error) + regularization * look_weights
        previous_weights, previous_bias = weights, bias
        weights = look_weights - step * gradient
        bias = look_bias - step * float(error.sum())
    return weights, bias


def predict_logistic(rows: SparseRows, model: tuple[np.ndarray, float]) -> np.ndarray:
    weights, bias = model
    return _sigmoid(rows.dot(weights) + bias)


def ranks(scores: Sequence[float]) -> list[float]:
    """Rank of each score, 0 = best; ties share their mean rank."""
    order = sorted(range(len(scores)), key=lambda index: -scores[index])
    result = [0.0] * len(scores)
    position = 0
    while position < len(order):
        end = position
        while end + 1 < len(order) and scores[order[end + 1]] == scores[order[position]]:
            end += 1
        for index in order[position : end + 1]:
            result[index] = (position + end) / 2
        position = end + 1
    return result


def mean_rank(*rankings: Sequence[float]) -> list[float]:
    """Fuse several score lists by their mean rank; lower is better."""
    ranked = [ranks(scores) for scores in rankings]
    return [sum(values) / len(values) for values in zip(*ranked, strict=True)]


__all__ = [
    "STOP_WORDS",
    "SparseRows",
    "bm25_scores",
    "fit_logistic",
    "mean_rank",
    "predict_logistic",
    "ranks",
    "tfidf_matrix",
    "tokenize",
]
