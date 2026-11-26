"""The validity derivation: fixtures, real text, and random graphs against a brute-force oracle."""

from __future__ import annotations

import contextlib
import os
from datetime import date, timedelta
from itertools import pairwise

from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st

from inforce.graph.derive import (
    IN_BASELINE,
    NEVER,
    NOT_KNOWN,
    DelayEdge,
    Edge,
    apply,
    content_key,
    derive,
)
from inforce.graph.instructions import Action, Op, TextEdit
from inforce.graph.sections import (
    ELISION,
    PARAGRAPH,
    ApplyError,
    Lineages,
    Node,
    with_lineages,
)

BASE_DAY = date(2016, 12, 23)
SECTION = "1.1"


def para(label: str, text: str, level: int, *children: Node) -> Node:
    return Node(label, PARAGRAPH, text, marker=f"({label})", level=level, children=children)


def base(path: str) -> str:
    return f"L:{path}"


def lineage_base(section: str):  # type: ignore[no-untyped-def]
    return lambda path: f"{section}:{path}"


BASELINE = with_lineages(
    Node("", "section", "§ 1.1 Test.", children=(
        para("a", "A.", 1, para("1", "A1.", 2), para("2", "A2.", 2)),
        para("b", "B.", 1),
    )),
    lineage_base(SECTION),
)  # fmt: skip


def edge(
    number: int,
    op: Op,
    *,
    effective: date | None,
    published: date | None = None,
    content: Node | None = None,
    doc: str | None = None,
) -> Edge:
    published = published or (effective or BASE_DAY + timedelta(days=1))
    return Edge(
        id=f"ed_{number}",
        doc_id=doc or f"fr:{number}",
        order=number,
        op=op,
        content=content,
        effective_on=effective,
        published=published,
        recorded_at=published,
    )


def quoted(*children: Node) -> Node:
    return Node("", "section", "§ 1.1 Test.", children=(Node("elision-1", ELISION, ""), *children))


def run(edges: list[Edge], delays: list[DelayEdge] | None = None, known_at: date | None = None):  # type: ignore[no-untyped-def]
    return derive(
        {SECTION: BASELINE}, edges, delays or [],
        baseline_date=BASE_DAY, known_at=known_at or date(2030, 1, 1), lineage_base=lineage_base,
    )  # fmt: skip


def lineages_and_texts(tree: Node | None) -> dict[str, tuple[str, str]]:
    assert tree is not None
    return {path: (node.lineage, node.text) for path, node in tree.walk() if path}


def test_a_partial_amendment_closes_exactly_one_clause_lineage() -> None:
    """ "Revising paragraph (a)(1)": one clause gets new text on the effective date; every other
    clause of the section reads the same, with the same identity, on both sides of it."""
    day = date(2024, 1, 1)
    result = run([
        edge(1, Op(Action.REVISE, SECTION, "a/1"), effective=day,
             content=quoted(Node("a", PARAGRAPH, "* * *", marker="(a)", level=1,
                                 attrs=(("elided", "true"),),
                                 children=(para("1", "A1, revised.", 2),)))),
    ])  # fmt: skip
    before, after = result.versions[SECTION]
    assert (before.start, before.end, after.start, after.end) == (BASE_DAY, day, day, None)
    old, new = lineages_and_texts(before.tree), lineages_and_texts(after.tree)
    changed = {path for path in old if old[path] != new.get(path)}
    assert changed == {"a/1"}
    assert old["a/1"][0] == new["a/1"][0]  # the same clause, with new text
    assert set(old) == set(new)
    assert after.witnesses == ("ed_1",)
    assert result.at(SECTION, day - timedelta(days=1)) is before
    assert result.at(SECTION, day) is after


def test_edges_of_one_day_open_one_version_in_order() -> None:
    day = date(2025, 3, 26)
    result = run([
        edge(1, Op(Action.REMOVE, SECTION, "a/1"), effective=day),
        edge(2, Op(Action.REDESIGNATE, SECTION, pairs=(("a/2", "a/1"),)), effective=day),
    ])  # fmt: skip
    versions = result.versions[SECTION]
    assert [v.start for v in versions] == [BASE_DAY, day]
    tree = versions[1].tree
    assert tree is not None
    assert tree.find("a/1") is not None
    assert tree.find("a/1").text == "A2."
    assert tree.find("a/1").lineage == f"{SECTION}:a/2"


def test_proposed_rules_unknown_edges_and_baseline_edges_change_nothing() -> None:
    result = run(
        [
            edge(1, Op(Action.REMOVE, SECTION, "b"), effective=None, published=date(2020, 1, 1)),
            edge(2, Op(Action.REMOVE, SECTION, "b"), effective=date(2016, 7, 1)),
            edge(3, Op(Action.REMOVE, SECTION, "b"), effective=date(2025, 1, 1),
                 published=date(2024, 6, 1)),
        ],
        known_at=date(2024, 5, 31),
    )  # fmt: skip
    assert [v.start for v in result.versions[SECTION]] == [BASE_DAY]
    assert {s.edge_id: s.reason for s in result.skipped} == {
        "ed_1": NEVER, "ed_2": IN_BASELINE, "ed_3": NOT_KNOWN,
    }  # fmt: skip


def test_a_delay_moves_the_effective_date_from_the_day_it_is_published() -> None:
    """2024-19260 took effect 2026-01-01 as published; 2025-24184 delayed it to 2028-01-01."""
    rule = edge(1, Op(Action.REMOVE, SECTION, "b"), effective=date(2026, 1, 1),
                published=date(2024, 9, 4), doc="fr:rule")  # fmt: skip
    delay = DelayEdge("dl_1", "fr:delay", ("fr:rule",), date(2028, 1, 1), date(2025, 12, 31))
    before = run([rule], [delay], known_at=date(2025, 12, 30))
    after = run([rule], [delay], known_at=date(2025, 12, 31))
    assert [v.start for v in before.versions[SECTION]] == [BASE_DAY, date(2026, 1, 1)]
    assert [v.start for v in after.versions[SECTION]] == [BASE_DAY, date(2028, 1, 1)]
    assert after.effective["fr:rule"] == date(2028, 1, 1)


def test_an_edge_that_cannot_apply_is_a_conflict_and_changes_nothing() -> None:
    day = date(2024, 1, 1)
    result = run([
        edge(1, Op(Action.EDIT, SECTION, "b", edit=TextEdit("Z", "Y")), effective=day),
        edge(2, Op(Action.REMOVE, SECTION, "a/9"), effective=day),
    ])  # fmt: skip
    assert [v.start for v in result.versions[SECTION]] == [BASE_DAY]
    assert [(c.edge_id, c.on) for c in result.conflicts] == [("ed_1", day), ("ed_2", day)]
    assert "does not occur" in result.conflicts[0].reason


def test_sections_are_added_and_removed() -> None:
    added, removed = date(2024, 1, 1), date(2025, 1, 1)
    new = Node("", "section", "§ 1.2 New.", children=(para("a", "New A.", 1),))
    result = derive(
        {SECTION: BASELINE},
        [
            edge(1, Op(Action.ADD_SECTION, "1.2"), effective=added, content=new),
            edge(2, Op(Action.REMOVE_SECTION, "1.2"), effective=removed),
            edge(3, Op(Action.RESERVE_SECTION, SECTION), effective=removed),
        ],
        baseline_date=BASE_DAY, known_at=date(2030, 1, 1), lineage_base=lineage_base,
    )  # fmt: skip
    assert [(v.start, v.tree is not None) for v in result.versions["1.2"]] == [
        (BASE_DAY, False), (added, True), (removed, False),
    ]  # fmt: skip
    reserved = result.at(SECTION, removed)
    assert reserved is not None
    assert reserved.tree is not None
    assert reserved.tree.text == "§ 1.1 [Reserved]"
    assert reserved.tree.children == ()


# -- random graphs against a brute-force oracle ---------------------------------------------------

LABELS = ("a", "b", "c", "d")
SUBLABELS = ("1", "2", "3")
WORDS = ("alpha", "beta", "gamma")


@st.composite
def trees(draw: st.DrawFn) -> Node:
    children = []
    for label in draw(st.lists(st.sampled_from(LABELS), unique=True, max_size=3)):
        subs = draw(st.lists(st.sampled_from(SUBLABELS), unique=True, max_size=2))
        children.append(para(label, f"{label} {draw(st.sampled_from(WORDS))}.", 1,
                             *(para(s, f"{label}{s} {draw(st.sampled_from(WORDS))}.", 2)
                               for s in sorted(subs))))  # fmt: skip
    ordered = sorted(children, key=lambda node: LABELS.index(node.label))
    return with_lineages(Node("", "section", "§ 1.1 Test.", children=tuple(ordered)),
                         lineage_base(SECTION))  # fmt: skip


ACTIONS = (
    Action.REVISE, Action.ADD, Action.REMOVE, Action.RESERVE, Action.REDESIGNATE, Action.EDIT,
    Action.REVISE_TEXT,
)  # fmt: skip
PATHS = (*LABELS, *(f"{a}/{s}" for a in LABELS for s in SUBLABELS))


def _node_for(path: str, word: str) -> Node:
    label = path.rsplit("/", 1)[-1]
    return para(label, f"{path} {word} new.", path.count("/") + 1)


@st.composite
def ops(draw: st.DrawFn, existing: tuple[str, ...]) -> tuple[Op, Node | None]:
    """An operation, usually on a paragraph the section has (so most apply; some conflict)."""
    usual = draw(st.integers(0, 3)) > 0
    pool = existing if existing and usual else PATHS
    path = draw(st.sampled_from(pool))
    word = draw(st.sampled_from(WORDS))
    action = draw(st.sampled_from(ACTIONS))
    if action is Action.REDESIGNATE:
        other = draw(st.sampled_from([p for p in PATHS if p.count("/") == path.count("/")]))
        return Op(action, SECTION, pairs=((path, other),)), None
    if action is Action.EDIT:
        return Op(action, SECTION, path, edit=TextEdit(word, draw(st.sampled_from(WORDS)))), None
    if action in (Action.REVISE, Action.ADD, Action.REVISE_TEXT):
        node = _node_for(path, word)
        parent = path.rsplit("/", 1)[0] if "/" in path else None
        content = (
            quoted(node) if parent is None
            else quoted(Node(parent, PARAGRAPH, "* * *", marker=f"({parent})", level=1,
                             attrs=(("elided", "true"),), children=(node,)))
        )  # fmt: skip
        return Op(action, SECTION, path), content
    return Op(action, SECTION, path), None


@st.composite
def graphs(draw: st.DrawFn) -> tuple[Node, list[Edge], list[DelayEdge], date]:
    tree = draw(trees())
    existing = tuple(path for path, _ in tree.walk() if path)
    days = st.integers(min_value=-5, max_value=40).map(lambda n: BASE_DAY + timedelta(days=n))
    documents = draw(st.integers(min_value=1, max_value=4))
    edges: list[Edge] = []
    for doc in range(documents):
        published = draw(days)
        proposed = draw(st.integers(0, 5)) == 0
        effective = None if proposed else published + timedelta(days=draw(st.integers(0, 20)))
        for _ in range(draw(st.integers(min_value=1, max_value=4))):
            op, content = draw(ops(existing))
            edges.append(Edge(f"ed_{len(edges)}", f"fr:{doc}", len(edges), op, content,
                              effective, published, published))  # fmt: skip
    delays = []
    for number in range(draw(st.integers(min_value=0, max_value=2))):
        target = f"fr:{draw(st.integers(min_value=0, max_value=documents - 1))}"
        delays.append(DelayEdge(f"dl_{number}", "fr:delay", (target,), draw(days), draw(days)))
    late = BASE_DAY + timedelta(days=90)
    return tree, edges, delays, draw(st.one_of(days, st.just(late)))


def oracle(
    baseline: Node, edges: list[Edge], delays: list[DelayEdge], known_at: date, day: date
) -> Node | None:
    """The section on ``day``, rebuilt from scratch by replaying every edge in force by then.

    Written independently of ``derive``: no versions, no grouping by day; the latest-known delay
    is found by a plain scan.
    """

    def effective(edge: Edge) -> date | None:
        if edge.effective_on is None:
            return None
        known = [d for d in delays if d.recorded_at <= known_at and edge.doc_id in d.targets]
        if not known:
            return edge.effective_on
        return max(known, key=lambda d: (d.recorded_at, d.id, d.until)).until

    names = Lineages(lineage_base(SECTION))
    names.adopt(baseline)
    tree: Node | None = baseline
    live = []
    for item in edges:
        when = effective(item)
        if item.recorded_at <= known_at and when is not None and BASE_DAY < when <= day:
            live.append((when, item.published, item.doc_id, item.order, item))
    for *_, item in sorted(live, key=lambda row: row[:4]):
        with contextlib.suppress(ApplyError):  # a conflict leaves the section as it was
            tree = apply(tree, item, names)
    return tree


EXAMPLES = int(os.environ.get("INFORCE_GRAPH_EXAMPLES", "10000"))


@settings(max_examples=EXAMPLES, deadline=None, derandomize=True,
          suppress_health_check=[HealthCheck.too_slow])  # fmt: skip
@given(graphs())
def test_derivation_matches_the_oracle_on_random_graphs(
    graph: tuple[Node, list[Edge], list[DelayEdge], date],
) -> None:
    baseline, edges, delays, known_at = graph
    result = derive(
        {SECTION: baseline}, edges, delays,
        baseline_date=BASE_DAY, known_at=known_at, lineage_base=lineage_base,
    )  # fmt: skip
    versions = result.versions[SECTION]
    event(f"versions: {min(len(versions), 4)}{'+' if len(versions) >= 4 else ''}")
    event(f"conflicts: {'some' if result.conflicts else 'none'}")
    moved = any(result.effective.get(e.doc_id, e.effective_on) != e.effective_on for e in edges)
    event(f"delayed: {'yes' if moved else 'no'}")
    # The versions tile time from the baseline date: no gap, no overlap, each one different.
    assert versions[0].start == BASE_DAY
    assert versions[-1].end is None
    for earlier, later in pairwise(versions):
        assert earlier.end == later.start
        assert earlier.start < later.start
        assert content_key(earlier.tree) != content_key(later.tree)
    # The section can change only on an effective date (as published, or as delayed): check the
    # baseline date, each of those days and the day before it, and every version's first day.
    changes = {e.effective_on for e in edges if e.effective_on} | {d.until for d in delays}
    days = {BASE_DAY, *(v.start for v in versions)}
    days |= {d + timedelta(days=k) for d in changes for k in (-1, 0, 1)}
    for day in sorted(d for d in days if d >= BASE_DAY):
        version = result.at(SECTION, day)
        assert version is not None
        assert content_key(version.tree) == content_key(
            oracle(baseline, edges, delays, known_at, day)
        )
