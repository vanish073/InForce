"""The validity derivation: baselines + edges → section versions with intervals (DESIGN §8.4).

A pure function. Given

* one **baseline** tree per section (eCFR as it stood on the baseline date),
* the **edges**: each operation of each parsed amendatory instruction, with the text the rule
  quotes for it, the rule's effective date, publication date and the date we learned of it
  (``recorded_at``),
* the **delays**: "the effective date of <rule> is delayed until <date>", each recorded when its
  own document was published,

and a ``known_at`` date, it returns every section's versions: the tree, the half-open interval
``[start, end)`` it is in force for, and the edges that produced it (the witnesses). Nothing is
read from eCFR after the baseline: the later eCFR versions are the oracle the result is checked
against, not an input.

Rules, in order:

1. An edge recorded after ``known_at`` does not exist yet (the bitemporal axis).
2. A document's effective date is the ``until`` of the latest delay of it recorded by
   ``known_at``; otherwise its own effective date. A proposed rule has none and is never in force.
3. An edge effective on or before the baseline date is already in the baseline and is skipped.
4. Edges apply in order of (effective date, publication date, document, instruction order). Every
   edge of one effective date applies before the section's new version opens on that date.
5. An edge that cannot apply (the target is not there, the words do not occur exactly once) is a
   **conflict**: recorded with its reason, and the section is left as it was. Nothing is guessed.
6. A section with no text before an edge adds it is not in force (``tree is None``); a removed
   section stops being in force. A day whose edges leave the text and lineages as they were
   opens no version.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date

from inforce.graph.instructions import HEADING, INTRO, Action, Op
from inforce.graph.sections import (
    RESERVED,
    ApplyError,
    Lineages,
    Node,
    add,
    apply_edit,
    redesignate,
    relineage,
    remove,
    reserve,
    resolve,
    revise,
    revise_text,
    strip_elisions,
)


@dataclass(frozen=True, slots=True)
class Edge:
    """One operation of one amendatory instruction, with what is needed to apply it."""

    id: str
    doc_id: str
    order: int  # position of the operation in its document
    op: Op
    content: Node | None  # the section as the rule quotes it (None: the rule quotes none)
    effective_on: date | None  # None: never in force (a proposed rule)
    published: date
    recorded_at: date
    quote: str = ""  # the instruction's words
    instruction: str | None = None  # the instruction's clause path in its document


@dataclass(frozen=True, slots=True)
class DelayEdge:
    id: str
    doc_id: str  # the document that states the delay
    targets: tuple[str, ...]  # documents whose changes are delayed
    until: date
    recorded_at: date
    quote: str = ""  # the sentence of the DATES statement


@dataclass(frozen=True, slots=True)
class SectionVersion:
    section: str
    start: date
    end: date | None  # exclusive; None: still in force
    tree: Node | None  # None: the section is not in force in this interval
    witnesses: tuple[str, ...]  # edges applied on ``start`` (empty for the baseline)


@dataclass(frozen=True, slots=True)
class Conflict:
    edge_id: str
    section: str
    on: date
    reason: str


@dataclass(frozen=True, slots=True)
class Skipped:
    edge_id: str
    reason: str


@dataclass(slots=True)
class Derivation:
    known_at: date
    versions: dict[str, list[SectionVersion]] = field(default_factory=dict)
    conflicts: list[Conflict] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    effective: dict[str, date] = field(default_factory=dict)  # document → date used
    applied: dict[str, date] = field(default_factory=dict)  # edge → the day it applied

    def at(self, section: str, day: date) -> SectionVersion | None:
        """The version of ``section`` in force on ``day`` (None before its first version)."""
        for version in self.versions.get(section, []):
            if version.start <= day and (version.end is None or day < version.end):
                return version
        return None


NEVER = "never in force (a proposed rule)"
NOT_KNOWN = "recorded after known_at"
IN_BASELINE = "effective on or before the baseline date: already in the baseline"


def effective_dates(
    edges: Iterable[Edge], delays: Iterable[DelayEdge], known_at: date
) -> dict[str, date | None]:
    """Each document's effective date as known at ``known_at`` (rule 2)."""
    own: dict[str, date | None] = {}
    for edge in edges:
        own.setdefault(edge.doc_id, edge.effective_on)
    latest: dict[str, tuple[date, str, date]] = {}  # target → (recorded_at, delay id, until)
    for delay in delays:
        if delay.recorded_at > known_at:
            continue
        for target in delay.targets:
            key = (delay.recorded_at, delay.id, delay.until)
            if target not in latest or key > latest[target]:
                latest[target] = key
    result = dict(own)
    for target, (_, _, until) in latest.items():
        if target in result and result[target] is not None:
            result[target] = until
    return result


def content_key(tree: Node | None) -> tuple[object, ...] | None:
    """What a version is: paths, kinds, markers, headings, texts and lineages (not sources). A
    paragraph removed and added again with the same words is a new clause, so a new version."""
    if tree is None:
        return None
    return tuple(
        (path, node.kind, node.marker, node.heading, node.text, node.lineage)
        for path, node in tree.walk()
    )


def quoted(edge: Edge, target: str) -> Node:
    """The node the rule quotes for ``target``; ``ApplyError`` when it gives no text for it."""
    if edge.content is None:
        raise ApplyError("the rule quotes no text for this section")
    if target == HEADING:
        return edge.content
    if target == INTRO:
        node = next((c for c in edge.content.children if c.kind == "text"), None)
    elif target.startswith("*") or "/table-" in target:
        node = edge.content.find(resolve(edge.content, target))  # one resolver for both trees
    else:
        node = edge.content.find(target)
    if node is None or node.elided:
        raise ApplyError(f"the rule quotes no text for {target or 'the section'}")
    return node


def _reserved_section(old: Node | None, section: str, lineage: str) -> Node:
    text = f"§ {section} [Reserved]"
    if old is None:
        return Node("", "section", text, heading=RESERVED, lineage=lineage)
    return replace(old, text=text, heading=RESERVED, children=())


def apply(tree: Node | None, edge: Edge, lineages: Lineages) -> Node | None:
    """The section after one edge. Raises ``ApplyError`` when the edge cannot apply."""
    op = edge.op
    action = op.action
    if action in (Action.ADD_SECTION, Action.REVISE_SECTION):
        if edge.content is None:
            raise ApplyError("the rule quotes no text for this section")
        if action is Action.ADD_SECTION and tree is not None and tree.heading != RESERVED:
            raise ApplyError(f"§ {op.section} already exists")
        if action is Action.REVISE_SECTION and tree is None:
            raise ApplyError(f"§ {op.section} is not in force")
        if tree is None or tree.heading == RESERVED:
            # A new section, or one in place of "[Reserved]" (which keeps its lineage).
            if any(node.elided for _, node in edge.content.walk()):
                raise ApplyError("the quoted section leaves text out, and there is none before")
            return relineage(strip_elisions(edge.content), "", lineages, tree)
        return revise(tree, "", edge.content, lineages)
    if action is Action.REMOVE_SECTION:
        if tree is None:
            raise ApplyError(f"§ {op.section} is not in force")
        return None
    if action is Action.RESERVE_SECTION:
        return _reserved_section(tree, op.section, tree.lineage if tree else lineages.make(""))
    if tree is None:
        raise ApplyError(f"§ {op.section} is not in force")
    if action is Action.REVISE:
        return revise(tree, op.target, quoted(edge, op.target), lineages)
    if action is Action.REVISE_TEXT:
        return revise_text(tree, op.target, quoted(edge, op.target))
    if action is Action.ADD:
        return add(tree, op.target, quoted(edge, op.target), lineages)
    if action is Action.REMOVE:
        return remove(tree, op.target)
    if action is Action.RESERVE:
        return reserve(tree, op.target, lineages)
    if action is Action.REDESIGNATE:
        return redesignate(tree, op.pairs, lineages)
    if action is Action.EDIT:
        assert op.edit is not None
        return apply_edit(tree, op.target, op.edit, f"edit:{edge.id}")
    raise ApplyError(f"{action.value} is not an operation on one section")


def derive(
    baselines: Mapping[str, Node],
    edges: Sequence[Edge],
    delays: Sequence[DelayEdge] = (),
    *,
    baseline_date: date,
    known_at: date,
    lineage_base: Callable[[str], Callable[[str], str]],
) -> Derivation:
    """Every section's versions as known at ``known_at`` (see the module docstring).

    ``lineage_base(section)`` gives the lineage id of a path in that section, for clauses that
    come into being after the baseline (the baseline trees carry their own lineages).
    """
    result = Derivation(known_at=known_at)
    effective = effective_dates(edges, delays, known_at)
    live: list[tuple[date, Edge]] = []
    for edge in edges:
        if edge.recorded_at > known_at:
            result.skipped.append(Skipped(edge.id, NOT_KNOWN))
            continue
        when = effective.get(edge.doc_id)
        if when is None:
            result.skipped.append(Skipped(edge.id, NEVER))
            continue
        result.effective[edge.doc_id] = when
        if when <= baseline_date:
            result.skipped.append(Skipped(edge.id, IN_BASELINE))
            continue
        live.append((when, edge))
    live.sort(key=lambda item: (item[0], item[1].published, item[1].doc_id, item[1].order))

    by_section: dict[str, list[tuple[date, Edge]]] = defaultdict(list)
    for when, edge in live:
        by_section[edge.op.section].append((when, edge))
    for section in sorted(set(baselines) | set(by_section)):
        result.versions[section] = _section_history(
            section, baselines.get(section), by_section.get(section, []), baseline_date,
            lineage_base(section), result,
        )  # fmt: skip
    return result


def _section_history(
    section: str,
    baseline: Node | None,
    edges: list[tuple[date, Edge]],
    baseline_date: date,
    base: Callable[[str], str],
    result: Derivation,
) -> list[SectionVersion]:
    """One section's versions. The first opens on the baseline date (``tree is None`` when the
    section did not exist then); a day whose edges leave the text and lineages as they were opens
    none."""
    lineages = Lineages(base)
    if baseline is not None:
        lineages.adopt(baseline)
    versions = [SectionVersion(section, baseline_date, None, baseline, ())]
    tree = baseline
    index = 0
    while index < len(edges):
        day = edges[index][0]
        applied: list[str] = []
        while index < len(edges) and edges[index][0] == day:
            edge = edges[index][1]
            index += 1
            try:
                tree = apply(tree, edge, lineages)
            except ApplyError as error:
                result.conflicts.append(Conflict(edge.id, section, day, str(error)))
                continue
            applied.append(edge.id)
            result.applied[edge.id] = day
        if content_key(tree) != content_key(versions[-1].tree):
            versions[-1] = replace(versions[-1], end=day)
            versions.append(SectionVersion(section, day, None, tree, tuple(applied)))
    return versions
