"""Paragraph designation lists and ranges, from real amendatory instructions."""

from __future__ import annotations

import pytest

from inforce.graph.designations import DesignationError, designation, expand, path_text

ROMANS = ["iii", "iv", "v", "vi", "vii", "viii", "ix", "x"]


def paths(text: str, context: tuple[str, ...] = (), offset: int = 0) -> list[str]:
    return [path_text(p) for p in expand(text, context=context, offset=offset)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("(a)(1)(i)", ["a/1/i"]),
        ("(a)(1)(i) and (ii)", ["a/1/i", "a/1/ii"]),
        ("(a)(1)(i)-(ii)", ["a/1/i", "a/1/ii"]),
        ("(b)(1)(i)(D) through (F)", ["b/1/i/D", "b/1/i/E", "b/1/i/F"]),
        ("(e)(2) and (3)", ["e/2", "e/3"]),
        ("(h) and (i)", ["h", "i"]),  # letters: (i) follows (h)
        ("(g) and (h)", ["g", "h"]),
        ("paragraphs (a), (b), and (d)(1)", ["a", "b", "d/1"]),
        ("(t)(11) and (nnn)", ["t/11", "nnn"]),  # (nnn) back at the letter level
        ("(a)(2) and (b)", ["a/2", "b"]),
        ("(b)(1)(iii) through (x)", [f"b/1/{r}" for r in ROMANS]),
        ("(b)(4)(ii)(B)", ["b/4/ii/B"]),
        ("(d)(1)(i)(C)(2)", ["d/1/i/C/2"]),  # italic numbers are the fifth level
        ("(x) through (bb)", ["x", "y", "z", "aa", "bb"]),
        ("(a)(3) and (a)(4)", ["a/3", "a/4"]),
    ],
)
def test_expand(text: str, expected: list[str]) -> None:
    assert paths(text) == expected


def test_a_partial_first_item_attaches_to_the_context() -> None:
    assert paths("(ii)", context=("a", "1", "i")) == ["a/1/ii"]


@pytest.mark.parametrize(
    "text",
    ["", "paragraph", "(a) of this section", "(F) through (D)", "(a)(1) through (b)(2)", "the (a)"],
)
def test_rejects_what_it_does_not_understand(text: str) -> None:
    with pytest.raises(DesignationError):
        expand(text)


def test_designation_round_trip() -> None:
    assert designation(("b", "1", "i", "D")) == "(b)(1)(i)(D)"


def test_an_offset_reads_levels_from_a_deeper_paragraph() -> None:
    """ "paragraph (1)(i) and (ii)" read under (c): the list is relative to (c)."""
    assert paths("(1)(i) and (ii)", offset=1) == ["1/i", "1/ii"]
    assert paths("(viii) through (x)", offset=2) == ["viii", "ix", "x"]
    assert paths("(1)(i) and (ii)") == ["1/i", "ii"]  # from the top, (ii) is a letter level
