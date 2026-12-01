"""BM25 (k1 = 1.2, b = 0.75) that scores only inside a mask (DESIGN §9).

Document frequencies and the average length are computed over the masked set, so a document
outside the mask (not in force, or not yet known) has no influence on the ranking at all.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence

import numpy as np
import numpy.typing as npt

K1 = 1.2
B = 0.75

type Mask = npt.NDArray[np.bool_]
type Scores = npt.NDArray[np.float64]


class BM25Index:
    def __init__(self, documents: Sequence[Sequence[str]]) -> None:
        self.size = len(documents)
        self.lengths = np.array([len(d) for d in documents], dtype=np.float64)
        postings: dict[str, tuple[list[int], list[int]]] = {}
        for index, document in enumerate(documents):
            for term, count in Counter(document).items():
                rows, counts = postings.setdefault(term, ([], []))
                rows.append(index)
                counts.append(count)
        self.postings = {
            term: (np.array(rows, dtype=np.int64), np.array(counts, dtype=np.float64))
            for term, (rows, counts) in postings.items()
        }

    def scores(self, query: Sequence[str], mask: Mask) -> Scores:
        """BM25 score of every document; 0 outside the mask and for documents with no term."""
        result = np.zeros(self.size, dtype=np.float64)
        n = int(mask.sum())
        if n == 0:
            return result
        average = float(self.lengths[mask].mean()) or 1.0
        for term in dict.fromkeys(query):  # each distinct term once, in query order
            posting = self.postings.get(term)
            if posting is None:
                continue
            rows, counts = posting
            inside = mask[rows]
            rows, counts = rows[inside], counts[inside]
            df = len(rows)
            if df == 0:
                continue
            idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
            norm = counts + K1 * (1 - B + B * self.lengths[rows] / average)
            result[rows] += idf * counts * (K1 + 1) / norm
        return result
