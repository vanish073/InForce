"""Search: the mask first, then BM25 and exact vectors inside it, fused by RRF (DESIGN §9).

A **match** is a clause version with a BM25 score above zero (it shares a query term) or a
vector similarity at least the embedder's ``min_similarity``. When nothing in force matches, the
diagnostics say whether anything matches outside the window (known at ``known_at``, but not in
force on ``as_of``): that is ``NO_MATCH_IN_FORCE``, with the ids of what stands in those clauses'
place on ``as_of``; otherwise it is ``NO_MATCH``. Text outside the window is never returned.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

import numpy as np

from inforce.domain.timeline import ValidityStatus
from inforce.retrieval.bm25 import BM25Index
from inforce.retrieval.corpus import Corpus, Mask
from inforce.retrieval.embed import Embedder, clause_input, decode, embedding_id
from inforce.retrieval.fusion import rrf
from inforce.retrieval.tokenize import tokens
from inforce.retrieval.vectors import ExactVectorIndex

DEPTH = 50  # candidates each ranker passes to the fusion
NO_MATCH = "NO_MATCH"
NO_MATCH_IN_FORCE = "NO_MATCH_IN_FORCE"


@dataclass(frozen=True, slots=True)
class Hit:
    row: int
    score: float
    bm25: float | None  # None: not ranked by BM25
    similarity: float | None  # None: not ranked by vectors
    ranks: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class OutsideMatch:
    clause_id: str
    status: str  # not_yet_effective | no_longer_in_force | never_in_force
    successors: tuple[str, ...]  # ids in force on as_of, of the same lineage


@dataclass(slots=True)
class Results:
    hits: list[Hit]
    in_force: int  # clause versions inside the mask
    matches_outside: int  # matches known at known_at but not in force on as_of
    outside: list[OutsideMatch] = field(default_factory=list)  # the best few, ids only
    code: str | None = None  # NO_MATCH | NO_MATCH_IN_FORCE when there are no hits


class Retriever:
    def __init__(
        self,
        corpus: Corpus,
        embedder: Embedder | None = None,
        vectors: Mapping[str, str] | None = None,
    ) -> None:
        """``vectors`` maps an embedding id (``embedding_id(model, input)``) to its stored vector;
        clauses without one are found by BM25 only."""
        self.corpus = corpus
        self.embedder = embedder
        self.bm25 = BM25Index([tokens(self.input(c.id)) for c in corpus.clauses])
        # A clause with no text of its own (an image, an empty paragraph that only holds
        # subparagraphs) is never a hit: its citation alone would match every query about it.
        self.searchable = np.array([bool(c.text.strip()) for c in corpus.clauses], dtype=np.bool_)
        self.vector_index: ExactVectorIndex | None = None
        self.missing_vectors = 0
        if embedder is not None:
            matrix = np.zeros((len(corpus.clauses), embedder.dimensions), dtype=np.float32)
            present = np.zeros(len(corpus.clauses), dtype=np.bool_)
            for row, clause in enumerate(corpus.clauses):
                stored = (vectors or {}).get(embedding_id(embedder.model, self.input(clause.id)))
                if stored is not None:
                    matrix[row] = decode(stored, embedder.dimensions)
                    present[row] = True
            self.vector_index = ExactVectorIndex(matrix, present)
            self.missing_vectors = int((~present).sum())

    def input(self, clause_id: str) -> str:
        clause = self.corpus.clauses[self.corpus.position[clause_id]]
        return clause_input(clause.section, clause.path, clause.heading, clause.text)

    def inputs(self) -> list[str]:
        return [self.input(c.id) for c in self.corpus.clauses]

    def _matches(
        self, query: Sequence[str], vector: np.ndarray | None, mask: Mask
    ) -> tuple[list[int], list[int], np.ndarray, np.ndarray]:
        """Rows matching lexically and by vector inside ``mask``, each ranked best first."""
        lexical = self.bm25.scores(query, mask)
        lexical_rows = [int(r) for r in np.flatnonzero(lexical > 0)]
        lexical_rows.sort(key=lambda r: (-lexical[r], r))
        similarity = np.full(len(self.corpus.clauses), -np.inf)
        vector_rows: list[int] = []
        if vector is not None and self.vector_index is not None and self.embedder is not None:
            similarity = self.vector_index.scores(vector, mask)
            vector_rows = [
                int(r) for r in np.flatnonzero(similarity >= self.embedder.min_similarity)
            ]
            vector_rows.sort(key=lambda r: (-similarity[r], r))
        return lexical_rows, vector_rows, lexical, similarity

    def search(
        self,
        query: str,
        *,
        as_of: date,
        known_at: date,
        k: int = 10,
        sections: Iterable[str] | None = None,
    ) -> Results:
        scope = self.corpus.in_sections(sections) & self.searchable
        mask = self.corpus.mask(as_of, known_at) & scope
        terms = tokens(query)
        vector = self.embedder.embed_query(query) if self.embedder is not None else None
        lexical_rows, vector_rows, lexical, similarity = self._matches(terms, vector, mask)
        fused = rrf({"bm25": lexical_rows[:DEPTH], "vector": vector_rows[:DEPTH]})[:k]
        hits = [
            Hit(
                row=item.key,
                score=item.score,
                bm25=float(lexical[item.key]) if "bm25" in item.ranks else None,
                similarity=float(similarity[item.key]) if "vector" in item.ranks else None,
                ranks=dict(item.ranks),
            )
            for item in fused
        ]
        outside_mask = self.corpus.known(known_at) & ~mask & scope
        out_lexical, out_vector, _, _ = self._matches(terms, vector, outside_mask)
        outside_rows = list(dict.fromkeys([*out_lexical, *out_vector]))
        results = Results(hits, int(mask.sum()), len(outside_rows))
        for row in [
            r.key for r in rrf({"bm25": out_lexical[:DEPTH], "vector": out_vector[:DEPTH]})
        ][:5]:
            clause = self.corpus.clauses[row]
            status = clause.status(as_of, known_at)
            results.outside.append(OutsideMatch(
                clause.id, status.value, tuple(self.corpus.successors(clause, as_of, known_at)),
            ))  # fmt: skip
        if not hits:
            results.code = NO_MATCH_IN_FORCE if outside_rows else NO_MATCH
        for hit in hits:  # the guarantee, checked on every call (not an assert: -O drops those)
            if self.corpus.clauses[hit.row].status(as_of, known_at) is not ValidityStatus.IN_FORCE:
                raise AssertionError("search returned a clause outside the as-of window")
        return results
