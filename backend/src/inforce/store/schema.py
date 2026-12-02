"""Collection names and index definitions (DESIGN §5), as plain data.

Both stores read these: ``MongoStore`` creates the indexes, ``MemoryStore`` enforces the unique
ones, so a test against the in-memory store catches a duplicate the real database would reject.
"""

from __future__ import annotations

from dataclasses import dataclass

DOCUMENTS = "documents"
CLAUSE_VERSIONS = "clause_versions"
FETCH_LOG = "fetch_log"
# Written by the derivation (``inforce graph``, Shift 06); ``inforce load`` never touches them.
EDGES = "edges"
SECTION_VERSIONS = "section_versions"
DERIVED_CLAUSES = "derived_clauses"
DERIVED = (EDGES, SECTION_VERSIONS, DERIVED_CLAUSES)
# Written by ``inforce embed`` (Shift 07): a cache, keyed by model and text, never rewritten.
EMBEDDINGS = "embeddings"
# Written by agent runs (Shift 10): the run, its append-only event log, and what it staged.
RUNS = "runs"
RUN_EVENTS = "run_events"
PROPOSALS = "proposals"
AGENT = (RUNS, RUN_EVENTS, PROPOSALS)
COLLECTIONS = (DOCUMENTS, CLAUSE_VERSIONS, FETCH_LOG, *DERIVED, EMBEDDINGS, *AGENT)


@dataclass(frozen=True, slots=True)
class Index:
    name: str
    keys: tuple[tuple[str, int], ...]  # (field, 1 ascending | -1 descending)
    unique: bool = False

    @property
    def fields(self) -> tuple[str, ...]:
        return tuple(field for field, _ in self.keys)


INDEXES: dict[str, tuple[Index, ...]] = {
    DOCUMENTS: (
        Index("source_kind_kind", (("source_kind", 1), ("kind", 1))),
        Index("citation", (("citation", 1),)),
        # The versions of one section (or one Federal Register document) in time order.
        Index("lineage_effective", (("lineage_id", 1), ("effective_from", 1))),
        Index("published_on", (("published_on", 1),)),
        Index("cfr_part", (("cfr_refs.part", 1),)),
    ),
    CLAUSE_VERSIONS: (
        # One row per path in a document. Paging reads a document's clauses in `order`; that
        # index is not unique because a reload may shift orders while rows are being replaced.
        Index("doc_path", (("doc_id", 1), ("path", 1)), unique=True),
        Index("doc_order", (("doc_id", 1), ("order", 1))),
        Index("lineage", (("lineage_id", 1),)),
        Index("text_sha", (("text_sha", 1),)),
        Index("first_recorded_at", (("first_recorded_at", 1),)),
    ),
    FETCH_LOG: (
        Index("url_started", (("url", 1), ("started_at", 1))),
        Index("sha256", (("sha256", 1),)),
    ),
    EDGES: (
        Index("src_doc", (("src.doc_id", 1),)),
        Index("dst", (("dst.doc_id", 1), ("dst.path", 1))),
        Index("type_status", (("type", 1), ("status", 1))),
        Index("recorded_at", (("recorded_at", 1),)),
    ),
    SECTION_VERSIONS: (
        # A section's versions in time order (as currently known).
        Index("section_start", (("section", 1), ("start", 1))),
        Index("first_recorded_at", (("first_recorded_at", 1),)),
    ),
    EMBEDDINGS: (Index("model", (("model", 1),)),),
    RUNS: (Index("status_finished", (("status", 1), ("finished_at", 1))),),
    # One row per (run, seq): appending an event twice is a no-op (DESIGN §5, §12).
    RUN_EVENTS: (Index("run_seq", (("run_id", 1), ("seq", 1)), unique=True),),
    PROPOSALS: (
        Index("idempotency_key", (("idempotency_key", 1),), unique=True),
        Index("run", (("run_id", 1),)),
    ),
    DERIVED_CLAUSES: (
        Index("lineage", (("lineage_id", 1),)),  # a clause's history
        Index("section_path", (("section", 1), ("path", 1))),
        Index("text_sha", (("text_sha", 1),)),
        Index("first_recorded_at", (("first_recorded_at", 1),)),
    ),
}
