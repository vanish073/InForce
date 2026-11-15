"""Federal Register document parser (DESIGN §7.2 rule 9) on real fixtures and small inputs."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from functools import cache
from pathlib import Path

import pytest

from inforce.parse.fr_xml import FrDocumentTree, depretty, first_page_of, read_fr_document
from inforce.parse.tree import Clause, ClauseKind, outline

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
DOCUMENTS = sorted((FIXTURES / "api" / "fr" / "full_text").glob("*.xml"))
REGULATORY = {
    ClauseKind.REGTEXT,
    ClauseKind.AMENDATORY_INSTRUCTION,
    ClauseKind.SECTION,
    ClauseKind.PART,
    ClauseKind.AUTHORITY,
    ClauseKind.APPENDIX,
}


@cache
def tree(name: str) -> FrDocumentTree:
    return read_fr_document((FIXTURES / "api" / "fr" / "full_text" / f"{name}.xml").read_bytes())


def ancestors(root: Clause) -> dict[str, list[Clause]]:
    """Path → the clauses above it, root first."""
    found: dict[str, list[Clause]] = {}
    stack: list[tuple[Clause, list[Clause]]] = [(root, [])]
    while stack:
        clause, above = stack.pop()
        found[clause.path] = above
        stack.extend((child, [*above, clause]) for child in clause.children)
    return found


def test_every_fr_fixture_has_a_golden_outline() -> None:
    goldens = {p.stem for p in (FIXTURES / "golden" / "fr").glob("*.tsv")}
    assert goldens == {p.stem for p in DOCUMENTS}
    assert len(DOCUMENTS) >= 6


@pytest.mark.parametrize("xml", DOCUMENTS, ids=lambda p: p.stem)
def test_document_matches_its_golden_outline(xml: Path) -> None:
    golden = (FIXTURES / "golden" / "fr" / f"{xml.stem}.tsv").read_text(encoding="utf-8")
    assert outline(tree(xml.stem).root) == golden


@pytest.mark.parametrize("xml", DOCUMENTS, ids=lambda p: p.stem)
def test_no_text_is_lost_or_moved(xml: Path) -> None:
    result = tree(xml.stem)
    assert "".join(result.text.split()) == "".join(result.source_text.split())


@pytest.mark.parametrize("xml", DOCUMENTS, ids=lambda p: p.stem)
def test_paths_are_unique_and_fixtures_have_no_anomalies(xml: Path) -> None:
    result = tree(xml.stem)
    paths = [c.path for c in result.root.walk()]
    assert len(paths) == len(set(paths))
    assert result.anomalies == []


@pytest.mark.parametrize("xml", DOCUMENTS, ids=lambda p: p.stem)
def test_regulatory_text_never_sits_under_a_commentary_heading(xml: Path) -> None:
    above = ancestors(tree(xml.stem).root)
    for clause in tree(xml.stem).root.walk():
        if clause.kind in REGULATORY:
            kinds = {a.kind for a in above[clause.path]}
            assert ClauseKind.HEADING not in kinds, clause.path


def test_interim_final_rule_regulatory_text() -> None:
    result = tree("2025-05199")
    meta = result.meta
    assert meta["action_statement"] == "Interim final rule; request for comments."
    assert meta["dates_statement"].startswith("This rule is effective March 26, 2025.")
    assert meta["rin"] == "RIN 1506-AB49"
    assert meta["regtext_parts"] == ["1010"]
    assert meta["quoted_sections"] == ["1010.380"]
    assert meta["amendatory_instructions"] == 14
    numbers = [
        c.attrs.get("number")
        for c in result.root.walk()
        if c.kind is ClauseKind.AMENDATORY_INSTRUCTION
    ]
    assert numbers == ["1", "2", *"abcdefghijkl"]
    by_path = {c.path: c for c in result.root.walk()}
    section = "supplementary/regtext-2/sec-1010.380"
    assert by_path[section].attrs["identifier"] == "1010.380"
    # A revised paragraph gets the same relative path as the eCFR clause it replaces.
    revised = by_path[f"{section}/a/1/i"]
    assert revised.kind is ClauseKind.PARAGRAPH
    assert revised.text.startswith("Any entity that becomes a reporting company on or after March")
    # "(a) * * *": the stars stand for text left out, so the paragraph is marked partial.
    assert by_path[f"{section}/a"].text == "* * *"
    assert by_path[f"{section}/a"].attrs["elided"] is True
    assert "elided" not in revised.attrs
    assert by_path[f"{section}/c/2/xxiv"].heading == "Domestic entity"


def test_amendments_without_a_regtext_wrapper_are_still_regulatory_text() -> None:
    result = tree("2016-04880")  # a 2016 proposed rule: <AMDPAR> and <SECTION> inside <SUPLINF>
    assert result.meta["regtext_parts"] == []
    assert result.meta["quoted_sections"] == ["1010.306", "1010.350", "1010.420"]
    by_path = {c.path: c for c in result.root.walk()}
    assert by_path["supplementary/amdpar-3"].text == "3. Amend § 1010.350 as follows:"
    assert by_path["supplementary/sec-1010.350/f"].text == "* * *"
    assert by_path["supplementary/sec-1010.350/f/2"].heading == "Exemption"
    elision = by_path["supplementary/sec-1010.306/elision-1"]
    assert (elision.kind, elision.text) == (ClauseKind.ELISION, "")


def test_proposed_rule_without_regulatory_text() -> None:
    result = tree("2022-02593")
    kinds = {c.kind for c in result.root.walk()}
    assert not kinds & REGULATORY
    assert result.meta["amendatory_instructions"] == 0
    assert result.meta["quoted_sections"] == []
    assert result.meta["action_statement"].startswith("Advance notice of proposed rulemaking")


def test_correction_with_a_table() -> None:
    result = tree("C1-2019-21156")
    table = next(c for c in result.root.walk() if c.kind is ClauseKind.TABLE)
    assert table.attrs["title"] == "Table 1 of § 1010.821—Penalty Adjustment Table"
    assert table.attrs["columns"][0] == "U.S. Code citation"
    assert table.attrs["rows"][-1] == ["* * * * * * *"]
    assert result.meta["quoted_sections"] == ["1010.821"]


def test_appendix_is_regulatory_text_with_its_footnotes() -> None:
    result = tree("04-27739")
    appendix = next(c for c in result.root.walk() if c.kind is ClauseKind.APPENDIX)
    assert appendix.text == "APPENDIX C TO PART 103—INTERPRETIVE RULES"
    kinds = [c.kind for c in appendix.children]
    assert kinds.count(ClauseKind.FOOTNOTE) == 8
    assert ClauseKind.HEADING in kinds
    front = {c.path: c.text for c in result.root.walk() if c.kind is ClauseKind.FRONT_MATTER}
    assert front["preamble/agency_name"] == "DEPARTMENT OF THE TREASURY"
    assert "preamble/agency" in {c.path for c in result.root.walk()}  # the "AGENCY:" part


def test_pages_follow_the_print_page_markers() -> None:
    result = read_fr_document(
        (FIXTURES / "api" / "fr" / "full_text" / "2025-05199.xml").read_bytes(),
        first_page=13688,
    )
    assert result.root.attrs["page"] == 13688
    assert (result.meta["first_page"], result.meta["last_page"]) == (13688, 13697)
    pages = [c.attrs["page"] for c in result.root.walk() if "page" in c.attrs]
    assert pages == sorted(pages)  # document order never goes back a page


def test_first_page_of_a_citation() -> None:
    assert first_page_of("90 FR 13688") == 13688
    assert first_page_of(None) is None
    assert first_page_of("") is None


def test_depretty_removes_only_formatting_whitespace() -> None:
    # The API prints every element on its own line, indented by depth (here base 4, step 4). A
    # space the document had before an inline element stays; so does one after it.
    source = (
        '<RULE>\n    <P>\n        Text with \n        <E T="03">italic</E>\n'
        "         and a space kept.\n    </P>\n</RULE>"
    )
    root = ET.fromstring(source)
    depretty(root)
    assert "".join(root.itertext()) == "Text with italic and a space kept."


def test_depretty_leaves_unformatted_xml_alone() -> None:
    root = ET.fromstring("<RULE><P>One <E T='03'>two</E> three</P></RULE>")
    depretty(root)
    assert "".join(root.itertext()) == "One two three"


def test_marker_inside_an_italic_run_opens_the_paragraph() -> None:
    # The Federal Register prints italic markers with the parentheses inside the run, "*(1)*",
    # where eCFR has "(*1*)". Both are the fifth level, under (A).
    xml = (
        "<RULE><SUPLINF><SECTION><SECTNO>§ 1010.380</SECTNO><SUBJECT>Reports.</SUBJECT>"
        "<P>(d) <E T='03'>Contents.</E></P><P>(1) <E T='03'>In general.</E></P>"
        "<P>(i) Each report:</P><P>(A) For an entity:</P>"
        "<P><E T='03'>(1)</E> Its name.</P></SECTION></SUPLINF></RULE>"
    ).encode()
    result = read_fr_document(xml)
    assert result.anomalies == []
    paragraphs = [c for c in result.root.walk() if c.kind is ClauseKind.PARAGRAPH]
    prefix = "supplementary/sec-1010.380/"
    expected = ["d", "d/1", "d/1/i", "d/1/i/A", "d/1/i/A/1"]
    assert [c.path.removeprefix(prefix) for c in paragraphs] == expected
    assert (paragraphs[-1].level, paragraphs[-1].text) == (5, "Its name.")
    assert paragraphs[0].heading == "Contents"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"<!DOCTYPE RULE><RULE/>", "DOCTYPE"),
        (b"<NOTICE><P>x</P></NOTICE>", "RULE"),
    ],
)
def test_bad_input_is_rejected(data: bytes, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        read_fr_document(data)
