from __future__ import annotations

import pytest

from inforce.parse.ecfr_xml import Block, BlockKind, SectionXml, read_section_xml
from inforce.parse.markers import ITALIC_CLOSE, ITALIC_OPEN, strip_sentinels
from inforce.parse.tree import (
    ClauseKind,
    ParsedSection,
    has_elision,
    parse_section,
    text_preserved,
)


def xml(*blocks: str, head: str = "§ 1.1 Test section.") -> bytes:
    body = "\n".join(blocks)
    return f'<DIV8 N="1.1" TYPE="SECTION"><HEAD>{head}</HEAD>\n{body}\n</DIV8>'.encode()


def p(text: str) -> str:
    return f"<P>{text}</P>"


def parse(*blocks: str, prefer_deeper: bool = True) -> ParsedSection:
    section = read_section_xml(xml(*blocks))
    parsed = parse_section(section, prefer_deeper=prefer_deeper)
    assert text_preserved(parsed, section)  # every test also checks no text is lost or moved
    for clause in parsed.clauses():  # and that every span points at the clause's own line
        start, end = clause.span
        assert parsed.text[start:end] == clause.line()
    return parsed


def paths(parsed: ParsedSection) -> list[str]:
    return [c.path for c in parsed.clauses() if c.kind is ClauseKind.PARAGRAPH]


def kinds(parsed: ParsedSection) -> list[str]:
    return [a.kind for a in parsed.anomalies]


# -- the (i) ambiguity -----------------------------------------------------------------------------

A_TO_G = [p(f"({c}) {c.upper()}.") for c in "abcdefg"]  # so that (h) does not open with a gap


def test_i_after_h_is_the_letter() -> None:
    parsed = parse(p("(g) G."), p("(h) H."), p("(i) I."), p("(j) J."))
    assert paths(parsed) == ["g", "h", "i", "j"]
    assert parsed.find("i").level == 1


def test_i_after_a_number_is_roman() -> None:
    parsed = parse(p("(a) A."), p("(1) One."), p("(i) Roman one."), p("(ii) Roman two."))
    assert paths(parsed) == ["a", "a/1", "a/1/i", "a/1/ii"]
    assert parsed.find("a/1/i").level == 3


def test_later_paragraphs_settle_an_early_ambiguity_towards_roman() -> None:
    # After (h)(1), "(i)" could be the letter (sibling of h) or roman one (child of 1).
    # The following "(ii)" only fits the roman reading.
    parsed = parse(*A_TO_G, p("(h) H."), p("(1) One."), p("(i) Ambiguous."), p("(ii) Two."))
    assert paths(parsed)[-4:] == ["h", "h/1", "h/1/i", "h/1/ii"]
    assert parsed.anomalies == []


def test_later_paragraphs_settle_an_early_ambiguity_towards_the_letter() -> None:
    # Same start, but "(j)" follows: only the letter reading continues.
    parsed = parse(*A_TO_G, p("(h) H."), p("(1) One."), p("(i) Ambiguous."), p("(j) J."))
    assert paths(parsed)[-4:] == ["h", "h/1", "i", "j"]
    assert parsed.anomalies == []


def test_doubled_letter_ii_after_hh() -> None:
    letters = [chr(c) for c in range(ord("a"), ord("z") + 1)] + [c * 2 for c in "abcdefgh"]
    blocks = [p(f"({x}) Definition {x}.") for x in letters] + [p("(ii) Originator.")]
    parsed = parse(*blocks)
    clause = parsed.find("ii")
    assert (clause.level, clause.ordinal) == (1, 35)
    assert parsed.anomalies == []


def test_a_true_tie_is_broken_towards_the_deeper_reading_and_only_then() -> None:
    # Nothing after "(i)" decides between the letter and roman one: a genuine tie.
    blocks = (*A_TO_G, p("(h) H."), p("(1) One."), p("(i) Last."))
    assert paths(parse(*blocks))[-3:] == ["h", "h/1", "h/1/i"]
    assert paths(parse(*blocks, prefer_deeper=False))[-3:] == ["h", "h/1", "i"]
    assert parse(*blocks).anomalies == []


# -- markers, headings, text -----------------------------------------------------------------------


def test_heading_between_markers_splits_text_between_clauses() -> None:
    parsed = parse(p("(h) <I>Exemptions.</I> (1) Covered institutions are exempt."))
    h, one = parsed.find("h"), parsed.find("h/1")
    assert (h.heading, h.text) == ("Exemptions", "Exemptions.")
    assert (one.heading, one.text) == (None, "Covered institutions are exempt.")


def test_em_dash_heading() -> None:
    parsed = parse(p("(2) <I>Check casher</I>—(i) <I>In general.</I> A person that accepts."))
    assert parsed.find("2").heading == "Check casher"
    assert parsed.find("2/i").heading == "In general"
    assert parsed.find("2/i").text == "In general. A person that accepts."


def test_italic_levels_five_and_six() -> None:
    parsed = parse(
        p("(a) A."), p("(1) One."), p("(i) Roman."), p("(A) Upper."),
        p("(<I>1</I>) Italic one."), p("(<I>i</I>) Italic roman."), p("(<I>ii</I>) Two."),
    )  # fmt: skip
    assert paths(parsed)[-3:] == ["a/1/i/A/1", "a/1/i/A/1/i", "a/1/i/A/1/ii"]
    assert parsed.find("a/1/i/A/1/i").level == 6


def test_unclosed_marker_keeps_its_place_and_is_reported() -> None:
    parsed = parse(
        p("(a) A."), p("(1) One."), p("(i) Roman."), p("(A) Upper."),
        p("(<I>1</I>) One."), p("(<I>2</I> Two, typo."),
    )  # fmt: skip
    assert parsed.find("a/1/i/A/2").marker == "(2"
    assert kinds(parsed) == ["unclosed_marker"]


def test_unmarked_paragraphs_are_text_clauses() -> None:
    parsed = parse(p("Introductory text."), p("(a) A."), p("Continuation of (a)."))
    assert [c.path for c in parsed.root.children] == ["text-1", "a"]
    assert parsed.find("a/text-1").text == "Continuation of (a)."


# -- anomalies are recorded, never fatal -----------------------------------------------------------


def test_gap_is_recorded() -> None:
    parsed = parse(p("(a) A."), p("(c) C."))
    assert paths(parsed) == ["a", "c"]
    assert kinds(parsed) == ["sequence_gap"]


def test_duplicate_gets_a_unique_path() -> None:
    parsed = parse(p("(a) A."), p("(1) One."), p("(1) One again."))
    assert paths(parsed) == ["a", "a/1", "a/1~2"]
    assert kinds(parsed) == ["duplicate_or_backwards"]


def test_marker_that_fits_nowhere_becomes_text() -> None:
    # (A) can only open by skipping levels 2 and 3; "(2)" is then shallower than (A) and level 2
    # is not open anywhere, so no structural reading exists.
    parsed = parse(p("(a) A."), p("(A) Upper under a."), p("(2) Lost number."))
    assert kinds(parsed) == ["skipped_level", "marker_read_as_text"]
    assert parsed.find("a/A/text-1").text == "(2) Lost number."


# -- non-paragraph blocks and document order -------------------------------------------------------


def test_mid_section_blocks_attach_where_they_occur_and_order_is_kept() -> None:
    parsed = parse(
        p("(a) A."), p("(1) Cites a footnote.<SU>1</SU>"),
        "<FTNT><P><SU>1</SU> The footnote.</P></FTNT>",
        p("(2) Still under (a)."), p("(b) B."),
        '<CITA TYPE="N">[75 FR 65812, Oct. 26, 2010]</CITA>',
    )  # fmt: skip
    assert parsed.find("a/1/footnote-1").kind is ClauseKind.FOOTNOTE
    assert parsed.find("citation-1").kind is ClauseKind.CITATION  # trailing: section level
    assert paths(parsed) == ["a", "a/1", "a/2", "b"]


def test_block_level_children_are_separated_by_spaces() -> None:
    parsed = parse(
        p("(a) A."), "<EXAMPLE><HED>Example.</HED><PSPACE>B gives D money.</PSPACE></EXAMPLE>"
    )
    assert parsed.find("example-1").text == "Example. B gives D money."


def test_placeholder_section() -> None:
    section = read_section_xml(
        b'<DIV8 N="1010.380" TYPE="SECTION"><HEAD>1010.380 xxx</HEAD>'
        b'<XREF ID="20220930" REFID="25">Link to an amendment published at 87 FR 59591.</XREF>'
        b"</DIV8>"
    )
    parsed = parse_section(section)
    assert parsed.placeholder
    assert [c.kind for c in parsed.root.children] == [ClauseKind.AMENDMENT_LINK]


def test_title_strips_the_section_number() -> None:
    assert parse(p("(a) A.")).title == "Test section."


@pytest.mark.parametrize(
    "data",
    [
        b'<!DOCTYPE x [<!ENTITY a "b">]><DIV8 N="1" TYPE="SECTION"/>',
        b'<DIV5 N="1010" TYPE="PART"/>',
        b'<DIV8 TYPE="SECTION"><HEAD>x</HEAD></DIV8>',
    ],
)
def test_rejects_unexpected_xml(data: bytes) -> None:
    with pytest.raises(ValueError, match=r"DOCTYPE|expected|N attribute"):
        read_section_xml(data)


# -- Federal Register fragments and type slips (Shift 04) ------------------------------------------


def fragment(*marked: str | None, fragment: bool = True) -> ParsedSection:
    """Parse paragraphs given as marked text; ``None`` stands for an elision (``<STARS/>``)."""
    blocks = tuple(
        Block(BlockKind.ELISION, "STARS", "")
        if text is None
        else Block(BlockKind.PARAGRAPH, "P", strip_sentinels(text), text)
        for text in marked
    )
    section = SectionXml("1.1", "§ 1.1 Test.", blocks, "")
    return parse_section(section, fragment=fragment)


def levels(parsed: ParsedSection) -> list[tuple[str, int | None]]:
    return [(c.path, c.level) for c in parsed.clauses() if c.kind is ClauseKind.PARAGRAPH]


def test_roman_number_where_only_an_italic_one_fits_is_a_type_slip() -> None:
    parsed = parse(
        p("(a) A."), p("(1) One."), p("(i) Roman."), p("(A) Upper."), p("(1) Slip."),
        p("(2) Slip two."), p("(B) Upper two."),
    )  # fmt: skip
    assert levels(parsed)[4:] == [("a/1/i/A/1", 5), ("a/1/i/A/2", 5), ("a/1/i/B", 4)]
    assert [(a.kind, a.path) for a in parsed.anomalies] == [
        ("marker_not_italic", "a/1/i/A/1"),
        ("marker_not_italic", "a/1/i/A/2"),
    ]


def test_italic_letter_is_read_as_a_plain_letter_and_reported() -> None:
    parsed = parse(p("(a) A."), p("(<I>b</I>) B."), p("(c) C."))
    assert levels(parsed) == [("a", 1), ("b", 1), ("c", 1)]
    assert kinds(parsed) == ["marker_unexpectedly_italic"]


def test_fragment_may_start_anywhere_and_elisions_make_gaps_free() -> None:
    parsed = fragment("(c) C.", None, "(t)(11) An investment adviser.", "(12) Twelve.")
    assert levels(parsed) == [("c", 1), ("t", 1), ("t/11", 2), ("t/12", 2)]
    assert parsed.anomalies == []


def test_without_an_elision_the_same_gaps_are_anomalies() -> None:
    parsed = fragment("(c) C.", "(t)(11) An investment adviser.", fragment=False)
    assert kinds(parsed) == [
        "child_does_not_start_at_first", "sequence_gap", "inline_marker_not_a_child",
    ]  # fmt: skip


def test_stars_in_a_paragraph_mark_it_partial_and_free_the_next_gap() -> None:
    parsed = fragment("(a) * * *", "(c) C.", fragment=False)
    assert parsed.anomalies == []
    assert parsed.find("a").attrs == {"elided": True}
    assert "elided" not in parsed.find("c").attrs
    headed = fragment(f"(2) {ITALIC_OPEN}Exempt person.{ITALIC_CLOSE} * * *", "(4) Four.")
    assert headed.find("2").heading == "Exempt person"
    assert headed.find("2").attrs == {"elided": True}
    assert headed.anomalies == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [("* * *", True), ("(a) * * *", True), ("*  *  *  *  *", True), ("**", False),
     ("a * b * c", False), (f"{ITALIC_OPEN}*{ITALIC_CLOSE} * *", True)],
)  # fmt: skip
def test_has_elision(text: str, expected: bool) -> None:
    assert has_elision(text) is expected
