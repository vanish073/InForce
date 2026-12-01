"""Clause alignment (DESIGN §10): renumbering, moves, splits, merges, and real versions."""

from __future__ import annotations

from itertools import pairwise

from inforce.diff.align import (
    ALL_PAIRS,
    DELETED,
    INSERTED,
    MODIFIED,
    RENUMBERED,
    UNCHANGED,
    Item,
    Op,
    align,
    signature,
    words,
)
from inforce.retrieval.corpus import Clause
from tests import real_corpus

LINES = [
    "Each bank shall keep a record of every funds transfer of $3,000 or more.",
    "Each casino shall file a report of each transaction in currency over $10,000.",
    "A money services business shall register with FinCEN within 180 days.",
    "Records shall be retained for a period of five years from the date of the transaction.",
    "A suspicious activity report shall be filed within 30 calendar days of detection.",
]


def items(texts: list[str], prefix: str = "") -> list[Item]:
    return [Item(f"{prefix}{chr(ord('a') + i)}", t, "") for i, t in enumerate(texts)]


def kinds(ops: list[Op]) -> list[tuple[str, int | None, int | None, bool]]:
    return [(op.kind, op.old, op.new, op.moved) for op in ops]


def test_an_insertion_renumbers_what_follows_without_moving_it() -> None:
    old = items(LINES[:4])
    new = items([LINES[0], LINES[4], LINES[1], LINES[2], LINES[3]])
    assert kinds(align(old, new)) == [
        (UNCHANGED, 0, 0, False),
        (INSERTED, None, 1, False),
        (RENUMBERED, 1, 2, False),  # (b) is now (c): renumbered, not moved
        (RENUMBERED, 2, 3, False),
        (RENUMBERED, 3, 4, False),
    ]


def test_a_true_move_is_told_apart_from_renumbering() -> None:
    old = items(LINES[:4])
    new = items([LINES[3], LINES[0], LINES[1], LINES[2]])
    ops = align(old, new)
    moved = [(op.old, op.new) for op in ops if op.moved]
    assert moved == [(3, 0)]  # only the paragraph that jumped
    assert all(op.kind == RENUMBERED for op in ops)


def test_a_modified_paragraph_carries_a_word_diff() -> None:
    old = items(LINES[:2])
    new = items([LINES[0], LINES[1].replace("over $10,000", "over $20,000")])
    op = align(old, new)[1]
    assert (op.kind, op.old, op.new, op.moved) == (MODIFIED, 1, 1, False)
    changed = [(w.op, w.old, w.new) for w in op.words if w.op != "equal"]
    assert changed == [("replace", "$10,000.", "$20,000.")]


def test_a_split_and_a_merge() -> None:
    whole = f"{LINES[0]} {LINES[1]}"
    split = align(items([whole]), items([LINES[0], LINES[1]]))
    assert [(op.kind, op.split_from) for op in split] == [(MODIFIED, None), (INSERTED, 0)]
    merged = align(items([LINES[0], LINES[1]]), items([whole]))
    assert [(op.kind, op.merged_into) for op in merged] == [(MODIFIED, None), (DELETED, 0)]


def test_deleted_and_repeated_texts() -> None:
    old = items([LINES[0], "[Reserved]", LINES[1], "[Reserved]"])
    new = items([LINES[0], "[Reserved]", "[Reserved]"])
    ops = align(old, new)
    assert (DELETED, 2, None, False) in kinds(ops)
    assert [(op.old, op.new) for op in ops if op.kind != DELETED] == [(0, 0), (1, 1), (3, 2)]


def test_large_versions_use_minhash_blocking_and_still_align() -> None:
    texts = [
        f"Paragraph number {i} sets rule {i} for institutions of type {i}." for i in range(150)
    ]
    assert len(texts) * len(texts) > ALL_PAIRS
    new_texts = [*texts[:40], "A new paragraph about prepaid access programs.", *texts[40:]]
    new_texts[100] = new_texts[100].replace("institutions", "financial institutions")
    ops = align(items(texts, "p"), items(new_texts, "p"))
    assert sum(op.kind == INSERTED for op in ops) == 1
    assert sum(op.kind == MODIFIED for op in ops) == 1
    assert not any(op.moved for op in ops)
    assert signature(words(texts[0])) == signature(words(texts[0]))  # deterministic


def _item(clause: Clause) -> Item:
    parent = "/".join(clause.path.split("/")[:-1]) if clause.path else None
    return Item(clause.path, clause.text, parent)


def test_alignment_agrees_with_the_lineage_the_derivation_gave() -> None:
    """On § 1010.380, each pair of consecutive real versions: every clause that went on unchanged
    (same lineage, same text; the derivation followed it through redesignations) is matched to
    itself, by content alone."""
    corpus = real_corpus.corpus()
    versions = corpus.by_section["1010.380"]
    checked = 0
    for old_version, new_version in pairwise(versions):
        old = [corpus.clauses[corpus.position[c]] for c in old_version.clause_ids]
        new = [corpus.clauses[corpus.position[c]] for c in new_version.clause_ids]
        ops = align([_item(c) for c in old], [_item(c) for c in new])
        lineage_new = {c.lineage_id: j for j, c in enumerate(new)}
        for op in ops:
            if op.old is None or op.new is None:
                continue
            kept = lineage_new.get(old[op.old].lineage_id)
            if kept is not None and old[op.old].text == new[kept].text:
                checked += 1  # the clause went on unchanged: the alignment must find it
                assert op.new == kept
    assert checked > 300
