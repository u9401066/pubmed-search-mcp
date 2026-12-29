"""Logistic regression on sparse text rows with the standard library only.

The problem is small (at most a few thousand records of about 150 terms) and
convex, so it has one solution; what matters is how few passes over the terms
reach it and how cheap a pass is. Two choices make this as fast as compiled
array code here:

- **Work per record, not per term.** The weights of an L2-regularized model
  are a combination of the training rows, one number per record. Newton's
  method on those numbers with conjugate gradients, preconditioned by each
  record's own curvature, needs about 5 to 25 passes on titles and abstracts;
  gradient descent on the weights needed hundreds.
- **Let C loops touch the terms.** A pass multiplies by ``X Xᵀ``.
  :class:`_RowProducts` lays the matrix out so that every pass is
  ``itemgetter``, ``sum`` and ``map`` over prepared positions.

The result depends only on the rows and labels, never on hash order or on an
earlier fit.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass
from functools import cached_property
from itertools import accumulate, repeat
from operator import add, itemgetter, mul
from typing import TYPE_CHECKING, TypeAlias

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

#: Weight of each column (position 0 is the padding column) and the intercept.
LogisticModel: TypeAlias = "tuple[list[float], float]"

#: A fit is done when the errors of the optimality condition, summed over the
#: records, are at most this. Rows have length 1, so no weight is then pulled
#: harder than this either, and scores are off by an amount of that order at most.
TOLERANCE = 3e-5
#: A Newton step is solved to this fraction of its starting error.
_STEP_ACCURACY = 0.1
#: A step that would raise the loss is solved again to this fraction: a rough
#: one may point uphill where one record weighs as much as all others together.
_EXACT_STEP = 1e-6
_MAX_NEWTON_STEPS = 50
_MAX_CONJUGATE_STEPS = 50
#: Typical similarity of two records of the smaller class; only sets the starting point.
_CLASS_SIMILARITY = 0.05
#: Columns in fewer rows than this are summed side by side instead of one by one.
_FEW_ROWS = 8


@dataclass(frozen=True)
class SparseRows:
    """L2-normalized sparse rows whose entries are a column value times a repeat factor.

    ``once`` holds, per row, the columns with factor 1, after two entries of
    the padding column 0 (value 0), so that an ``itemgetter`` over a row always
    returns a tuple. ``repeated`` holds, per row, the variants of columns with
    another factor: variant ``v`` is column ``variant_columns[v]`` times
    ``variant_factors[v]``.
    """

    once: list[list[int]]
    repeated: list[list[int]]
    scales: list[float]
    values: list[float]
    variant_columns: list[int]
    variant_factors: list[float]

    @property
    def n_features(self) -> int:
        return len(self.values) - 1

    def take(self, rows: Iterable[int]) -> SparseRows:
        chosen = list(rows)
        return SparseRows(
            [self.once[row] for row in chosen],
            [self.repeated[row] for row in chosen],
            [self.scales[row] for row in chosen],
            self.values,
            self.variant_columns,
            self.variant_factors,
        )

    def combine(self, coefficients: Sequence[float]) -> list[float]:
        """Xᵀ v: the column weights of a combination of rows."""
        weights = [0.0] * len(self.values)
        columns, sums = self.products.columns(coefficients)
        for column, total in zip(columns, sums, strict=True):
            weights[column] = total * self.values[column]
        return weights

    def dot(self, weights: Sequence[float]) -> list[float]:
        """X w."""
        once = list(map(mul, weights, self.values))
        repeated = [once[c] * f for c, f in zip(self.variant_columns, self.variant_factors, strict=True)].__getitem__
        return [
            scale * (sum(itemgetter(*row)(once)) + sum(map(repeated, more)))
            for row, more, scale in zip(self.once, self.repeated, self.scales, strict=True)
        ]

    @cached_property
    def products(self) -> _RowProducts:
        """The prepared ``X Xᵀ``; several fits on the same rows share it."""
        return _RowProducts(self)


def _reader(positions: Sequence[int]) -> Callable[[Sequence[float]], tuple[float, ...]]:
    """Reads several positions of a list in one C call."""
    if len(positions) == 1:
        only = positions[0]
        return lambda values: (values[only],)
    return itemgetter(*positions)


class _RowProducts:
    """Multiplies by ``X Xᵀ`` without a Python loop over the terms.

    Columns are renumbered by how many rows use them, so the many columns with
    only a few rows are added side by side, one ``map`` per size. A term with
    a repeat factor reads from a scaled copy of its row (``row_copies``) on the
    way in and of its column (``column_copies``) on the way out.
    """

    def __init__(self, rows: SparseRows) -> None:
        columns = rows.variant_columns
        sizes = [0] * len(rows.values)
        for once in rows.once:
            for column in once:
                sizes[column] += 1
        for repeated in rows.repeated:
            for variant in repeated:
                sizes[columns[variant]] += 1
        sizes[0] = 0
        order = sorted((column for column, size in enumerate(sizes) if size), key=sizes.__getitem__)
        place = [0] * len(sizes)
        for position, column in enumerate(order, 1):
            place[column] = position
        order_sizes = [0, *(sizes[column] for column in order)]
        # Rows of each column, one column after the other; `ends` moves as they fill.
        starts = [0, *accumulate(order_sizes)]
        ends = starts[:-1]
        users = [0] * starts[-1]
        n_rows = len(rows.once)
        factors = rows.variant_factors
        copied_columns = list(map(place.__getitem__, rows.variant_columns))
        first_copy = len(order) + 1 + 2  # after the columns and two padding copies
        copied_rows, row_factors = [0, 0], [0.0, 0.0]
        readers = []
        for row, (once, repeated) in enumerate(zip(rows.once, rows.repeated, strict=True)):
            used = list(filter(None, map(place.__getitem__, once)))
            for column in used:
                end = ends[column]
                users[end] = row
                ends[column] = end + 1
            copies: dict[float, int] = {}
            for variant in repeated:
                factor = factors[variant]
                if factor not in copies:
                    copies[factor] = n_rows + len(copied_rows)
                    copied_rows.append(row)
                    row_factors.append(factor)
                column = copied_columns[variant]
                end = ends[column]
                users[end] = copies[factor]
                ends[column] = end + 1
            readers.append(_reader([0, 0, *used, *map(add, repeated, repeat(first_copy))]))
        self._row_copies = itemgetter(*copied_rows), row_factors
        self._column_copies = itemgetter(0, 0, *copied_columns), [0.0, 0.0, *factors]
        self._order = order
        self._rows = readers
        self._scales = rows.scales
        self._squares = [0.0, *(rows.values[column] ** 2 for column in order)]
        self._few: list[list[Callable[[Sequence[float]], tuple[float, ...]]]] = []
        first = 1
        while first <= len(order) and order_sizes[first] < _FEW_ROWS:
            size = order_sizes[first]
            after = bisect_right(order_sizes, size, first)
            block = users[starts[first] : starts[after]]
            self._few.append([_reader(block[offset::size]) for offset in range(size)])
            first = after
        self._many = [
            itemgetter(*users[start:end]) for start, end in zip(starts[first:], starts[first + 1 :], strict=False)
        ]

    def _column_sums(self, vector: Sequence[float]) -> list[float]:
        read, factors = self._row_copies
        rows = list(map(mul, vector, self._scales))
        rows += map(mul, read(rows), factors)
        sums = [0.0]
        for first, *others in self._few:
            total: Iterable[float] = first(rows)
            for reader in others:
                total = map(add, total, reader(rows))
            sums += total
        sums += [sum(reader(rows)) for reader in self._many]
        return sums

    def columns(self, vector: Sequence[float]) -> tuple[list[int], list[float]]:
        """The columns these rows use and, for each, its rows' share of *vector* summed."""
        return self._order, self._column_sums(vector)[1:]

    def __call__(self, vector: Sequence[float]) -> list[float]:
        columns = list(map(mul, self._column_sums(vector), self._squares))
        read, factors = self._column_copies
        columns += map(mul, read(columns), factors)
        return list(map(mul, [sum(reader(columns)) for reader in self._rows], self._scales))


def _dot(left: Iterable[float], right: Iterable[float]) -> float:
    return float(sum(map(mul, left, right)))


def _along(start: Iterable[float], step: float, direction: Iterable[float]) -> list[float]:
    return list(map(add, start, map(mul, direction, repeat(step))))


def _sigmoid(value: float) -> float:
    if value >= 0:
        return 1.0 / (1.0 + math.exp(-value))
    odds = math.exp(value)
    return odds / (1.0 + odds)


def _log_loss(margin: float) -> float:
    """log(1 + exp(-margin)) without overflow."""
    return math.log1p(math.exp(-margin)) if margin > 0 else math.log1p(math.exp(margin)) - margin


def _starting_margin(positive_cost: float, negative_cost: float, smaller_class: int) -> float:
    """The margin records would have if each class shared only an average similarity.

    Solves ``2 m = s sigmoid(-m)``: by symmetry of the balanced classes both
    margins are equal then. Any start gives the same solution; this one is
    close enough to save a few Newton steps.
    """
    strength = (positive_cost + negative_cost) * (1 + _CLASS_SIMILARITY * (smaller_class - 1))
    margin = 0.0
    for _ in range(30):
        share = _sigmoid(-margin)
        margin -= (2 * margin - strength * share) / (2 + strength * share * (1 - share))
    return margin


def _newton_step(
    products: _RowProducts, curvatures: list[float], target: list[float], accuracy: float
) -> tuple[list[float], list[float], float]:
    """Solves ``(D⁻¹ + X Xᵀ) step + intercept = target`` with ``sum(step) = 0``.

    Conjugate gradients on steps that sum to zero, until the error is
    *accuracy* of what it was. The preconditioner treats records as
    if they shared no term, which leaves little to correct because most records
    pull weakly on the model. Returns the step, its image under ``X Xᵀ`` and
    the intercept.
    """
    stiffness = [1.0 / curvature for curvature in curvatures]
    damping = [curvature / (1.0 + curvature) for curvature in curvatures]
    damping_sum = sum(damping)

    def precondition(vector: list[float]) -> tuple[list[float], float]:
        damped = list(map(mul, damping, vector))
        mean = sum(damped) / damping_sum
        return _along(damped, -mean, damping), mean

    step, image = [0.0] * len(target), [0.0] * len(target)
    residual = target
    direction, intercept = precondition(residual)
    error = _dot(residual, direction)
    goal = accuracy**2 * error
    for _ in range(_MAX_CONJUGATE_STEPS):
        direction_image = products(direction)
        curved = list(map(add, map(mul, direction, stiffness), direction_image))
        length = error / _dot(direction, curved)
        step = _along(step, length, direction)
        image = _along(image, length, direction_image)
        residual = _along(residual, -length, curved)
        corrected, intercept = precondition(residual)
        previous, error = error, _dot(residual, corrected)
        if error <= goal:
            break
        direction = _along(corrected, error / previous, direction)
    return step, image, intercept


def fit_logistic(rows: SparseRows, labels: Sequence[int], *, c: float = 1.0) -> LogisticModel:
    """L2-regularized logistic regression with balanced class weights.

    Minimizes ``||w||^2 / 2`` plus ``c`` times the class-weighted log loss (the
    scikit-learn objective); the intercept is not regularized. The solution is
    unique. It is where ``pull = cost (label - probability)`` for every record,
    with ``w = Xᵀ pull``; the fit stops within :data:`TOLERANCE` of that.
    """
    n = len(labels)
    positives = sum(1 for label in labels if label)
    if positives in (0, n):
        msg = "logistic regression needs both classes"
        raise ValueError(msg)
    positive_cost, negative_cost = c * n / (2 * positives), c * n / (2 * (n - positives))
    costs = [positive_cost if label else negative_cost for label in labels]
    signs = [1.0 if label else -1.0 for label in labels]
    products = rows.products

    def loss(pull: list[float], image: list[float], intercept: float) -> float:
        losses = (cost * _log_loss(sign * (z + intercept)) for cost, sign, z in zip(costs, signs, image, strict=True))
        return 0.5 * _dot(pull, image) + sum(losses)

    start = _starting_margin(positive_cost, negative_cost, min(positives, n - positives))
    pull, image, intercept = [0.0] * n, [0.0] * n, 0.0
    margins = [start * sign for sign in signs]
    current = math.inf
    for iteration in range(_MAX_NEWTON_STEPS):
        gaps, curvatures = [], []
        for z, cost, label, own in zip(margins, costs, labels, pull, strict=True):
            probability = _sigmoid(z)
            gaps.append((cost if label else 0.0) - cost * probability - own)
            curvatures.append(cost * probability * (1.0 - probability) + 1e-10)
        if iteration and sum(map(abs, gaps)) <= TOLERANCE:
            break
        target = [gap / curvature for gap, curvature in zip(gaps, curvatures, strict=True)]
        if not iteration:
            # The starting margins belong to no weights yet: the first step replaces them.
            target = list(map(add, target, margins))
        length, accuracy = 1.0, _STEP_ACCURACY
        step, step_image, step_intercept = _newton_step(products, curvatures, target, accuracy)
        while True:
            new_pull = _along(pull, length, step)
            new_image = _along(image, length, step_image)
            new_loss = loss(new_pull, new_image, intercept + length * step_intercept)
            if new_loss <= current + 1e-9 * abs(new_loss) or length < 1e-6:
                break
            if accuracy > _EXACT_STEP:
                # Shortening a step that points uphill would not help.
                accuracy = _EXACT_STEP
                step, step_image, step_intercept = _newton_step(products, curvatures, target, accuracy)
            else:
                length /= 2
        pull, image, intercept, current = new_pull, new_image, intercept + length * step_intercept, new_loss
        margins = [z + intercept for z in image]
    return rows.combine(pull), intercept


def logistic_margins(rows: SparseRows, model: LogisticModel) -> list[float]:
    """Log-odds of each row; the order of the probabilities without their rounding near 0 and 1."""
    weights, intercept = model
    return [value + intercept for value in rows.dot(weights)]


def predict_logistic(rows: SparseRows, model: LogisticModel) -> list[float]:
    """Probability of the positive class for each row."""
    return list(map(_sigmoid, logistic_margins(rows, model)))


__all__ = [
    "TOLERANCE",
    "LogisticModel",
    "SparseRows",
    "fit_logistic",
    "logistic_margins",
    "predict_logistic",
]
