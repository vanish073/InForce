"""Property tests: random valid CFR outlines, checked against a brute-force oracle.

A generated outline is rendered to section XML with the real marker styles (letters, numbers,
roman numerals, upper-case letters, italic numbers, italic roman numerals), so the ambiguous
markers ((i), (v), (x), (ii) ...) appear naturally. The oracle enumerates *every* reading of every
ambiguous marker and keeps the assignments in which each paragraph is the next sibling of an open
paragraph or the first child of the innermost one. Then:

* the true outline is one of the oracle's parses (the oracle is sound);
* the parser's result has no anomalies and is one of the oracle's parses;
* when the oracle finds exactly one parse, the parser returns exactly the true outline;
* no text is lost or moved, ever.
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from inforce.parse.ecfr_xml import read_section_xml
from inforce.parse.markers import Level, lex_leading_markers
from inforce.parse.tree import ClauseKind, parse_section, text_preserved

ROMAN_STEPS = ((10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i"))


def roman(n: int) -> str:
    out = ""
    for value, digits in ROMAN_STEPS:
        while n >= value:
            out += digits
            n -= value
    return out


def letter(n: int) -> str:
    return chr(ord("a") + (n - 1) % 26) * ((n - 1) // 26 + 1)


def label(level: int, ordinal: int) -> tuple[str, bool]:
    """The label and whether it is italic, for a (level, ordinal)."""
    return {
        1: (letter(ordinal), False),
        2: (str(ordinal), False),
        3: (roman(ordinal), False),
        4: (letter(ordinal).upper(), False),
        5: (str(ordinal), True),
        6: (roman(ordinal), True),
    }[level]


@st.composite
def outlines(draw: st.DrawFn) -> list[tuple[int, int]]:
    """A valid outline as (level, ordinal) per paragraph, built from legal moves only."""
    stack: list[tuple[int, int]] = []
    out: list[tuple[int, int]] = []
    for _ in range(draw(st.integers(1, 45))):
        moves = []
        if len(stack) < 6:
            moves.append("child")
        if stack:
            moves.append("sibling")
        move = draw(st.sampled_from(moves))
        if move == "child":
            stack.append((len(stack) + 1, 1))
        else:
            # Bias towards shallow siblings so level-1 runs reach (i), (v), (x) and doubled letters.
            depth = draw(st.integers(0, len(stack) - 1).map(lambda d: d // 2 if d > 2 else d))
            level, ordinal = stack[depth]
            stack = [*stack[:depth], (level, min(ordinal + 1, 60))]
        out.append(stack[-1])
    return out


def render(outline: list[tuple[int, int]]) -> bytes:
    paragraphs = []
    for index, (level, ordinal) in enumerate(outline):
        text, italic = label(level, ordinal)
        marker = f"(<I>{text}</I>)" if italic else f"({text})"
        paragraphs.append(f"<P>{marker} Paragraph {index}.</P>")
    body = "".join(paragraphs)
    return f'<DIV8 N="1.1" TYPE="SECTION"><HEAD>§ 1.1 Test.</HEAD>{body}</DIV8>'.encode()


def oracle(outline: list[tuple[int, int]]) -> set[tuple[tuple[int, int], ...]]:
    """Every zero-anomaly parse: all readings of every marker, extended one paragraph at a time.

    Exhaustive (no costs, no merging of histories): partial assignments are extended with every
    reading of the next marker and dropped as soon as a paragraph is neither the next sibling of an
    open paragraph nor the first child of the innermost one.
    """
    partial: list[tuple[tuple[tuple[int, int], ...], tuple[tuple[int, int], ...]]] = [((), ())]
    for level_true, ordinal_true in outline:
        text, italic = label(level_true, ordinal_true)
        tokens, _ = lex_leading_markers(f"(\x02{text}\x03)" if italic else f"({text})")
        readings = [(int(r.level), r.ordinal) for r in tokens[0].readings]
        extended = []
        for choices, stack in partial:
            for level, ordinal in readings:
                open_at = next((j for j, (lv, _) in enumerate(stack) if lv == level), None)
                top = stack[-1][0] if stack else 0
                if open_at is not None and stack[open_at][1] == ordinal - 1:
                    new = (*stack[:open_at], (level, ordinal))
                elif open_at is None and ordinal == 1 and level == top + 1:
                    new = (*stack, (level, ordinal))
                else:
                    continue
                extended.append(((*choices, (level, ordinal)), new))
        partial = extended
    return {choices for choices, _ in partial}


def ambiguous_count(outline: list[tuple[int, int]]) -> int:
    count = 0
    for level, ordinal in outline:
        text, italic = label(level, ordinal)
        count += len(lex_leading_markers(f"({text})")[0][0].readings) > 1 and not italic
    return count


@settings(max_examples=300, deadline=None)
@given(outlines())
def test_parser_agrees_with_the_brute_force_oracle(outline: list[tuple[int, int]]) -> None:
    section = read_section_xml(render(outline))
    parsed = parse_section(section)
    assert text_preserved(parsed, section)
    assert parsed.anomalies == []

    got = tuple(
        (c.level or 0, c.ordinal or 0) for c in parsed.clauses() if c.kind is ClauseKind.PARAGRAPH
    )
    truth = tuple(outline)
    parses = oracle(outline)
    assert truth in parses  # the oracle is sound
    assert got in parses  # the parser picks a valid parse
    if len(parses) == 1:
        assert got == truth  # and the only one, when it is unique


def test_levels_cover_every_marker_style() -> None:
    assert {label(level, 1)[1] for level in (5, 6)} == {True}
    assert [Level(n).name for n in range(1, 7)] == [
        "LOWER", "ARABIC", "ROMAN", "UPPER", "ITALIC_ARABIC", "ITALIC_ROMAN",
    ]  # fmt: skip
