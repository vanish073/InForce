"""The derivation as rows: edges, section versions and clause versions (DESIGN §5, §8.4).

The validity of what we derive depends on what we knew: a rule is invisible before it is
published, and a delay moves an effective date only from the day it is published. So
``materialize`` evaluates ``derive`` at every **knowledge point** (the baseline date, and each later
day an edge or a delay was recorded) and keeps, for every derived row, a ``ValidityTimeline``:
one revision per knowledge point where its interval changed, ``valid: null`` once it is known
never to have been in force. Replaying with ``known_at`` reads the revision in effect then.

Rows (pure data; ``store_rows`` writes them):

``edges``
    one per operation of a parsed instruction (DESIGN §8.1 types, ``status: asserted``,
    ``extractor: rule:amendatory_instruction``) and one per delayed document (``DELAYS``).
``section_versions``
    a section as it reads over an interval: ``derived:31/<section>@<start>~<content hash>``, the
    clause ids in document order, its timeline, and the edges that opened and closed it.
``derived_clauses``
    a clause version: one clause (lineage) at one path with one text, over the run of section
    versions it appears in unchanged. "Revising paragraph (a)(1)(i)" ends exactly one of these
    and starts one, with the same lineage; every other clause row of the section goes on.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from inforce.domain.ids import stable_id, text_sha
from inforce.domain.interval import Interval
from inforce.domain.model import EdgeStatus, EdgeType
from inforce.domain.timeline import ValidityTimeline
from inforce.graph.build import FrDocument, section_lineage
from inforce.graph.derive import DelayEdge, Edge, content_key, derive
from inforce.graph.instructions import Action
from inforce.graph.sections import Node
from inforce.store.base import Store, WriteStats
from inforce.store.schema import DERIVED_CLAUSES, EDGES, SECTION_VERSIONS

type Record = dict[str, Any]

EXTRACTOR = "rule:amendatory_instruction"
EDGE_TYPES: dict[Action, EdgeType] = {
    Action.REVISE: EdgeType.AMENDS_SUBSTITUTE,
    Action.REVISE_TEXT: EdgeType.AMENDS_SUBSTITUTE,
    Action.EDIT: EdgeType.AMENDS_SUBSTITUTE,
    Action.RESERVE: EdgeType.AMENDS_SUBSTITUTE,  # the text becomes "[Reserved]"; the place stays
    Action.ADD: EdgeType.AMENDS_INSERT,
    Action.REMOVE: EdgeType.AMENDS_DELETE,
    Action.REDESIGNATE: EdgeType.CONSOLIDATES_INTO,
    # Whole sections: the rule's text replaces the section's (or its absence).
    Action.ADD_SECTION: EdgeType.SUPERSEDES,
    Action.REVISE_SECTION: EdgeType.SUPERSEDES,
    Action.REMOVE_SECTION: EdgeType.WITHDRAWS,
    Action.RESERVE_SECTION: EdgeType.WITHDRAWS,
}


def section_version_id(section: str, start: date, tree: Node | None) -> str:
    digest = hashlib.sha256(repr(content_key(tree)).encode("utf-8")).hexdigest()[:8]
    return f"derived:31/{section}@{start.isoformat()}~{digest}"


def clause_id(section: str, node: Node, path: str, run: int) -> str:
    return "dc_" + stable_id(
        "derived_clause", section, node.lineage, path, node.kind, node.marker or "",
        node.heading or "", text_sha(node.text), str(run),
    )  # fmt: skip


def knowledge_points(
    edges: Iterable[Edge], delays: Iterable[DelayEdge], baseline_date: date
) -> list[date]:
    """The baseline date and every later day new knowledge could change the derivation."""
    points = {baseline_date}
    points |= {e.recorded_at for e in edges if e.recorded_at > baseline_date and e.effective_on}
    points |= {d.recorded_at for d in delays if d.recorded_at > baseline_date}
    return sorted(points)


@dataclass(slots=True)
class _Tracked:
    """One row's timeline, with the witness of each revision."""

    timeline: ValidityTimeline | None = None
    witnesses: dict[date, list[str]] = field(default_factory=dict)
    row: Record = field(default_factory=dict)

    def record(self, known_at: date, valid: Interval | None, witness: Sequence[str]) -> None:
        if self.timeline is None:
            if valid is None:
                return
            self.timeline = ValidityTimeline.single(known_at, valid)
            self.witnesses[known_at] = list(witness)
            return
        revised = self.timeline.revise(known_at, valid)
        if revised is not self.timeline:
            self.timeline = revised
            self.witnesses[known_at] = list(witness)

    def validity(self) -> list[Record]:
        assert self.timeline is not None
        return [
            {
                "recorded_at": r.recorded_at.isoformat(),
                "valid": None if r.valid is None else {
                    "from": r.valid.start.isoformat(),
                    "until": None if r.valid.end is None else r.valid.end.isoformat(),
                },
                "witness": self.witnesses.get(r.recorded_at, []),
            }
            for r in self.timeline.revisions
        ]  # fmt: skip


@dataclass(slots=True)
class Materialized:
    edges: list[Record]
    section_versions: list[Record]
    clauses: list[Record]
    knowledge_points: list[date]


def materialize(
    baselines: Mapping[str, Node],
    edges: Sequence[Edge],
    delays: Sequence[DelayEdge],
    documents: Mapping[str, FrDocument],
    *,
    baseline_date: date,
    lineage_base: Callable[[str], Callable[[str], str]],
    known_until: date | None = None,
) -> Materialized:
    """Every row, evaluated at every knowledge point up to ``known_until`` (default: all)."""
    points = [
        p for p in knowledge_points(edges, delays, baseline_date)
        if known_until is None or p <= known_until
    ]  # fmt: skip
    versions: dict[str, _Tracked] = {}
    clauses: dict[str, _Tracked] = {}
    for known_at in points:
        result = derive(
            baselines, edges, delays,
            baseline_date=baseline_date, known_at=known_at, lineage_base=lineage_base,
        )  # fmt: skip
        news = [e.id for e in edges if e.recorded_at == known_at]
        news += [d.id for d in delays if d.recorded_at == known_at]
        seen_versions: set[str] = set()
        seen_clauses: set[str] = set()
        for section, history in sorted(result.versions.items()):
            # (lineage, path) → (version index, clause id, node) of its latest appearance
            runs: dict[tuple[str, str], tuple[int, str, Node]] = {}
            run_counts: dict[tuple[object, ...], int] = {}
            spans: dict[str, list[int]] = {}  # clause id → indexes of the versions it is in
            nodes: dict[str, tuple[str, Node]] = {}
            for index, version in enumerate(history):
                if version.tree is None:
                    continue
                version_id = section_version_id(section, version.start, version.tree)
                ordered: list[str] = []
                for path, node in version.tree.walk():
                    previous = runs.get((node.lineage, path))
                    if (
                        previous is not None
                        and previous[0] == index - 1
                        and _same(previous[2], node)
                    ):
                        identifier = previous[1]  # unchanged since the version before: same row
                    else:
                        key = (node.lineage, path, node.kind, node.marker, node.heading, node.text)
                        run = run_counts.get(key, 0)
                        run_counts[key] = run + 1
                        identifier = clause_id(section, node, path, run)
                    runs[(node.lineage, path)] = (index, identifier, node)
                    spans.setdefault(identifier, []).append(index)
                    nodes[identifier] = (path, node)
                    ordered.append(identifier)
                tracked = versions.setdefault(version_id, _Tracked())
                tracked.row = _version_row(
                    section, version_id, version.start, version.tree, ordered
                )
                closer = history[index + 1].witnesses if index + 1 < len(history) else ()
                valid = Interval(version.start, version.end)
                tracked.record(known_at, valid, [*version.witnesses, *closer])
                seen_versions.add(version_id)
            for identifier, indexes in spans.items():
                first, last = indexes[0], indexes[-1]
                start = history[first].start
                end = history[last].end
                opened = history[first].witnesses
                closed = history[last + 1].witnesses if last + 1 < len(history) else ()
                path, node = nodes[identifier]
                tracked = clauses.setdefault(identifier, _Tracked())
                tracked.row = _clause_row(section, identifier, path, node)
                tracked.record(known_at, Interval(start, end), [*opened, *closed])
                seen_clauses.add(identifier)
        for identifier, tracked in versions.items():
            if identifier not in seen_versions:
                tracked.record(known_at, None, news)
        for identifier, tracked in clauses.items():
            if identifier not in seen_clauses:
                tracked.record(known_at, None, news)
    return Materialized(
        edges=edge_rows(edges, delays, documents),
        section_versions=[_finish(t) for _, t in sorted(versions.items())],
        clauses=[_finish(t) for _, t in sorted(clauses.items())],
        knowledge_points=points,
    )


def _same(a: Node, b: Node) -> bool:
    return (a.kind, a.marker, a.heading, a.text) == (b.kind, b.marker, b.heading, b.text)


def _finish(tracked: _Tracked) -> Record:
    assert tracked.timeline is not None
    return {
        **tracked.row,
        "validity": tracked.validity(),
        "first_recorded_at": tracked.timeline.revisions[0].recorded_at.isoformat(),
    }


def _version_row(
    section: str, version_id: str, start: date, tree: Node, clause_ids: list[str]
) -> Record:
    return {
        "_id": version_id,
        "section": section,
        "lineage_id": section_lineage(section),
        "start": start.isoformat(),
        "heading": tree.text,
        "clause_ids": clause_ids,
    }


def _clause_row(section: str, identifier: str, path: str, node: Node) -> Record:
    return {
        "_id": identifier,
        "section": section,
        "section_lineage_id": section_lineage(section),
        "lineage_id": node.lineage,
        "path": path,
        "kind": node.kind,
        "marker": node.marker,
        "heading": node.heading,
        "level": node.level,
        "text": node.text,
        "text_sha": text_sha(node.text),
        "source": node.source,
    }


def edge_rows(
    edges: Iterable[Edge], delays: Iterable[DelayEdge], documents: Mapping[str, FrDocument]
) -> list[Record]:
    rows: list[Record] = []
    for edge in edges:
        op = edge.op
        doc = documents.get(edge.doc_id)
        target = op.target or None
        rows.append({
            "_id": edge.id,
            "type": EDGE_TYPES[op.action].value,
            "status": EdgeStatus.ASSERTED.value,
            "extractor": EXTRACTOR,
            "confidence": 1.0,
            "src": {"doc_id": edge.doc_id, "path": edge.instruction},
            "dst": {"doc_id": section_lineage(op.section), "path": target},
            "action": op.action.value,
            "pairs": [list(pair) for pair in op.pairs],
            "edit": None if op.edit is None else {
                "remove": op.edit.remove, "add": op.edit.add, "where": op.edit.where,
                "anchor": op.edit.anchor, "every": op.edit.every, "sentence": op.edit.sentence,
            },
            "effective_on": None if edge.effective_on is None else edge.effective_on.isoformat(),
            "effective_basis": None if doc is None or doc.effective.basis is None
            else doc.effective.basis.value,
            "effective_flags": [] if doc is None else list(doc.effective.flags),
            "recorded_at": edge.recorded_at.isoformat(),
            "evidence": {"quote": edge.quote},
            "decided_by": None,
        })  # fmt: skip
    for delay in delays:
        for target in delay.targets:
            rows.append({
                "_id": "ed_" + stable_id("delay_edge", delay.id, target),
                "type": EdgeType.DELAYS.value,
                "status": EdgeStatus.ASSERTED.value,
                "extractor": "rule:dates_statement",
                "confidence": 1.0,
                "src": {"doc_id": delay.doc_id, "path": None},
                "dst": {"doc_id": target, "path": None},
                "action": "delay",
                "pairs": [],
                "edit": None,
                "effective_on": delay.until.isoformat(),
                "effective_basis": None,
                "effective_flags": [],
                "recorded_at": delay.recorded_at.isoformat(),
                "evidence": {"quote": delay.quote},
                "decided_by": None,
            })  # fmt: skip
    return sorted(rows, key=lambda row: str(row["_id"]))


def write_rows(store: Store, materialized: Materialized) -> dict[str, WriteStats]:
    """Write every derived row and delete the ones the derivation no longer produces, so the
    three collections mirror ``materialized`` exactly (a second run changes nothing)."""
    stats: dict[str, WriteStats] = {}
    for collection, rows in (
        (EDGES, materialized.edges),
        (SECTION_VERSIONS, materialized.section_versions),
        (DERIVED_CLAUSES, materialized.clauses),
    ):
        written = store.upsert(collection, rows)
        written += store.delete_ids(collection, store.ids(collection) - {r["_id"] for r in rows})
        stats[collection] = written
    return stats
