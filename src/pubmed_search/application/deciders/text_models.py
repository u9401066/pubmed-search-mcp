"""Small local text models for decision points: BM25, TF-IDF and logistic regression.

Why local. The decision-model report (docs/reports/decision_model_difference_2026-12-09.md)
found that a TF-IDF logistic regression retrained on the screener's own
decisions ranked CLEF TAR records twice as well as a zero-shot model, and that
BM25 against the review question matched the zero-shot model. Both need no
service, no download and no GPU, so they can run inside every MCP process.
The regression itself is in ``logistic.py``.

The models are deterministic: the same records and labels give the same
scores, which keeps a ranked screening queue reproducible.
"""

from __future__ import annotations

import itertools
import math
from collections import Counter, defaultdict
from functools import partial
from operator import getitem, itemgetter
from typing import TYPE_CHECKING

from pubmed_search.application.deciders.logistic import (
    SparseRows,
    fit_logistic,
    logistic_margins,
    predict_logistic,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

#: Every byte that is not a lower-case letter or a digit becomes a space.
_WORD_BYTES = bytes(byte if chr(byte) in "abcdefghijklmnopqrstuvwxyz0123456789" else 32 for byte in range(256))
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
    words = text.lower().encode("ascii", "replace").translate(_WORD_BYTES).decode("ascii").split()
    return [word for word in words if len(word) > 1 and word not in STOP_WORDS]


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


#: A term and its count in a document are kept as ``count << _TERM_BITS | term``:
#: a million small tuples would keep the garbage collector busy.
_TERM_BITS = 40
_TERM_MASK = (1 << _TERM_BITS) - 1


def tfidf_matrix(documents: Sequence[Sequence[str]], *, min_df: int = 2) -> SparseRows:
    """Unigram+bigram TF-IDF rows (sublinear tf, smoothed idf, L2-normalized).

    Terms in fewer than ``min_df`` documents are dropped: a word seen once
    cannot generalize from one record to another. Terms are numbered as they
    appear, so nothing here depends on hash order.
    """
    once, repeated, n_terms = _numbered_terms(documents)
    df = [0] * (n_terms + 1)
    for row in once:
        for term in row:
            df[term] += 1
    for row in repeated:
        for counted in row:
            df[counted & _TERM_MASK] += 1
    total = len(documents)
    # Column 0 is padding (see SparseRows); terms below min_df land there.
    column_of = [0] * len(df)
    values = [0.0]
    for term, n in enumerate(df):
        if n >= max(min_df, 1):
            column_of[term] = len(values)
            values.append(math.log((1 + total) / (1 + n)) + 1)
    variant_of: dict[int, int] = {}
    variant_columns: list[int] = []
    variant_factors: list[float] = []
    for number, row in enumerate(repeated):
        kept = [counted for counted in row if column_of[counted & _TERM_MASK]]
        for counted in kept:
            if counted not in variant_of:
                variant_of[counted] = len(variant_columns)
                variant_columns.append(column_of[counted & _TERM_MASK])
                variant_factors.append(1 + math.log(counted >> _TERM_BITS))
        repeated[number] = list(map(variant_of.__getitem__, kept))
    squares = [value * value for value in values]
    variant_squares = [
        squares[column] * factor * factor for column, factor in zip(variant_columns, variant_factors, strict=True)
    ]
    scales = []
    for number, row in enumerate(once):
        once[number] = columns = [0, 0, *filter(None, map(column_of.__getitem__, row))]
        norm = sum(itemgetter(*columns)(squares)) + sum(map(variant_squares.__getitem__, repeated[number]))
        scales.append(1 / math.sqrt(norm) if norm else 0.0)
    return SparseRows(once, repeated, scales, values, variant_columns, variant_factors)


def _numbered_terms(documents: Sequence[Sequence[str]]) -> tuple[list[list[int]], list[list[int]], int]:
    """Per document, the terms it holds once and those it repeats (with their count); and how many terms exist.

    Terms are numbered from 1. Bigrams are looked up by first word, because many
    small tables are read faster than one huge one.
    """
    next_term = itertools.count(1).__next__
    words: defaultdict[str, int] = defaultdict(next_term)
    bigrams: defaultdict[int, defaultdict[int, int]] = defaultdict(partial(defaultdict, next_term))
    once: list[list[int]] = []
    repeated: list[list[int]] = []
    for document in documents:
        terms = list(map(words.__getitem__, document))
        terms += list(map(getitem, map(bigrams.__getitem__, terms), terms[1:]))
        counts = Counter(terms)
        several = [n << _TERM_BITS | term for term, n in counts.items() if n > 1]
        for counted in several:
            del counts[counted & _TERM_MASK]
        once.append(list(counts))
        repeated.append(several)
    return once, repeated, next_term() - 1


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
    "logistic_margins",
    "mean_rank",
    "predict_logistic",
    "ranks",
    "tfidf_matrix",
    "tokenize",
]
