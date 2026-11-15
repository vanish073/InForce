"""Parse-quality measures and the report (DESIGN §7.3)."""

from __future__ import annotations

from pathlib import Path

from inforce.parse.document import ParsedDocument, parse_record
from inforce.parse.quality import (
    COVERAGE_TARGET,
    QualityRow,
    anomaly_rows,
    build_report,
    measure,
    render_markdown,
    summarise,
)
from inforce.parse.tree import Anomaly, Clause, ClauseKind, layout

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "api"


def section(name: str) -> ParsedDocument:
    identifier = name.split("@")[0]
    record = {"_id": f"ecfr:31/{name}", "source_kind": "ecfr_section_version",
              "citation": f"31 CFR {identifier}"}  # fmt: skip
    return parse_record(record, (FIXTURES / "ecfr" / "full" / f"{name}.xml").read_bytes())


def synthetic(*children: Clause, source: str) -> ParsedDocument:
    root = Clause("", ClauseKind.DOCUMENT, "", children=list(children))
    return ParsedDocument("x:1", "fr_document", root, [], layout(root), source)


def test_real_section_is_fully_covered() -> None:
    row = measure(section("1010.380@2024-01-01"))
    assert row.text_preserved
    assert row.coverage == 1.0
    assert 0.9 < row.in_paragraphs < 1.0  # all but the heading and trailing citations
    assert row.anomalies == {"duplicate_or_backwards": 1, "unclosed_marker": 2}
    assert row.max_depth == 6  # d/1/i/C/2/i: a sixth-level paragraph under the section
    assert row.empty_clauses == 0


def test_placeholder_section() -> None:
    row = measure(section("1010.380@2022-09-30"))
    assert row.placeholder
    assert row.in_paragraphs == 0.0


def test_unrecognised_text_lowers_coverage_and_empty_leaves_are_counted() -> None:
    document = synthetic(
        Clause("p-1", ClauseKind.TEXT, "abcdef"),
        Clause("text-1", ClauseKind.OTHER, "ghij"),
        Clause("p-2", ClauseKind.TEXT, ""),  # an empty <P/>
        Clause("stars-1", ClauseKind.ELISION, ""),  # empty by nature: not counted
        source="abcdef ghij",
    )
    row = measure(document)
    assert row.chars == 10
    assert row.coverage == 0.6
    assert row.empty_clauses == 1
    assert row.text_preserved


def test_lost_text_is_reported() -> None:
    row = measure(synthetic(Clause("p-1", ClauseKind.TEXT, "abc"), source="abc def"))
    assert not row.text_preserved
    assert summarise([row])["passed"] is False


def row(doc_id: str, coverage: float, kind: str = "ecfr_section_version") -> QualityRow:
    return QualityRow(doc_id, kind, 100, coverage, 0.5, 3, 1, 0, {}, True, False)


def test_summary_applies_the_median_target() -> None:
    passing = [row("a", 1.0), row("b", 0.99), row("c", 0.5)]
    assert summarise(passing)["median_coverage"] == 0.99
    assert summarise(passing)["passed"] is True
    failing = [row("a", 1.0), row("b", 0.97), row("c", 0.5)]
    assert summarise(failing)["passed"] is False
    assert summarise([])["passed"] is False
    assert COVERAGE_TARGET == 0.98


def test_report_is_sorted_and_renders() -> None:
    document = section("1010.380@2024-01-01")
    rows = [row("z", 1.0, "fr_document"), measure(document)]
    report = build_report(rows, anomaly_rows(document), corpus={"manifest_records": 2})
    assert [r["doc_id"] for r in report["documents"]] == ["ecfr:31/1010.380@2024-01-01", "z"]
    assert [a["path"] for a in report["anomalies"]] == ["a/1/ii~2", "d/1/i/C/2", "d/2/ii/C/3"]
    by_kind = report["summary"]["by_source_kind"]
    assert by_kind["fr_document"]["documents"] == 1
    assert by_kind["ecfr_section_version"]["anomalies"]["unclosed_marker"] == 2
    text = render_markdown(report)
    assert "| `ecfr:31/1010.380@2024-01-01` | `unclosed_marker` | `d/1/i/C/2` |" in text
    assert "**pass**" in text


def test_anomaly_rows_carry_the_document() -> None:
    document = synthetic(Clause("p-1", ClauseKind.TEXT, "a"), source="a")
    document.anomalies.append(Anomaly("loose_text", 3, "p-1", "kept"))
    assert anomaly_rows(document) == [
        {"doc_id": "x:1", "kind": "loose_text", "block": 3, "path": "p-1", "detail": "kept"}
    ]
