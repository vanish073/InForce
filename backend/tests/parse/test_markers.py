from __future__ import annotations

import pytest

from inforce.parse.markers import (
    ITALIC_CLOSE as C,
)
from inforce.parse.markers import (
    ITALIC_OPEN as O,
)
from inforce.parse.markers import (
    Level,
    Reading,
    letter_ordinal,
    lex_leading_markers,
    readings_for,
    roman_value,
    strip_sentinels,
)


@pytest.mark.parametrize(
    ("text", "value"),
    [("i", 1), ("iv", 4), ("ix", 9), ("xiv", 14), ("xviii", 18), ("xxiv", 24), ("xl", 40),
     ("c", 100), ("l", 50), ("mcm", 1900)],
)  # fmt: skip
def test_roman_value(text: str, value: int) -> None:
    assert roman_value(text) == value


@pytest.mark.parametrize("text", ["", "iiii", "vx", "abc", "ic", "vv"])
def test_roman_value_rejects_malformed(text: str) -> None:
    assert roman_value(text) is None


@pytest.mark.parametrize(
    ("text", "ordinal"),
    [("a", 1), ("z", 26), ("aa", 27), ("hh", 34), ("ii", 35), ("zz", 52), ("aaa", 53),
     ("mmm", 65), ("A", 1), ("AA", 27)],
)  # fmt: skip
def test_letter_ordinal(text: str, ordinal: int) -> None:
    assert letter_ordinal(text) == ordinal


@pytest.mark.parametrize(
    ("label", "italic", "expected"),
    [
        ("i", False, [Reading(Level.LOWER, 9), Reading(Level.ROMAN, 1)]),
        ("ii", False, [Reading(Level.LOWER, 35), Reading(Level.ROMAN, 2)]),
        ("iv", False, [Reading(Level.ROMAN, 4)]),
        ("vi", False, [Reading(Level.ROMAN, 6)]),
        ("c", False, [Reading(Level.LOWER, 3), Reading(Level.ROMAN, 100)]),
        ("xx", False, [Reading(Level.LOWER, 50), Reading(Level.ROMAN, 20)]),
        ("aa", False, [Reading(Level.LOWER, 27)]),
        ("b", False, [Reading(Level.LOWER, 2)]),
        ("12", False, [Reading(Level.ARABIC, 12)]),
        ("A", False, [Reading(Level.UPPER, 1)]),
        ("I", False, [Reading(Level.UPPER, 9)]),  # upper-case roman is not a CFR level
        ("1", True, [Reading(Level.ITALIC_ARABIC, 1)]),
        ("ii", True, [Reading(Level.ITALIC_ROMAN, 2)]),
        ("a", True, []),  # italic letters are not a CFR level
        ("A", True, []),
        ("0", False, []),
        ("ab", False, []),
    ],
)
def test_readings(label: str, italic: bool, expected: list[Reading]) -> None:
    assert list(readings_for(label, italic=italic)) == expected


def raws(marked: str) -> list[str]:
    return [t.raw for t in lex_leading_markers(marked)[0]]


@pytest.mark.parametrize(
    ("marked", "expected"),
    [
        ("(a) Text", ["(a)"]),
        ("  (a) Text", ["(a)"]),
        ("(b)(1) Text", ["(b)", "(1)"]),
        ("(5)(i)(A) Text", ["(5)", "(i)", "(A)"]),
        (f"(D) ({O}1{C}) It provides", ["(D)", "(1)"]),
        (f"(h) {O}Exemptions.{C} (1) Covered", ["(h)", "(1)"]),
        (f"(2) {O}Check casher{C}—(i) {O}In general.{C} A person", ["(2)", "(i)"]),
        (f"(5) {O}Money transmitter{C}—(i) {O}In general.{C} (A) A person", ["(5)", "(i)", "(A)"]),
        (f"(a) {O}Customer Identification Program{C} - (1) {O}In general.{C}", ["(a)", "(1)"]),
        (f"(e) {O}Covered financial institution{C} means: (1) For", ["(e)", "(1)"]),
        ("(b) Prohibition on accounts—(1) Prohibition on", ["(b)", "(1)"]),
        ("(a)", ["(a)"]),
    ],
)
def test_lexes_leading_markers(marked: str, expected: list[str]) -> None:
    assert raws(marked) == expected


@pytest.mark.parametrize(
    ("marked", "expected"),
    [
        ("(a)bc", []),  # a marker must be followed by space, another marker or the end
        ("(as defined) text", []),
        ("Text (a) later", []),
        ("(a) Text: (2) more", ["(a)"]),  # a lead-in only opens a first value
        (f"(a) {O}Heading.{C} (as such) text", ["(a)"]),
        (f"(a) {O}term{C} (1) text", ["(a)"]),  # an italic term is not a heading
        ("(a) A bank shall do this (1) never", ["(a)"]),
        ("(a)(b)(c)(d)(e) Text", ["(a)", "(b)", "(c)", "(d)"]),  # at most four
    ],
)
def test_does_not_over_lex(marked: str, expected: list[str]) -> None:
    assert raws(marked) == expected


def test_unclosed_italic_marker_is_accepted_and_flagged() -> None:
    tokens, rest = lex_leading_markers(f"({O}2{C} The reorganization")
    assert [(t.raw, t.unclosed, t.italic) for t in tokens] == [("(2", True, True)]
    assert strip_sentinels(f"({O}2{C} The reorganization"[rest:]) == " The reorganization"


def test_unclosed_plain_marker_is_not_a_marker() -> None:
    assert raws("(2 The reorganization") == []


def test_offsets_point_into_both_texts() -> None:
    marked = f"(D) ({O}1{C}) It"
    tokens, rest = lex_leading_markers(marked)
    plain = strip_sentinels(marked)
    for token in tokens:
        assert plain[token.start : token.end] == token.raw
        assert strip_sentinels(marked[token.marked_start : token.marked_end]) == token.raw
    assert marked[rest:] == " It"
