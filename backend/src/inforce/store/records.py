"""Catalog records + parsed trees → the rows of ``documents`` and ``clause_versions`` (DESIGN §5).

Pure functions: the same inputs always give the same rows, with the same ids and the same key
order, so a reload writes nothing.

Ownership. The loader owns every field these functions return, and returns every field every
time (``None`` when a value is absent), so a reload can ``$set`` them all without leaving stale
values behind. Fields that later stages own are written only when a row is first inserted
(``CLAUSE_ON_INSERT``), so a reload never resets them. ``validity`` stays empty on these source
rows: the derivation writes the in-force text with its timeline to ``derived_clauses`` and
``section_versions`` (``graph.materialize``, ADR-017).

``lineage_id`` of a clause is provisional: the document lineage plus the clause path, which is
right for every clause that keeps its path between versions. The true lineage, through
renumbering and moves, is on the derived rows, from the derivation's edges (ADR-017).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from inforce.domain.ids import clause_version_id, stable_id, text_sha
from inforce.domain.model import DocKind, EffectiveBasis
from inforce.parse.document import ECFR_SECTION_VERSION, FR_DOCUMENT, ParsedDocument
from inforce.parse.ecfr_xml import collapse_whitespace
from inforce.parse.quality import QualityRow, anomaly_rows
from inforce.parse.tree import Clause

type Record = dict[str, Any]

CLAUSE_ON_INSERT: Record = {"validity": [], "first_recorded_at": None}
PARSE_PARSED = "parsed"
PARSE_NO_TEXT = "no_text"
PARSE_FAILED = "failed"


def document_lineage_id(record: Mapping[str, Any]) -> str:
    """All versions of one section share a lineage; a Federal Register document is its own."""
    if record["source_kind"] == ECFR_SECTION_VERSION:
        return str(record["_id"]).split("@", 1)[
            0
        ]  # "ecfr:31/1010.230@2016-12-23" → "ecfr:31/1010.230"
    return str(record["_id"])


def clause_lineage_id(document_lineage: str, path: str) -> str:
    return "cl_" + stable_id("clause_lineage", document_lineage, path)


def _cfr_refs(record: Mapping[str, Any]) -> list[Record]:
    if record["source_kind"] == ECFR_SECTION_VERSION:
        section = str(record["citation"]).rsplit(" ", 1)[-1]
        return [{"title": "31", "part": record["part"], "section": section}]
    refs: list[Record] = []
    for ref in record.get("cfr_references") or []:
        entry = {"title": str(ref.get("title", "")), "part": str(ref.get("part", ""))}
        if entry["part"] and entry not in refs:  # the API lists some parts as ""
            refs.append(entry)
    return refs


def _source(record: Mapping[str, Any]) -> Record:
    return {
        "url": record.get("url"),
        "sha256": record.get("sha256"),
        "content_type": record.get("content_type"),
    }


def _parse_info(
    parsed: ParsedDocument | None, quality: QualityRow | None, error: str | None
) -> Record:
    if error is not None:
        status = PARSE_FAILED
    elif parsed is None:
        status = PARSE_NO_TEXT
    else:
        status = PARSE_PARSED
    info: Record = {
        "status": status,
        "error": error,
        "placeholder": parsed.placeholder if parsed is not None else False,
        "text_sha": text_sha(parsed.text) if parsed is not None else None,
        "text_preserved": parsed.text_preserved if parsed is not None else None,
        "quality": None,
        "anomalies": [],
    }
    if quality is not None:
        row = quality.to_json()
        del row["doc_id"], row["source_kind"]
        info["quality"] = row
    if parsed is not None:
        info["anomalies"] = [
            {k: v for k, v in anomaly.items() if k != "doc_id"} for anomaly in anomaly_rows(parsed)
        ]
    return info


def document_record(
    record: Mapping[str, Any],
    parsed: ParsedDocument | None = None,
    quality: QualityRow | None = None,
    error: str | None = None,
) -> Record:
    """The ``documents`` row for one catalog record."""
    source_kind = record["source_kind"]
    kind = DocKind(record["kind"])  # an unknown kind is a bug upstream, not data to store
    if source_kind == ECFR_SECTION_VERSION:
        published_on = min(record["issue_dates"]) if record.get("issue_dates") else None
        effective_from: str | None = record["version_date"]
        basis: str | None = EffectiveBasis.ECFR_VERSION_DATE.value
        version_label = record["version_date"]
        details: Record = {
            "ecfr": {
                "part": record["part"],
                "subpart": record.get("subpart"),
                "version_date": record["version_date"],
                "issue_dates": list(record.get("issue_dates") or []),
                "substantive": record.get("substantive"),
                "removed": record.get("removed"),
                "reserved_range": record.get("reserved_range"),
                "heading": parsed.meta.get("heading") if parsed is not None else None,
            },
            "fr": None,
        }
    elif source_kind == FR_DOCUMENT:
        published_on = record.get("publication_date")
        effective_from = record.get("effective_on")
        basis = EffectiveBasis.FR_EFFECTIVE_ON.value if effective_from else None
        version_label = record.get("citation")
        meta = parsed.meta if parsed is not None else {}
        details = {
            "ecfr": None,
            "fr": {
                "document_number": record["document_number"],
                "type": record.get("type"),
                "action": record.get("action"),
                "effective_on": record.get("effective_on"),
                "correction_of": record.get("correction_of"),
                "cfr_references": list(record.get("cfr_references") or []),
                "dates_statement": meta.get("dates_statement"),
                "action_statement": meta.get("action_statement"),
                "rin": meta.get("rin"),
                "regtext_parts": list(meta.get("regtext_parts") or []),
                "amendatory_instructions": meta.get("amendatory_instructions"),
                "quoted_sections": list(meta.get("quoted_sections") or []),
                "first_page": meta.get("first_page"),
                "last_page": meta.get("last_page"),
            },
        }
    else:
        raise ValueError(f"{record['_id']}: unknown source_kind {source_kind!r}")
    return {
        "_id": record["_id"],
        "source_kind": source_kind,
        "kind": kind.value,
        "citation": record.get("citation"),
        "title": collapse_whitespace(str(record.get("title") or "")),
        "published_on": published_on,
        "effective_from": effective_from,
        "effective_basis": basis,
        "cfr_refs": _cfr_refs(record),
        "source": _source(record),
        "lineage_id": document_lineage_id(record),
        "version_label": version_label,
        **details,
        "parse": _parse_info(parsed, quality, error),
    }


def clause_records(parsed: ParsedDocument, document_lineage: str) -> list[Record]:
    """One ``clause_versions`` row per node of the tree, in document (pre-) order.

    The root (path ``""``) is the document itself: a section's heading, or a Federal Register
    document's root. A reference to it is a whole-document ``ClauseRef`` (``path=None``).
    """
    rows: list[Record] = []
    ids: dict[int, str] = {}  # id(clause) → row id, for parent links
    stack: list[tuple[Clause, Clause | None, int]] = [(parsed.root, None, 0)]
    while stack:
        clause, parent, depth = stack.pop()
        sha = text_sha(clause.text)
        row_id = clause_version_id(parsed.doc_id, clause.path, sha)
        ids[id(clause)] = row_id
        rows.append(
            {
                "_id": row_id,
                "doc_id": parsed.doc_id,
                "lineage_id": clause_lineage_id(document_lineage, clause.path),
                "path": clause.path,
                "kind": clause.kind.value,
                "marker": clause.marker,
                "heading": clause.heading,
                "level": clause.level,
                "ordinal": clause.ordinal,
                "text": clause.text,
                "text_sha": sha,
                "parent_id": ids[id(parent)] if parent is not None else None,
                "order": len(rows),
                "depth": depth,
                "span": {"char_start": clause.span[0], "char_end": clause.span[1]},
                "attrs": dict(clause.attrs),
            }
        )
        stack.extend((child, clause, depth + 1) for child in reversed(clause.children))
    paths = [row["path"] for row in rows]
    if len(set(paths)) != len(paths):
        raise ValueError(f"{parsed.doc_id}: duplicate clause paths")  # the parser guarantees this
    return rows
