"""Build the read tools' context from a store: derived rows, vectors, documents and edges."""

from __future__ import annotations

from datetime import date

from inforce.retrieval.corpus import Corpus
from inforce.retrieval.embed import Embedder
from inforce.retrieval.search import Retriever
from inforce.store.base import Store
from inforce.store.schema import (
    DERIVED_CLAUSES,
    DOCUMENTS,
    EDGES,
    EMBEDDINGS,
    SECTION_VERSIONS,
)
from inforce.tools.read import FrDocument, ReadContext


def load_context(store: Store, embedder: Embedder | None, known_at: date) -> ReadContext:
    """Everything the read tools need, in memory. Clauses without a stored vector (run
    ``inforce embed``) are still found by BM25."""
    corpus = Corpus.from_rows(store.find(DERIVED_CLAUSES, {}), store.find(SECTION_VERSIONS, {}))
    vectors: dict[str, str] = {}
    if embedder is not None:
        vectors = {
            row["_id"]: row["vector"] for row in store.find(EMBEDDINGS, {"model": embedder.model})
        }
    documents = []
    for row in store.find(DOCUMENTS, {"source_kind": "fr_document"}):
        fr = row.get("fr") or {}
        if not row.get("published_on"):
            continue
        documents.append(FrDocument(
            doc_id=row["_id"], title=row.get("title") or "", citation=row.get("citation"),
            kind=row["kind"], published_on=date.fromisoformat(row["published_on"]),
            first_page=fr.get("first_page"), last_page=fr.get("last_page"),
        ))  # fmt: skip
    return ReadContext(
        corpus=corpus, retriever=Retriever(corpus, embedder, vectors), documents=documents,
        edges=store.find(EDGES, {}), known_at=known_at,
    )  # fmt: skip
