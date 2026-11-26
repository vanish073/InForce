"""Section trees and the pure operations amendments apply to them."""

from __future__ import annotations

import pytest

from inforce.graph.instructions import HEADING, INTRO, SEARCH, TextEdit
from inforce.graph.sections import (
    ELISION,
    PARAGRAPH,
    RESERVED,
    TEXT,
    ApplyError,
    Lineages,
    Node,
    add,
    apply_edit,
    edit_text,
    redesignate,
    remove,
    reserve,
    resolve,
    revise,
    revise_text,
    sentences,
    with_lineages,
)

STARS = Node("elision-1", ELISION, "")


def para(label: str, text: str, level: int, *children: Node) -> Node:
    return Node(label, PARAGRAPH, text, marker=f"({label})", level=level, children=children)


def placeholder(label: str, level: int, *children: Node) -> Node:
    return Node(label, PARAGRAPH, "* * *", marker=f"({label})", level=level,
                attrs=(("elided", "true"),), children=children)  # fmt: skip


def section(*children: Node) -> Node:
    return with_lineages(Node("", "section", "§ 1.1 Test.", children=children), lambda p: f"L:{p}")


def lineages() -> Lineages:
    return Lineages(lambda p: f"L:{p}")


def texts(tree: Node) -> dict[str, str]:
    return {path: node.text for path, node in tree.walk() if path}


def at(tree: Node, path: str) -> Node:
    node = tree.find(path)
    assert node is not None, path
    return node


def lineage_of(tree: Node) -> dict[str, str]:
    return {path: node.lineage for path, node in tree.walk() if path}


BASE = section(
    Node("text-1", TEXT, "Intro words."),
    para("a", "A.", 1, para("1", "A1.", 2), para("2", "A2.", 2)),
    para("b", "B.", 1),
)


def test_revise_replaces_the_paragraph_and_keeps_its_lineage() -> None:
    names = lineages()
    names.adopt(BASE)
    tree = revise(BASE, "b", para("b", "B, revised.", 1), names)
    assert texts(tree)["b"] == "B, revised."
    assert lineage_of(tree) == lineage_of(BASE)  # one clause changed, no identity changed


def test_revising_a_paragraph_without_stars_drops_its_subparagraphs() -> None:
    tree = revise(BASE, "a", para("a", "A, revised.", 1), lineages())
    assert "a/1" not in texts(tree)
    assert "a/2" not in texts(tree)


def test_stars_only_after_the_text_stand_for_the_following_paragraphs() -> None:
    """eCFR's reading of § 1010.380(a)(1)(ii) on 2025-03-26: the subparagraphs go."""
    tree = revise(BASE, "a", para("a", "A, revised.", 1, STARS), lineages())
    assert texts(tree)["a"] == "A, revised."
    assert "a/1" not in texts(tree)


def test_placeholders_keep_the_old_children() -> None:
    quoted = para("a", "A, revised.", 1, placeholder("1", 2), para("2", "A2, revised.", 2))
    tree = revise(BASE, "a", quoted, lineages())
    assert texts(tree)["a/1"] == "A1."
    assert texts(tree)["a/2"] == "A2, revised."
    assert lineage_of(tree)["a/1"] == "L:a/1"


def test_a_partial_quotation_merges_level_by_level() -> None:
    quoted = Node("", "section", "§ 1.1 Test.", children=(
        STARS, placeholder("a", 1, placeholder("1", 2), para("3", "A3, new.", 2)),
    ))  # fmt: skip
    names = lineages()
    names.adopt(BASE)
    tree = revise(BASE, "", quoted, names)
    assert texts(tree) == {
        "text-1": "Intro words.", "a": "A.", "a/1": "A1.", "a/2": "A2.", "a/3": "A3, new.",
        "b": "B.",
    }  # fmt: skip
    assert lineage_of(tree)["a/3"] == "L:a/3"  # new paragraph, new lineage


def test_revise_text_keeps_the_children() -> None:
    tree = revise_text(BASE, "a", para("a", "A, new intro.", 1))
    assert texts(tree)["a"] == "A, new intro."
    assert texts(tree)["a/1"] == "A1."
    heading = revise_text(BASE, HEADING, Node("", "section", "§ 1.1 New heading."))
    assert heading.text == "§ 1.1 New heading."
    with pytest.raises(ApplyError, match="no new text"):
        revise_text(BASE, "a", placeholder("a", 1))


def test_add_puts_a_paragraph_in_numbering_order() -> None:
    names = lineages()
    names.adopt(BASE)
    tree = add(BASE, "a/3", para("3", "A3.", 2), names)
    tree = add(tree, "a/1/i", para("i", "A1i.", 3), names)
    tree = add(tree, "c", para("c", "C.", 1), names)
    assert list(texts(tree)) == ["text-1", "a", "a/1", "a/1/i", "a/2", "a/3", "b", "c"]
    with pytest.raises(ApplyError, match="already exists"):
        add(tree, "b", para("b", "B again.", 1), names)
    with pytest.raises(ApplyError, match="no paragraph z"):
        add(tree, "z/1", para("1", "Z1.", 2), names)


def test_add_in_place_of_a_reserved_paragraph() -> None:
    names = lineages()
    names.adopt(BASE)
    reserved = reserve(BASE, "b", names)
    assert texts(reserved)["b"] == RESERVED
    tree = add(reserved, "b", para("b", "B, back.", 1), names)
    assert texts(tree)["b"] == "B, back."
    assert lineage_of(tree)["b"] == "L:b"  # the reserved place keeps its identity


def test_remove_and_reserve() -> None:
    tree = remove(BASE, "a/1")
    assert "a/1" not in texts(tree)
    with pytest.raises(ApplyError, match="no paragraph a/9"):
        remove(BASE, "a/9")
    reserved = reserve(BASE, "a", lineages())
    assert texts(reserved)["a"] == RESERVED
    assert "a/1" not in texts(reserved)


def test_redesignation_moves_identity_and_happens_all_at_once() -> None:
    names = lineages()
    names.adopt(BASE)
    tree = redesignate(BASE, (("a/1", "a/2"), ("a/2", "a/3")), names)
    assert texts(tree)["a/2"] == "A1."
    assert texts(tree)["a/3"] == "A2."
    assert lineage_of(tree)["a/2"] == "L:a/1"  # the clause moved; its lineage went with it
    assert tree.find("a/3") is not None
    assert at(tree, "a/3").marker == "(3)"
    with pytest.raises(ApplyError, match="already exists"):
        redesignate(BASE, (("a/1", "a/2"),), names)


def test_redesignation_down_a_level_leaves_an_empty_paragraph() -> None:
    """ "(a)(3) as (a)(3)(i)" (fr:2025-05199): an empty (3) now holds (i)."""
    names = lineages()
    names.adopt(BASE)
    tree = redesignate(BASE, (("a/2", "a/2/i"),), names)
    assert texts(tree)["a/2"] == ""
    assert texts(tree)["a/2/i"] == "A2."
    assert at(tree, "a/2/i").level == 3
    assert lineage_of(tree)["a/2/i"] == "L:a/2"


def test_search_targets() -> None:
    assert resolve(BASE, INTRO) == "text-1"
    assert resolve(BASE, SEARCH, edit=TextEdit("A2", None)) == "a/2"
    with pytest.raises(ApplyError, match="not exactly one"):
        resolve(BASE, SEARCH, edit=TextEdit("A", None))


def test_tables_printed_after_a_paragraph() -> None:
    tree = section(para("a", "A.", 1), para("b", "B.", 1), Node("table-1", "table", "Table 1"))
    assert resolve(tree, "b/table-1") == "table-1"
    assert resolve(tree, "*table-1") == "table-1"
    with pytest.raises(ApplyError, match="no table 1"):
        resolve(tree, "a/table-1")


@pytest.mark.parametrize(
    ("text", "edit", "expected"),
    [
        ("filed with the Commissioner of Internal Revenue.",
         TextEdit("the Commissioner of Internal Revenue", "FinCEN"), "filed with FinCEN."),
        ("a SARC, then a SARC.", TextEdit("SARC", "SAR", every=True), "a SAR, then a SAR."),
        ("kept on microfilm or other media.", TextEdit("microfilm or other", None),
         "kept on media."),
        ("the first item; or", TextEdit("or", None, where="end"), "the first item;"),
        ("the last item.", TextEdit(".", "; or", where="end"), "the last item; or"),
        ("the item", TextEdit(None, "and", where="end"), "the item and"),
        ("to U.S. Customs and Border Protection.",
         TextEdit(None, "or FinCEN", where="after", anchor="U.S. Customs and Border Protection"),
         "to U.S. Customs and Border Protection or FinCEN."),
        ("The IRS gets it. The IRS keeps it.", TextEdit("IRS", "FinCEN", sentence=2),
         "The IRS gets it. The FinCEN keeps it."),
    ],
)  # fmt: skip
def test_edit_text(text: str, edit: TextEdit, expected: str) -> None:
    assert edit_text(text, edit) == expected


@pytest.mark.parametrize(
    ("text", "edit", "message"),
    [
        ("a SARC, then a SARC.", TextEdit("SARC", "SAR"), "occurs 2 times"),
        ("nothing here", TextEdit("SARC", "SAR"), "does not occur"),
        ("the first item; and", TextEdit("or", None, where="end"), "does not end with"),
        ("a floor", TextEdit("or", None, where="end"), "does not end with"),  # a word, not letters
    ],
)
def test_edit_text_never_guesses(text: str, edit: TextEdit, message: str) -> None:
    with pytest.raises(ApplyError, match=message):
        edit_text(text, edit)


def test_apply_edit_records_its_source() -> None:
    tree = apply_edit(BASE, "a/1", TextEdit("A1", "A-one"), "edit:ed_1")
    assert texts(tree)["a/1"] == "A-one."
    assert at(tree, "a/1").source == "edit:ed_1"


def test_sentences_do_not_split_after_abbreviations() -> None:
    text = "Filed with the U.S. Treasury. Kept for 5 yrs. See No. 4 below."
    assert [text[a:b].strip() for a, b in sentences(text)] == [
        "Filed with the U.S. Treasury.", "Kept for 5 yrs.", "See No. 4 below.",
    ]  # fmt: skip
