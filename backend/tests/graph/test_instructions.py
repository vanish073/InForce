"""The amendatory-instruction grammar on real instructions from the corpus (2026-11)."""

from __future__ import annotations

import pytest

from inforce.graph.instructions import (
    HEADING,
    INTRO,
    SEARCH,
    Action,
    Op,
    Outcome,
    TextEdit,
    normalise,
    parse_document,
    parse_instruction,
)


def ops(text: str, context: str | None = None) -> tuple[Op, ...]:
    outcome, found, reason, _ = parse_instruction(text, context_section=context)
    assert outcome is Outcome.PARSED, reason
    return found


def summary(found: tuple[Op, ...]) -> list[str]:
    return [f"{op.action.value}:{op.section}:{op.target}" for op in found]


@pytest.mark.parametrize(
    ("text", "context", "expected"),
    [
        # fr:2025-05199, the BOI interim final rule
        ("a. Revising paragraph (a)(1)(i) and (ii);", "1010.380",
         ["revise:1010.380:a/1/i", "revise:1010.380:a/1/ii"]),
        ("b. Removing paragraph (a)(1)(iii);", "1010.380", ["remove:1010.380:a/1/iii"]),
        ("d. Adding paragraph (a)(2)(vi);", "1010.380", ["add:1010.380:a/2/vi"]),
        ("f. Revising paragraph (b)(1)(i)(D) through (F);", "1010.380",
         ["revise:1010.380:b/1/i/D", "revise:1010.380:b/1/i/E", "revise:1010.380:b/1/i/F"]),
        ("l. Reserving paragraph (e)(1) and revising paragraphs (e)(2) and (3).", "1010.380",
         ["reserve:1010.380:e/1", "revise:1010.380:e/2", "revise:1010.380:e/3"]),
        # whole sections
        ("3. Add § 1010.821 to read as follows:", None, ["add_section:1010.821:"]),
        ("2. Add 1010.664 to read as follows:", None, ["add_section:1010.664:"]),
        ("2. Add § 1010.380 to subpart C to read as follows:", None, ["add_section:1010.380:"]),
        ("2. Section 1010.655 is removed.", None, ["remove_section:1010.655:"]),
        ("7. Remove and reserve § 1010.820.", None, ["reserve_section:1010.820:"]),
        ("6. Section 1020.210 is revised to read as follows:", None, ["revise_section:1020.210:"]),
        # a paragraph named with the section, and passive voice
        ("2. Revise § 1032.210(c) to read as follows:", None, ["revise:1032.210:c"]),
        ("2. In § 1010.350, paragraph (d) is revised to read as follows:", None,
         ["revise:1010.350:d"]),
        # headings, introductory text, tables
        ("2. In § 1010.950, revise the section heading and paragraph (a) to read as follows:",
         None, [f"revise_text:1010.950:{HEADING}", "revise:1010.950:a"]),
        ("a. Revising paragraphs (a), (b)(4) and (5), (b)(6) introductory text and (b)(7) "
         "introductory text;", "1010.100",
         ["revise:1010.100:a", "revise:1010.100:b/4", "revise:1010.100:b/5",
          "revise_text:1010.100:b/6", "revise_text:1010.100:b/7"]),
        ("51. Amend § 1010.821 by revising Table 1 of paragraph (b) to read as follows:", None,
         ["revise:1010.821:b/table-1"]),
        ("2. Amend § 1010.821 by revising Table 1 to read as follows:", None,
         ["revise:1010.821:*table-1"]),
        # parts
        ("6. Add part 1032 to read as follows:", None, ["add_sections::"]),
    ],
)  # fmt: skip
def test_structural_instructions(text: str, context: str | None, expected: list[str]) -> None:
    assert summary(ops(text, context)) == expected


def test_redesignations_move_together() -> None:
    (op,) = ops(
        "b. Redesignating paragraphs (b)(1)(vii) through (ix) as paragraphs (b)(1)(vi) through "
        "(viii); and",
        "1010.205",
    )
    assert op.action is Action.REDESIGNATE
    assert op.pairs == (("b/1/vii", "b/1/vi"), ("b/1/viii", "b/1/vii"), ("b/1/ix", "b/1/viii"))


def test_a_redesignation_and_an_addition_in_one_instruction() -> None:
    first, second = ops(
        "e. Redesignating paragraph (a)(3) as (a)(3)(i) and adding paragraph (a)(3)(ii);",
        "1010.380",
    )
    assert first.pairs == (("a/3", "a/3/i"),)
    assert (second.action, second.target) == (Action.ADD, "a/3/ii")


def test_add_part_names_the_part() -> None:
    (op,) = ops("6. Add part 1032 to read as follows:")
    assert (op.action, op.part) == (Action.ADD_SECTIONS, "1032")


@pytest.mark.parametrize(
    ("text", "context", "target", "edit"),
    [
        ('a. In paragraph (a)(3), remove the words "the Commissioner of Internal Revenue" and '
         'add the word "FinCEN" in their place;', "1010.306", "a/3",
         TextEdit("the Commissioner of Internal Revenue", "FinCEN")),
        ('5. Amend § 1010.715 by removing "1506-0009" and adding "1506-0050" in its place.', None,
         SEARCH, TextEdit("1506-0009", "1506-0050")),
        ('3. Amend § 1010.410 by removing the words "microfilm or other" from the introductory '
         "text.", None, INTRO, TextEdit("microfilm or other", None)),
        # the closing period inside the quotes belongs to the instruction
        ('d. In paragraph (c) by removing the word "SARC" and adding in its place the word '
         '"SAR."', "1021.320", "c", TextEdit("SARC", "SAR")),
        ('b. In paragraph (b)(2) by removing the word "SARC" each place it appears and adding '
         'in its place the word "SAR";', "1021.320", "b/2", TextEdit("SARC", "SAR", every=True)),
        # nested quotation marks stay part of the words
        ("a. In paragraph (b)(1) by removing the words “by Casinos (“SARC”)” "
         "and adding the word “(“SAR”)” in their place;", "1021.320", "b/1",
         TextEdit("by Casinos (“SARC”)", "(“SAR”)")),
        ('a. Removing the word "or" at the end of paragraph (t)(9);', "1010.100", "t/9",
         TextEdit("or", None, where="end")),
        ('b. Removing the period at the end of paragraph (t)(10), and adding in its place "; or"; '
         "and", "1010.100", "t/10", TextEdit(".", "; or", where="end")),
        ('e. Adding the word "and" at the end of paragraph (e)(1)(iv); and', "1010.605",
         "e/1/iv", TextEdit(None, "and", where="end")),
        ("15. Amend § 1022.380(b)(1)(i) by removing the words “the Enterprise Computing "
         "Center in Detroit of the Internal Revenue Service” and adding in their place "
         "“FinCEN”.", None, "b/1/i",
         TextEdit("the Enterprise Computing Center in Detroit of the Internal Revenue Service",
                  "FinCEN")),
    ],
)  # fmt: skip
def test_word_edits(text: str, context: str | None, target: str, edit: TextEdit) -> None:
    (op,) = ops(text, context)
    assert (op.action, op.target, op.edit) == (Action.EDIT, target, edit)


def test_two_edits_in_one_instruction_keep_their_sentences() -> None:
    first, second = ops(
        'c. In paragraph (e), in the first sentence, remove the words "the Internal Revenue '
        'Service" and add the words "BSA E-Filing System" in their place, and in the second '
        'sentence add the words "or FinCEN" after the words "U.S. Customs and Border '
        'Protection".',
        "1010.306",
    )
    assert first.edit == TextEdit("the Internal Revenue Service", "BSA E-Filing System", sentence=1)
    assert second.edit == TextEdit(
        None, "or FinCEN", where="after", anchor="U.S. Customs and Border Protection", sentence=2
    )


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("1. The authority citation for part 1010 continues to read as follows:", "authority"),
        ("8. Revise the heading for part 1020 to read as set forth above.", "part heading"),
        ("4. Revise the subpart A heading to read as follows:", "subpart heading"),
        ("2. Revise § 50.83(a) to read as follows:", "outside 31 CFR Chapter X"),
        ("3. Section 103.11 is amended by adding paragraph (z).", "Part 103"),
    ],
)
def test_not_applicable_instructions_say_why(text: str, reason: str) -> None:
    outcome, found, why, _ = parse_instruction(text, context_section=None)
    assert (outcome, found) == (Outcome.NOT_APPLICABLE, ())
    assert why is not None
    assert reason in why


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("a. Revising the last sentence of paragraph (d);", "one sentence"),
        ("2. In § 1010.230, revise appendix A to read as follows:", "appendix"),
        ("2. In § 1010.821, amend paragraph (b) by revising the column headings to table 1 to "
         "§ 1010.821 to read as follows:", "table"),
        ("On page 51974, Table 1 should read as follows:", "printed text"),
        ("b. Removing paragraphs through (e)(1)(ii) through (vii); and", "designation"),
    ],
)  # fmt: skip
def test_unparsed_instructions_say_why(text: str, reason: str) -> None:
    outcome, found, why, _ = parse_instruction(text, context_section="1010.100")
    assert (outcome, found) == (Outcome.UNPARSED, ())
    assert why is not None
    assert reason in why


def test_a_header_sets_the_section_for_the_items_after_it() -> None:
    found = parse_document(
        "fr:2026-16576",
        [
            ("r/amdpar-1", "1", "1. The authority citation for part 1010 continues to read:"),
            ("r/amdpar-2", "2", "2. Section 1010.380 is amended by:"),
            ("r/amdpar-3", "a", "a. Revising paragraph (b)(4)(iii)(A);"),
            ("r/amdpar-4", "b", "b. Adding paragraph (b)(5); and"),
            ("r/amdpar-5", "3", "3. Revise paragraph (c) to read as follows:"),
        ],
    )
    assert [i.outcome for i in found] == [
        Outcome.NOT_APPLICABLE, Outcome.PARSED, Outcome.PARSED, Outcome.PARSED, Outcome.UNPARSED,
    ]  # fmt: skip
    assert found[1].ops == ()
    assert found[1].sections == ("1010.380",)
    assert summary(found[2].ops) == ["revise:1010.380:b/4/iii/A"]
    assert summary(found[3].ops) == ["add:1010.380:b/5"]
    assert found[4].reason == "names no section, and no section is in context"  # context reset


def test_items_under_an_instruction_outside_chapter_x_are_not_applicable() -> None:
    found = parse_document(
        "fr:2018-05550",
        [
            ("r/amdpar-1", "5", "5. Amend appendix A to part 501 as follows:"),
            ("r/amdpar-2", "a", 'a. In section V.B.2.a.i., remove "$144,619" and add in its '
             'place "$147,571".'),
            ("r/amdpar-3", "51", "51. Amend § 1010.821 by revising Table 1 to read as follows:"),
        ],
    )  # fmt: skip
    assert [i.outcome for i in found] == [
        Outcome.NOT_APPLICABLE, Outcome.NOT_APPLICABLE, Outcome.PARSED,
    ]  # fmt: skip
    assert found[1].reason == "under an instruction for part 501, outside 31 CFR Chapter X"


def test_normalise_keeps_nested_quotes_curly() -> None:
    assert normalise("“by Casinos (“SARC”)”") == '"by Casinos (“SARC”)"'
    assert normalise("a  b\n c") == "a b c"
