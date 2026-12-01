"""Build the systems under test from the local corpus (``data/``), with a local vector cache."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from inforce.eval.run import EdgeSource
from inforce.eval.score import EdgeKey
from inforce.eval.systems import ChunkSystem, RulesSystem, VectorCache, build_chunks
from inforce.graph.build import BASELINE_DATE, Inputs, lineage_base
from inforce.graph.derive import effective_dates
from inforce.graph.instructions import Action
from inforce.graph.materialize import EDGE_TYPES, materialize
from inforce.ingest.store import Catalog
from inforce.retrieval.corpus import Corpus
from inforce.retrieval.embed import Embedder, embedding_id, encode
from inforce.retrieval.search import Retriever
from inforce.tools.read import FrDocument, ReadContext

CACHE = Path("eval_cache")  # under the data dir: git-ignored, like the rest of the corpus


def chunk_systems(data_dir: Path, embedder: Embedder) -> list[ChunkSystem]:
    chunks = build_chunks(data_dir)
    cache = VectorCache(data_dir / CACHE / f"{embedder.model.replace('/', '--')}.npz", embedder)
    matrix = cache.matrix([c.text for c in chunks])
    return [
        ChunkSystem("B0", chunks, matrix, embedder),
        ChunkSystem("B1", chunks, matrix, embedder, publication_filter=True),
        ChunkSystem("B2", chunks, matrix, embedder, latest_only=True),
    ]


def read_context(data_dir: Path, embedder: Embedder, inputs: Inputs) -> ReadContext:
    """The read tools over the whole local corpus, derived as ``inforce graph`` does."""
    rows = materialize(
        inputs.baselines, inputs.edges, inputs.delays, inputs.documents,
        baseline_date=BASELINE_DATE, lineage_base=lineage_base,
    )  # fmt: skip
    corpus = Corpus.from_rows(rows.clauses, rows.section_versions)
    texts = Retriever(corpus).inputs()
    cache = VectorCache(data_dir / CACHE / f"{embedder.model.replace('/', '--')}.npz", embedder)
    matrix = cache.matrix(texts)
    vectors = {
        embedding_id(embedder.model, t): encode(v) for t, v in zip(texts, matrix, strict=True)
    }
    titles = {str(r["_id"]): str(r.get("title") or "") for r in Catalog(data_dir).documents}
    documents = [
        FrDocument(d.doc_id, titles.get(d.doc_id, ""), d.citation, d.kind, d.published,
                   d.first_page, d.last_page)
        for d in inputs.documents.values()
    ]  # fmt: skip
    return ReadContext(
        corpus=corpus, retriever=Retriever(corpus, embedder, vectors), documents=documents,
        edges=rows.edges, known_at=date.today(),
    )  # fmt: skip


def rules_system(data_dir: Path, embedder: Embedder, inputs: Inputs) -> RulesSystem:
    return RulesSystem(read_context(data_dir, embedder, inputs))


def rule_edges(inputs: Inputs) -> EdgeSource:
    """R's answer to a change task: the edges the derivation takes from the document, with its
    effective date as known on ``known_at``."""

    def edges(document: str, known_at: date) -> set[EdgeKey]:
        effective = effective_dates(inputs.edges, inputs.delays, known_at)
        found: set[EdgeKey] = set()
        for edge in inputs.edges:
            if edge.doc_id != document or edge.recorded_at > known_at:
                continue
            when = effective.get(document)
            if when is None:
                continue
            kind = EDGE_TYPES[edge.op.action].value
            if edge.op.action is Action.REDESIGNATE:
                for source, target in edge.op.pairs:
                    found.add((kind, edge.op.section, source, target, when))
                continue
            path = edge.op.target or None
            if path is not None and path.startswith("*"):
                path = None  # a search target (heading, introductory text, a table): the section
            found.add((kind, edge.op.section, path, None, when))
        return found

    return edges
