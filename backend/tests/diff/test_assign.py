"""The Hungarian method against SciPy and against brute force."""

from __future__ import annotations

from itertools import permutations

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.extra.numpy import arrays
from scipy.optimize import linear_sum_assignment

from inforce.diff.assign import maximum_assignment


def total(weights: np.ndarray, pairs: list[tuple[int, int]]) -> float:
    return float(sum(weights[r, c] for r, c in pairs))


matrices = st.tuples(st.integers(1, 9), st.integers(1, 9)).flatmap(
    lambda shape: arrays(np.float64, shape, elements=st.floats(0, 1, width=32))
)


@settings(max_examples=500, deadline=None, derandomize=True)
@given(matrices)
def test_matches_scipy_on_random_matrices(weights: np.ndarray) -> None:
    pairs = maximum_assignment(weights)
    rows, cols = linear_sum_assignment(weights, maximize=True)
    assert total(weights, pairs) == pytest.approx(float(weights[rows, cols].sum()), abs=1e-9)
    assert len(pairs) == min(weights.shape)
    assert len({r for r, _ in pairs}) == len({c for _, c in pairs}) == len(pairs)


@settings(max_examples=200, deadline=None, derandomize=True)
@given(
    st.integers(1, 5).flatmap(
        lambda n: arrays(np.float64, (n, n), elements=st.floats(0, 1, width=32))
    )
)
def test_matches_brute_force(weights: np.ndarray) -> None:
    n = weights.shape[0]
    best = max(sum(weights[i, p[i]] for i in range(n)) for p in permutations(range(n)))
    assert total(weights, maximum_assignment(weights)) == pytest.approx(best, abs=1e-9)


def test_large_and_deterministic() -> None:
    weights = np.random.default_rng(3).random((300, 250))
    pairs = maximum_assignment(weights)
    rows, cols = linear_sum_assignment(weights, maximize=True)
    assert total(weights, pairs) == pytest.approx(float(weights[rows, cols].sum()))
    assert maximum_assignment(weights) == pairs
    assert maximum_assignment(np.zeros((0, 3))) == []
    with pytest.raises(ValueError, match="finite"):
        maximum_assignment(np.array([[np.inf]]))
