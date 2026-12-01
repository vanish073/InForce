"""Maximum-weight bipartite matching: the Hungarian method with potentials, vectorised in NumPy.

``scipy.optimize.linear_sum_assignment`` does the same, but importing it costs the serving
process about 48 MB of its 512 (ADR-015), for one function. This is the textbook O(n²·m)
shortest-augmenting-path algorithm (Kuhn-Munkres with potentials); the tests check it against
SciPy and against brute force.
"""

from __future__ import annotations

import numpy as np
import numpy.typing as npt

type Weights = npt.NDArray[np.float64]


def maximum_assignment(weights: Weights) -> list[tuple[int, int]]:
    """Pairs ``(row, column)`` maximising the total weight; every row of the smaller side is
    assigned. Ties are broken deterministically (the same input gives the same pairs)."""
    weights = np.asarray(weights, dtype=np.float64)
    if weights.ndim != 2:
        raise ValueError("weights must be a matrix")
    if weights.size == 0:
        return []
    if not np.isfinite(weights).all():
        raise ValueError("weights must be finite")
    transposed = weights.shape[0] > weights.shape[1]
    cost = -(weights.T if transposed else weights)  # minimise cost, rows ≤ columns
    rows, cols = cost.shape
    u = np.zeros(rows + 1)
    v = np.zeros(cols + 1)
    owner = np.zeros(cols + 1, dtype=np.int64)  # owner[j]: the row (1-based) holding column j
    way = np.zeros(cols + 1, dtype=np.int64)
    for row in range(1, rows + 1):
        owner[0] = row
        column = 0
        best = np.full(cols + 1, np.inf)
        used = np.zeros(cols + 1, dtype=np.bool_)
        while True:
            used[column] = True
            current = owner[column]
            free = ~used[1:]
            reduced = cost[current - 1] - u[current] - v[1:]
            better = free & (reduced < best[1:])
            best[1:][better] = reduced[better]
            way[1:][better] = column
            candidates = np.where(free, best[1:], np.inf)
            nxt = int(np.argmin(candidates)) + 1
            delta = candidates[nxt - 1]
            u[owner[used]] += delta
            v[used] -= delta
            best[~used] -= delta
            column = nxt
            if owner[column] == 0:
                break
        while column != 0:  # augment along the path
            previous = way[column]
            owner[column] = owner[previous]
            column = previous
    pairs = [(int(owner[j]) - 1, j - 1) for j in range(1, cols + 1) if owner[j] != 0]
    if transposed:
        pairs = [(c, r) for r, c in pairs]
    return sorted(pairs)
