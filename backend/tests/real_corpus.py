"""A small real corpus from the committed API fixtures, derived and materialised.

§ 1010.380 starts from eCFR as of 2024-01-01 (without the paragraph eCFR compiled twice that day,
which eCFR removed on 2024-08-06; SOURCES §2.2) and goes through three real rules: 2024-23920
(effective 2024-10-18), 2025-05199 (2025-03-26) and 2026-16576 (2026-08-14). §§ 1010.230 and
1010.100 are in force unchanged over the same years (their eCFR texts of 2017-09-28 and 2024-09-04;
SOURCES §2.5 checks that no rule changes them then). Derived and materialised exactly as
``inforce graph`` does on the whole corpus.
"""

from __future__ import annotations

from datetime import date
from functools import cache
from typing import Any

from inforce.graph.build import (
    FrDocument,
    document_edges,
    ecfr_version,
    fr_document,
    lineage_base,
)
from inforce.graph.derive import Edge
from inforce.graph.materialize import Materialized, materialize
from inforce.graph.sections import Node, remove
from inforce.parse.document import parse_record
from inforce.retrieval.corpus import Corpus
from inforce.retrieval.embed import Embedder, HashEmbedder, embedding_rows
from inforce.retrieval.search import Retriever
from inforce.tools import read
from tests.ingest.api_fixtures import fixture_bytes

START = date(2024, 1, 1)
KNOWN = date(2026, 11, 26)
RULES = {
    "2024-23920": ("89 FR 83782", "rule", "2024-10-18", None),
    "2025-05199": ("90 FR 13688", "interim_final_rule", "2025-03-26", "2025-03-26"),
    "2026-16576": ("91 FR 52508", "rule", "2026-08-14", "2026-08-14"),
}
TITLES = {
    "2024-23920": "Update to the Public Utility Exemption Under the Beneficial Ownership "
    "Information Reporting Requirements",
    "2025-05199": "Beneficial Ownership Information Reporting Requirement Revision and Deadline "
    "Extension",
    "2026-16576": "Beneficial Ownership Information Reporting Requirement Revision",
}


def ecfr(section: str, day: str) -> Node:
    record: dict[str, Any] = {
        "_id": f"ecfr:31/{section}@{day}", "source_kind": "ecfr_section_version",
        "citation": f"31 CFR {section}", "version_date": day, "removed": False,
    }  # fmt: skip
    data = fixture_bytes(f"ecfr/full/{section}@{day}.xml")
    version = ecfr_version(record, parse_record(record, data))
    assert version.tree is not None
    return version.tree


def start() -> Node:
    """§ 1010.380 as of 2024-01-01, as eCFR corrected it."""
    return remove(ecfr("1010.380", "2024-01-01"), "a/1/ii~2")


@cache
def rules() -> tuple[tuple[FrDocument, ...], tuple[Edge, ...]]:
    documents, edges = [], []
    for number, (citation, kind, published, api_effective) in RULES.items():
        record: dict[str, Any] = {
            "_id": f"fr:{number}", "source_kind": "fr_document", "citation": citation,
            "kind": kind, "publication_date": published, "effective_on": api_effective,
            "cfr_references": [{"title": 31, "part": "1010"}],
        }  # fmt: skip
        parsed = parse_record(record, fixture_bytes(f"fr/full_text/{number}.xml"))
        document = fr_document(record, parsed)
        documents.append(document)
        edges += document_edges(document, parsed)
    return tuple(documents), tuple(edges)


def baselines() -> dict[str, Node]:
    return {
        "1010.380": start(),
        "1010.230": ecfr("1010.230", "2017-09-28"),
        "1010.100": ecfr("1010.100", "2024-09-04"),
    }


@cache
def materialized() -> Materialized:
    documents, edges = rules()
    return materialize(
        baselines(), list(edges), [], {d.doc_id: d for d in documents},
        baseline_date=START, lineage_base=lineage_base,
    )  # fmt: skip


def corpus() -> Corpus:
    rows = materialized()
    return Corpus.from_rows(rows.clauses, rows.section_versions)


def context(
    embedder: Embedder | None = None,
    known_at: date = KNOWN,
    clause_rows: list[dict[str, Any]] | None = None,
) -> read.ReadContext:
    """The read tools over the fixture corpus; ``clause_rows`` replaces its derived clauses (a
    sandbox, such as a canary planted in one of them)."""
    embedder = embedder or HashEmbedder()
    rows = materialized()
    built = (
        corpus() if clause_rows is None else Corpus.from_rows(clause_rows, rows.section_versions)
    )
    plain = Retriever(built)
    vectors = {r["_id"]: r["vector"] for r in embedding_rows(embedder, plain.inputs(), set())}
    documents, _ = rules()
    fr_documents = [
        read.FrDocument(
            doc_id=d.doc_id, title=TITLES[d.doc_id.removeprefix("fr:")], citation=d.citation,
            kind=d.kind, published_on=d.published, first_page=d.first_page,
            last_page=d.last_page,
        )
        for d in documents
    ]  # fmt: skip
    return read.ReadContext(
        corpus=built, retriever=Retriever(built, embedder, vectors), documents=fr_documents,
        edges=materialized().edges, known_at=known_at,
    )  # fmt: skip
