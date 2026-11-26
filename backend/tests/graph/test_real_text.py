"""§ 1010.380 derived through three real rules, from committed API fixtures, checked against eCFR.

Start: eCFR's § 1010.380 as of 2024-01-01, without the paragraph eCFR compiled twice that day
(``a/1/ii~2``, which eCFR removed on its own on 2024-08-06; SOURCES.md §2.2). Rules: 2024-23920
(public utility exemption, effective 2024-10-18), 2025-05199 (interim final rule, 2025-03-26) and
2026-16576 (2026-08-14). The derived section must switch text on exactly those days and read as
eCFR does on 2025-03-26 and 2026-08-14.
The whole corpus is checked the same way by ``inforce graph`` (eval/validity).
"""

from __future__ import annotations

from datetime import date
from typing import Any

from inforce.graph.build import document_edges, ecfr_version, fr_document, lineage_base
from inforce.graph.derive import derive
from inforce.graph.oracle import reading
from inforce.graph.sections import Node, remove
from inforce.parse.document import parse_record
from tests.ingest.api_fixtures import fixture_bytes

START = date(2024, 1, 1)
RULES = {
    "2024-23920": ("89 FR 83782", "rule", "2024-10-18", None),
    "2025-05199": ("90 FR 13688", "interim_final_rule", "2025-03-26", "2025-03-26"),
    "2026-16576": ("91 FR 52508", "rule", "2026-08-14", "2026-08-14"),
}


def ecfr(day: str) -> Node:
    record: dict[str, Any] = {
        "_id": f"ecfr:31/1010.380@{day}", "source_kind": "ecfr_section_version",
        "citation": "31 CFR 1010.380", "version_date": day, "removed": False,
    }  # fmt: skip
    version = ecfr_version(
        record, parse_record(record, fixture_bytes(f"ecfr/full/1010.380@{day}.xml"))
    )
    assert version.tree is not None
    return version.tree


def start() -> Node:
    """eCFR as of 2024-01-01 as eCFR corrected it (see the module docstring)."""
    return remove(ecfr("2024-01-01"), "a/1/ii~2")


def test_section_1010_380_through_three_rules_reads_as_ecfr() -> None:
    edges = []
    for number, (citation, kind, published, api_effective) in RULES.items():
        record: dict[str, Any] = {
            "_id": f"fr:{number}", "source_kind": "fr_document", "citation": citation,
            "kind": kind, "publication_date": published, "effective_on": api_effective,
            "cfr_references": [{"title": 31, "part": "1010"}],
        }  # fmt: skip
        parsed = parse_record(record, fixture_bytes(f"fr/full_text/{number}.xml"))
        edges += document_edges(fr_document(record, parsed), parsed)
    result = derive(
        {"1010.380": start()}, edges,
        baseline_date=START, known_at=date(2026, 11, 26), lineage_base=lineage_base,
    )  # fmt: skip
    assert result.conflicts == []
    versions = result.versions["1010.380"]
    assert [v.start for v in versions] == [
        START, date(2024, 10, 18), date(2025, 3, 26), date(2026, 8, 14),
    ]  # fmt: skip
    for version in versions[1:]:
        assert version.witnesses  # every switch is explained by the edges that made it
    for day in ("2025-03-26", "2026-08-14"):
        derived = result.at("1010.380", date.fromisoformat(day))
        assert derived is not None
        assert reading(derived.tree) == reading(ecfr(day))


def test_lineage_survives_the_redesignation_of_a_1_iv() -> None:
    """2025-05199 removes (a)(1)(iii) and redesignates (a)(1)(iv) as (a)(1)(iii): the clause at
    the new path is the old (iv), not a new clause."""
    before = start()
    record: dict[str, Any] = {
        "_id": "fr:2025-05199", "source_kind": "fr_document", "citation": "90 FR 13688",
        "kind": "interim_final_rule", "publication_date": "2025-03-26",
        "effective_on": "2025-03-26", "cfr_references": [],
    }  # fmt: skip
    parsed = parse_record(record, fixture_bytes("fr/full_text/2025-05199.xml"))
    result = derive(
        {"1010.380": before}, document_edges(fr_document(record, parsed), parsed),
        baseline_date=START, known_at=date(2026, 11, 26), lineage_base=lineage_base,
    )  # fmt: skip
    after = result.at("1010.380", date(2025, 3, 26))
    assert after is not None
    assert after.tree is not None
    old_iv, new_iii = before.find("a/1/iv"), after.tree.find("a/1/iii")
    assert old_iv is not None
    assert new_iii is not None
    assert new_iii.lineage == old_iv.lineage
    assert new_iii.text == old_iv.text
