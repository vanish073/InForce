"""The derivation as rows, with bitemporal timelines, and their idempotent store writes."""

from __future__ import annotations

from datetime import date
from typing import Any

from inforce.graph.derive import DelayEdge, Edge
from inforce.graph.instructions import Action, Op
from inforce.graph.materialize import knowledge_points, materialize, write_rows
from inforce.graph.sections import ELISION, PARAGRAPH, Node, with_lineages
from inforce.store.base import MemoryStore
from inforce.store.schema import DERIVED_CLAUSES, EDGES, SECTION_VERSIONS

BASE_DAY = date(2016, 12, 23)
SECTION = "1.1"
EFFECTIVE = date(2024, 1, 1)


def lineage_base(section: str):  # type: ignore[no-untyped-def]
    return lambda path: f"{section}:{path}"


def para(label: str, text: str, level: int, *children: Node) -> Node:
    return Node(label, PARAGRAPH, text, marker=f"({label})", level=level, children=children)


BASELINE = with_lineages(
    Node("", "section", "§ 1.1 Test.", children=(
        para("a", "A.", 1, para("1", "A1.", 2)), para("b", "B.", 1),
    )),
    lineage_base(SECTION),
)  # fmt: skip


def quoted(node: Node) -> Node:
    return Node("", "section", "§ 1.1 Test.", children=(Node("elision-1", ELISION, ""), node))


def revise_b(number: int, text: str, published: date, doc: str) -> Edge:
    return Edge(
        id=f"ed_{number}", doc_id=doc, order=number, op=Op(Action.REVISE, SECTION, "b"),
        content=quoted(para("b", text, 1)), effective_on=EFFECTIVE, published=published,
        recorded_at=published, quote=f"Revise paragraph (b) ({number}).",
        instruction=f"supplementary/regtext-1/amdpar-{number}",
    )  # fmt: skip


FIRST = revise_b(1, "B, as first published.", date(2022, 9, 30), "fr:first")
SECOND = revise_b(2, "B, as revised before it took effect.", date(2023, 11, 30), "fr:second")


def rows(edges: list[Edge], delays: list[DelayEdge] | None = None) -> Any:
    return materialize(
        {SECTION: BASELINE}, edges, delays or [], {},
        baseline_date=BASE_DAY, lineage_base=lineage_base,
    )  # fmt: skip


def by_text(clauses: list[dict[str, Any]], text: str) -> dict[str, Any]:
    (row,) = [row for row in clauses if row["text"] == text]
    return row


def valid(row: dict[str, Any]) -> list[tuple[str, Any]]:
    return [(r["recorded_at"], r["valid"]) for r in row["validity"]]


def test_knowledge_points_are_the_days_something_new_was_recorded() -> None:
    assert knowledge_points([FIRST, SECOND], [], BASE_DAY) == [
        BASE_DAY, date(2022, 9, 30), date(2023, 11, 30),
    ]  # fmt: skip


def test_a_revision_ends_one_clause_row_and_starts_one_with_the_same_lineage() -> None:
    result = rows([FIRST])
    old = by_text(result.clauses, "B.")
    new = by_text(result.clauses, "B, as first published.")
    assert old["lineage_id"] == new["lineage_id"] == f"{SECTION}:b"
    assert valid(old) == [
        ("2016-12-23", {"from": "2016-12-23", "until": None}),
        ("2022-09-30", {"from": "2016-12-23", "until": "2024-01-01"}),
    ]
    assert valid(new) == [("2022-09-30", {"from": "2024-01-01", "until": None})]
    assert new["validity"][0]["witness"] == ["ed_1"]
    # Every other clause goes on: one row each, never revised.
    for text in ("§ 1.1 Test.", "A.", "A1."):
        assert valid(by_text(result.clauses, text)) == [
            ("2016-12-23", {"from": "2016-12-23", "until": None}),
        ]


def test_what_was_known_is_kept_when_a_later_rule_changes_it() -> None:
    """A rule published before the first took effect replaces its text: the first text is then
    known never to have been in force, from the day the second was published."""
    result = rows([FIRST, SECOND])
    first = by_text(result.clauses, "B, as first published.")
    second = by_text(result.clauses, "B, as revised before it took effect.")
    assert valid(first) == [
        ("2022-09-30", {"from": "2024-01-01", "until": None}),
        ("2023-11-30", None),
    ]
    assert first["validity"][1]["witness"] == ["ed_2"]
    assert valid(second) == [("2023-11-30", {"from": "2024-01-01", "until": None})]
    versions = {row["_id"].split("~")[0]: row for row in result.section_versions}
    assert set(versions) == {"derived:31/1.1@2016-12-23", "derived:31/1.1@2024-01-01"}


def test_a_delay_moves_a_version_from_the_day_it_is_recorded() -> None:
    delay = DelayEdge("dl_1", "fr:delay", ("fr:first",), date(2028, 1, 1), date(2023, 6, 1),
                      quote="The effective date is delayed until January 1, 2028.")  # fmt: skip
    result = rows([FIRST], [delay])
    new = by_text(result.clauses, "B, as first published.")
    assert valid(new) == [
        ("2022-09-30", {"from": "2024-01-01", "until": None}),
        ("2023-06-01", {"from": "2028-01-01", "until": None}),
    ]
    (delay_row,) = [row for row in result.edges if row["type"] == "delays"]
    assert delay_row["dst"] == {"doc_id": "fr:first", "path": None}
    assert delay_row["evidence"]["quote"].startswith("The effective date is delayed")


def test_edge_rows_carry_type_evidence_and_source() -> None:
    (row,) = rows([FIRST]).edges
    assert row["type"] == "amends_substitute"
    assert row["status"] == "asserted"
    assert row["src"] == {"doc_id": "fr:first", "path": "supplementary/regtext-1/amdpar-1"}
    assert row["dst"] == {"doc_id": "ecfr:31/1.1", "path": "b"}
    assert row["effective_on"] == "2024-01-01"
    assert row["recorded_at"] == "2022-09-30"


def test_section_versions_list_their_clauses_in_order() -> None:
    result = rows([FIRST])
    clauses = {row["_id"]: row for row in result.clauses}
    later = next(r for r in result.section_versions if r["start"] == "2024-01-01")
    assert [clauses[c]["path"] for c in later["clause_ids"]] == ["", "a", "a/1", "b"]


def test_writing_twice_changes_nothing_and_stale_rows_go() -> None:
    store = MemoryStore()
    write_rows(store, rows([FIRST, SECOND]))
    again = write_rows(store, rows([FIRST, SECOND]))
    assert all(stats.changed == 0 for stats in again.values())
    fewer = write_rows(store, rows([FIRST]))
    assert fewer[EDGES].deleted == 1
    assert fewer[DERIVED_CLAUSES].deleted >= 1
    assert store.ids(SECTION_VERSIONS) == {r["_id"] for r in rows([FIRST]).section_versions}


def test_writing_to_mongodb_is_idempotent_too(mongo_store: Any) -> None:
    mongo_store.ensure_indexes()
    write_rows(mongo_store, rows([FIRST, SECOND]))
    again = write_rows(mongo_store, rows([FIRST, SECOND]))
    assert all(stats.changed == 0 for stats in again.values())
    fewer = write_rows(mongo_store, rows([FIRST]))
    assert fewer[EDGES].deleted == 1
    assert mongo_store.ids(DERIVED_CLAUSES) == {r["_id"] for r in rows([FIRST]).clauses}
