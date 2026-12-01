"""The exact, masked vector index (ADR-004): a matrix product over the rows inside the mask."""

from __future__ import annotations

from typing import Protocol

import numpy as np
import numpy.typing as npt

type Matrix = npt.NDArray[np.float32]
type Vector = npt.NDArray[np.float32]
type Mask = npt.NDArray[np.bool_]
type Scores = npt.NDArray[np.float64]


class VectorIndex(Protocol):
    def scores(self, query: Vector, mask: Mask) -> Scores: ...


class ExactVectorIndex:
    """Cosine similarity (vectors are unit length) of every row; ``-inf`` outside the mask and for
    rows without a vector (``present`` is False)."""

    def __init__(self, matrix: Matrix, present: Mask) -> None:
        if matrix.ndim != 2 or matrix.shape[0] != present.shape[0]:
            raise ValueError("one row per document, and a presence flag for each")
        self.matrix = np.ascontiguousarray(matrix, dtype=np.float32)
        self.present = present

    def scores(self, query: Vector, mask: Mask) -> Scores:
        result = np.full(self.matrix.shape[0], -np.inf, dtype=np.float64)
        rows = np.flatnonzero(mask & self.present)
        if rows.size:
            result[rows] = self.matrix[rows] @ np.asarray(query, dtype=np.float32)
        return result
