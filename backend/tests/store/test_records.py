"""Rows of ``documents`` and ``clause_versions`` built from real fixtures."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

import pytest

from inforce.domain.ids import clause_version_id, text_sha
from inforce.ingest.store import Catalog, RawStore
from inforce.parse.document import ParsedDocument, parse_record
from inforce.parse.quality import measure
from inforce.store.records import (
    CLAUSE_ON_INSERT,
    clause_lineage_id,
    clause_records,
    document_lineage_id,
    document_record,
)

BOI_IFR = "fr:2025-05199"
CDD_2016 = "ecfr:31/1010.230@2016-12-23"
CDD_2017 = "ecfr:31/1010.230@2017-09-28"


@cache
def catalog(root: Path) -> dict[str, dict[str, Any]]:
    return {r["_id"]: r for r in Catalog(root).documents}


def parsed(root: Path, doc_id: str) -> ParsedDocument:
    record = catalog(root)[doc_id]
    return parse_record(record, RawStore(root).get(record["sha256"]))


def full_record(root: Path, doc_id: str) -> dict[str, Any]:
    document = parsed(root, doc_id)
    return document_record(catalog(root)[doc_id], document, measure(document))


def test_section_version_document_row(fixture_corpus: Path) -> None:
    row = full_record(fixture_corpus, "ecfr:31/1010.100@2016-12-23")
    assert row["_id"] == "ecfr:31/1010.100@2016-12-23"
    assert (row["source_kind"], row["kind"]) == ("ecfr_section_version", "section")
    assert row["citation"] == "31 CFR 1010.100"
    assert row["lineage_id"] == "ecfr:31/1010.100"
    assert row["version_label"] == "2016-12-23"
    # Two issues of the same version: published (known) from the first one.
    assert row["ecfr"]["issue_dates"] == ["2016-12-30", "2023-04-10"]
    assert row["published_on"] == "2016-12-30"
    assert (row["effective_from"], row["effective_basis"]) == ("2016-12-23", "ecfr_version_date")
    assert row["cfr_refs"] == [{"title": "31", "part": "1010", "section": "1010.100"}]
    assert row["source"]["url"].endswith("section=1010.100")
    assert row["parse"]["status"] == "parsed"


def test_real_section_row_carries_its_parse_quality(fixture_corpus: Path) -> None:
    row = full_record(fixture_corpus, "ecfr:31/1010.380@2024-01-01")
    info = row["parse"]
    assert info["text_preserved"] is True
    assert info["quality"]["coverage"] == 1.0
    assert info["quality"]["anomalies"] == {"duplicate_or_backwards": 1, "unclosed_marker": 2}
    assert [a["path"] for a in info["anomalies"]] == ["a/1/ii~2", "d/1/i/C/2", "d/2/ii/C/3"]
    assert row["ecfr"]["heading"] == "Reports of beneficial ownership information."


def test_placeholder_is_flagged(fixture_corpus: Path) -> None:
    row = full_record(fixture_corpus, "ecfr:31/1010.380@2022-09-30")
    assert row["parse"]["placeholder"] is True


def test_federal_register_document_row(fixture_corpus: Path) -> None:
    row = full_record(fixture_corpus, BOI_IFR)
    assert (row["kind"], row["citation"], row["version_label"]) == (
        "interim_final_rule", "90 FR 13688", "90 FR 13688",
    )  # fmt: skip
    assert (row["published_on"], row["effective_from"]) == ("2025-03-26", "2025-03-26")
    assert row["effective_basis"] == "fr_effective_on"
    assert row["lineage_id"] == BOI_IFR
    assert row["cfr_refs"] == [{"title": "31", "part": "1010"}]
    fr = row["fr"]
    assert fr["document_number"] == "2025-05199"
    assert fr["dates_statement"].startswith("This rule is effective March 26, 2025.")
    assert fr["quoted_sections"] == ["1010.380"]
    assert (fr["first_page"], fr["last_page"]) == (13688, 13697)
    assert row["ecfr"] is None


def test_rows_without_text_and_failed_rows(fixture_corpus: Path) -> None:
    records = catalog(fixture_corpus)
    removed = document_record(records["ecfr:31/1010.655@2020-08-10"])
    assert removed["parse"] == {
        "status": "no_text", "error": None, "placeholder": False, "text_sha": None,
        "text_preserved": None, "quality": None, "anomalies": [],
    }  # fmt: skip
    assert removed["ecfr"]["removed"] is True
    failed = document_record(records[CDD_2016], error="ValueError: broken")
    assert (failed["parse"]["status"], failed["parse"]["error"]) == ("failed", "ValueError: broken")


def test_every_document_row_has_the_same_fields(fixture_corpus: Path) -> None:
    # The loader $sets every field it owns on every load, so no stale value can survive a reload.
    shapes = set()
    parse_shapes = set()
    for doc_id, record in catalog(fixture_corpus).items():
        has_text = "sha256" in record
        row = full_record(fixture_corpus, doc_id) if has_text else document_record(record)
        shapes.add(tuple(row))
        parse_shapes.add(tuple(row["parse"]))
    assert len(shapes) == 1
    assert len(parse_shapes) == 1


def test_proposed_rules_and_parts_listed_as_blank() -> None:
    record = {
        "_id": "fr:E8-25550", "source_kind": "fr_document", "kind": "proposed_rule",
        "document_number": "E8-25550", "citation": "73 FR 66414", "title": "Transfer  of\nrules",
        "publication_date": "2008-11-07", "effective_on": None,
        "cfr_references": [{"title": "31", "part": ""}, {"title": "31", "part": "103"},
                           {"title": "31", "part": "103"}],
    }  # fmt: skip
    row = document_record(record)
    assert (row["effective_from"], row["effective_basis"]) == (None, None)
    assert row["cfr_refs"] == [{"title": "31", "part": "103"}]
    assert row["title"] == "Transfer of rules"
    assert row["fr"]["cfr_references"] == record["cfr_references"]  # the source list, unchanged


def test_unknown_kinds_are_rejected() -> None:
    with pytest.raises(ValueError, match="notice_of_something"):
        document_record({"_id": "x", "source_kind": "fr_document", "kind": "notice_of_something"})


@pytest.mark.parametrize("doc_id", [CDD_2016, "ecfr:31/1010.380@2024-01-01", BOI_IFR])
def test_clause_rows_form_the_tree_in_document_order(fixture_corpus: Path, doc_id: str) -> None:
    document = parsed(fixture_corpus, doc_id)
    rows = clause_records(document, document_lineage_id(catalog(fixture_corpus)[doc_id]))
    clauses = list(document.clauses())
    assert len(rows) == len(clauses)
    assert [r["order"] for r in rows] == list(range(len(rows)))
    assert [r["path"] for r in rows] == [c.path for c in clauses]
    by_id = {r["_id"]: r for r in rows}
    assert len(by_id) == len(rows)
    root = rows[0]
    assert (root["path"], root["parent_id"], root["depth"]) == ("", None, 0)
    for row, clause in zip(rows[1:], clauses[1:], strict=True):
        parent = by_id[row["parent_id"]]
        assert parent["order"] < row["order"]  # a parent comes before its children
        assert row["depth"] == parent["depth"] + 1
        assert row["_id"] == clause_version_id(doc_id, row["path"], text_sha(row["text"]))
        start, end = row["span"]["char_start"], row["span"]["char_end"]
        assert document.text[start:end] == clause.line()
        assert row["doc_id"] == doc_id
        assert "validity" not in row  # owned by the derivation; set only on insert
    assert set(CLAUSE_ON_INSERT) == {"validity", "first_recorded_at"}


def test_clause_lineage_is_shared_across_versions_of_a_section(fixture_corpus: Path) -> None:
    def lineages(doc_id: str) -> dict[str, str]:
        document = parsed(fixture_corpus, doc_id)
        rows = clause_records(document, document_lineage_id(catalog(fixture_corpus)[doc_id]))
        return {r["path"]: r["lineage_id"] for r in rows}

    old, new = lineages(CDD_2016), lineages(CDD_2017)
    shared = set(old) & set(new)
    assert "b/1" in shared
    assert all(old[path] == new[path] for path in shared)
    assert old["b/1"] == clause_lineage_id("ecfr:31/1010.230", "b/1")
    # Different documents, so different clause version ids even where the text is the same.
    assert clause_version_id(CDD_2016, "b/1", "x") != clause_version_id(CDD_2017, "b/1", "x")


def test_rows_are_deterministic(fixture_corpus: Path) -> None:
    first = clause_records(parsed(fixture_corpus, BOI_IFR), BOI_IFR)
    second = clause_records(parsed(fixture_corpus, BOI_IFR), BOI_IFR)
    assert first == second
    assert [list(r) for r in first] == [list(r) for r in second]  # key order too
    assert full_record(fixture_corpus, BOI_IFR) == full_record(fixture_corpus, BOI_IFR)
