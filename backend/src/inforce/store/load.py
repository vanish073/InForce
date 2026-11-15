"""Load the corpus into a store: every catalog record, its clause tree and the fetch log.

``inforce load`` runs this against MongoDB. It is idempotent: a second run over the same data
inserts, updates and deletes nothing (``LoadReport.changed == 0``), which the tests check against
both stores. A document's clauses are written before its ``documents`` row, so a document row
whose ``parse.text_sha`` matches its text means its clauses are complete.

Documents that are no longer in the catalog are removed with their clauses, so the store mirrors
the catalog exactly, unless the load was limited to some ids (``only``).
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path

from inforce.ingest.store import Catalog
from inforce.parse.quality import measure
from inforce.parse.run import parse_catalog
from inforce.store.base import Store, WriteStats
from inforce.store.records import (
    CLAUSE_ON_INSERT,
    clause_records,
    document_lineage_id,
    document_record,
)
from inforce.store.schema import DOCUMENTS, FETCH_LOG


@dataclass(slots=True)
class LoadReport:
    documents: WriteStats = field(default_factory=WriteStats)
    clauses: WriteStats = field(default_factory=WriteStats)
    fetch_log: WriteStats = field(default_factory=WriteStats)
    removed: WriteStats = field(default_factory=WriteStats)
    parsed: int = 0
    without_text: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    text_lost: list[str] = field(default_factory=list)

    @property
    def changed(self) -> int:
        return sum(s.changed for s in (self.documents, self.clauses, self.fetch_log, self.removed))

    @property
    def ok(self) -> bool:
        return not self.failed and not self.text_lost


def load_corpus(
    data_dir: Path,
    store: Store,
    *,
    only: Collection[str] | None = None,
    progress: Callable[[int, str], None] | None = None,
) -> LoadReport:
    """Parse every catalog record (or those in ``only``) and write it to ``store``."""
    store.ensure_indexes()
    report = LoadReport()
    seen: set[str] = set()
    for index, outcome in enumerate(parse_catalog(data_dir, only=only), 1):
        record = outcome.record
        doc_id = str(record["_id"])
        seen.add(doc_id)
        parsed = outcome.parsed
        if parsed is not None:
            report.parsed += 1
            if not parsed.text_preserved:
                report.text_lost.append(doc_id)
            rows = clause_records(parsed, document_lineage_id(record))
            quality = measure(parsed)
        else:
            rows, quality = [], None
            if outcome.error is not None:
                report.failed.append((doc_id, outcome.error))
            else:
                report.without_text += 1
        report.clauses += store.replace_clauses(doc_id, rows, CLAUSE_ON_INSERT)
        row = document_record(record, parsed, quality, outcome.error)
        report.documents += store.upsert(DOCUMENTS, [row])
        if progress is not None:
            progress(index, doc_id)
    catalog = Catalog(data_dir)
    report.fetch_log += store.upsert(FETCH_LOG, list(catalog.fetch_log))
    if only is None:
        report.removed += store.delete_documents(store.ids(DOCUMENTS) - seen)
    return report
