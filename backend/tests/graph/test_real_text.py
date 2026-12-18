"""§ 1010.380 derived through three real rules, from committed API fixtures, checked against eCFR.

The fixtures and the start (eCFR as of 2024-01-01, as eCFR itself corrected it) are in
``tests.real_corpus``. Rules: 2024-23920 (public utility exemption, effective 2024-10-18),
2025-05199 (interim final rule, 2025-03-26) and 2026-16576 (2026-08-14). The derived section must
switch text on exactly those days and read as eCFR does on 2025-03-26 and 2026-08-14. The whole
corpus is checked the same way by ``inforce graph`` (eval/validity).
"""

from __future__ import annotations

from datetime import date

from inforce.graph.build import corrected, filled, heading_corrections, lineage_base
from inforce.graph.derive import derive
from inforce.graph.oracle import reading
from inforce.parse.document import ParsedDocument
from inforce.parse.tree import Clause, ClauseKind
from tests.real_corpus import KNOWN, START, ecfr, rules, start


def test_section_1010_380_through_three_rules_reads_as_ecfr() -> None:
    _, edges = rules()
    result = derive(
        {"1010.380": start()}, list(edges),
        baseline_date=START, known_at=KNOWN, lineage_base=lineage_base,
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
        assert reading(derived.tree) == reading(ecfr("1010.380", day))


def test_lineage_survives_the_redesignation_of_a_1_iv() -> None:
    """2025-05199 removes (a)(1)(iii) and redesignates (a)(1)(iv) as (a)(1)(iii): the clause at
    the new path is the old (iv), not a new clause."""
    before = start()
    _, edges = rules()
    only = [e for e in edges if e.doc_id == "fr:2025-05199"]
    result = derive(
        {"1010.380": before}, only, baseline_date=START, known_at=KNOWN, lineage_base=lineage_base
    )
    after = result.at("1010.380", date(2025, 3, 26))
    assert after is not None
    assert after.tree is not None
    old_iv, new_iii = before.find("a/1/iv"), after.tree.find("a/1/iii")
    assert old_iv is not None
    assert new_iii is not None
    assert new_iii.lineage == old_iv.lineage
    assert new_iii.text == old_iv.text


def test_the_publication_date_placeholder_reads_as_the_cfr_prints_it() -> None:
    """2021-01919 printed "[INSERT DATE OF PUBLICATION IN THE FEDERAL REGISTER]" in § 1010.821's
    table, where eCFR prints "January 28, 2021"; a citation of it was scored stale (2026-12-17)."""
    published = date(2021, 1, 28)
    text = "Penalties assessed on or after [Insert date of publication in the Federal Register]"
    assert filled(text, published) == "Penalties assessed on or after January 28, 2021"
    assert filled("[INSERT DATE 30 DAYS AFTER PUBLICATION]", published) == (
        "[INSERT DATE 30 DAYS AFTER PUBLICATION]"  # no date to read off: left as printed
    )


def test_a_correction_sets_the_far_right_heading_of_the_table_it_names() -> None:
    """2023-00943 printed "... on or after 1/19/2022" over § 1010.821's table; C1-2023-00943
    corrected it to "1/19/2023" when published (2023-02-03), as eCFR prints it from then. A
    citation of the corrected table was scored stale (2026-12-18)."""
    old, new = "Assessed on or after 1/19/2022", "Assessed on or after 1/19/2023"
    correction = Clause("", ClauseKind.DOCUMENT, "", children=[
        Clause("amdpar-1", ClauseKind.AMENDATORY_INSTRUCTION,
               "On page 3312, the far right heading in the table named “TABLE 1 OF § 1010.821—"
               "PENALTY ADJUSTMENT TABLE”, is corrected to read the following:"),
        Clause("sec/text-1", ClauseKind.TEXT, new),
    ])  # fmt: skip
    headings = heading_corrections(ParsedDocument("fr:C1", "fr_document", correction, [], "", ""))
    assert headings == [("TABLE 1 OF § 1010.821—PENALTY ADJUSTMENT TABLE", new)]
    title = "Table 1 of § 1010.821—Penalty Adjustment Table"
    table = Clause("t", ClauseKind.TABLE, f"{title} Citation {old} 5330(e) 9,966",
                   attrs={"title": title, "columns": ["Citation", old]})  # fmt: skip
    other = Clause("u", ClauseKind.TABLE, f"Other Citation {old}",
                   attrs={"title": "Other", "columns": ["Citation", old]})  # fmt: skip
    fixed = corrected(Clause("", ClauseKind.DOCUMENT, "", children=[table, other]), headings)
    assert fixed.children[0].text == f"{title} Citation {new} 5330(e) 9,966"
    assert fixed.children[0].attrs["columns"] == ["Citation", new]
    assert fixed.children[1] == other  # a table the correction does not name is left as printed
    assert table.attrs["columns"] == ["Citation", old]  # the parsed tree is not changed
