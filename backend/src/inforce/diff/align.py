"""Clause alignment after renumbering (DESIGN §10).

Two versions of a section are aligned by content, not by number:

1. **Flatten** each tree to pre-order items (path, normalised text, parent path).
2. **Exact pass**: a text found exactly once in each version pairs first (repeated texts, such
   as "[Reserved]", are left to the scoring).
3. **Blocking**: MinHash over word 5-shingles, banded (LSH), proposes likely pairs without
   comparing every pair; pairs at the same path are proposed too. Small versions compare all pairs.
4. **Score**: ``0.75 · token similarity + 0.15 · parent match + 0.10 · relative position``.
5. **Assign**: maximum-weight bipartite matching (Hungarian method, ``diff.assign``) on
   the candidates; a pair scoring below ``THRESHOLD`` is not a match.
6. **Classify**: unchanged, modified (with a word diff), renumbered (matched, path changed),
   inserted, deleted.
7. **Moves**: matched pairs sorted by old position; those outside the longest increasing
   subsequence of new positions **moved**; the rest kept their order (renumbered at most).

An unmatched new item whose words are contained in a matched old item is **split** from it; an
unmatched old item contained in a matched new item is **merged** into it.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
from rapidfuzz.distance import Indel

from inforce.diff.assign import maximum_assignment
from inforce.domain.ids import normalize_text

THRESHOLD = 0.5
CONTAINED = 0.9  # share of a piece's words found in order in the other text: a split or merge
SHINGLE = 5
PERMUTATIONS = 64
BANDS = 16  # 16 bands of 4 rows: pairs with Jaccard ≈ 0.5 collide with high probability
ALL_PAIRS = 10_000  # below this many pairs, every pair is a candidate
_MERSENNE = (1 << 61) - 1

type Kind = Literal["unchanged", "modified", "renumbered", "inserted", "deleted"]
type Tag = Literal["equal", "insert", "delete", "replace"]
UNCHANGED: Kind = "unchanged"
MODIFIED: Kind = "modified"
RENUMBERED: Kind = "renumbered"
INSERTED: Kind = "inserted"
DELETED: Kind = "deleted"


@dataclass(frozen=True, slots=True)
class Item:
    path: str
    text: str
    parent: str | None
    clause_id: str | None = None


@dataclass(frozen=True, slots=True)
class WordOp:
    op: Tag
    old: str
    new: str


@dataclass(slots=True)
class Op:
    kind: Kind
    old: int | None  # index into the old items
    new: int | None
    score: float | None = None
    moved: bool = False
    path_changed: bool = False
    words: list[WordOp] = field(default_factory=list)
    split_from: int | None = None  # an inserted item that is a piece of this old item
    merged_into: int | None = None  # a deleted item that is now part of this new item


def words(text: str) -> list[str]:
    return re.findall(r"\w+|[^\w\s]", normalize_text(text).lower())


def _shingles(tokens: Sequence[str]) -> set[str]:
    if len(tokens) < SHINGLE:
        return {" ".join(tokens)} if tokens else set()
    return {" ".join(tokens[i : i + SHINGLE]) for i in range(len(tokens) - SHINGLE + 1)}


def _hash(text: str) -> int:
    return int.from_bytes(hashlib.blake2b(text.encode("utf-8"), digest_size=8).digest(), "little")


_rng = np.random.default_rng(20261201)  # fixed: the same blocks every run
_A = [int(x) for x in _rng.integers(1, _MERSENNE, size=PERMUTATIONS)]
_B = [int(x) for x in _rng.integers(0, _MERSENNE, size=PERMUTATIONS)]


def signature(tokens: Sequence[str]) -> tuple[int, ...] | None:
    hashes = [_hash(s) for s in _shingles(tokens)]
    if not hashes:
        return None
    return tuple(min((a * h + b) % _MERSENNE for h in hashes) for a, b in zip(_A, _B, strict=True))


def _candidates(
    old: list[list[str]], new: list[list[str]], same_path: set[tuple[int, int]]
) -> set[tuple[int, int]]:
    if len(old) * len(new) <= ALL_PAIRS:
        return {(i, j) for i in range(len(old)) for j in range(len(new))}
    rows = PERMUTATIONS // BANDS
    buckets: dict[tuple[int, tuple[int, ...]], tuple[list[int], list[int]]] = {}
    for side, texts in ((0, old), (1, new)):
        for index, tokens in enumerate(texts):
            sig = signature(tokens)
            if sig is None:
                continue
            for band in range(BANDS):
                key = (band, sig[band * rows : (band + 1) * rows])
                buckets.setdefault(key, ([], []))[side].append(index)
    found = set(same_path)
    for olds, news in buckets.values():
        found.update((i, j) for i in olds for j in news)
    return found


def similarity(a: Sequence[str], b: Sequence[str]) -> float:
    """Token-level similarity in [0, 1] (normalised Indel distance on word sequences)."""
    if not a and not b:
        return 1.0
    return float(Indel.normalized_similarity(list(a), list(b)))


def _contained(piece: Sequence[str], whole: Sequence[str]) -> bool:
    """Most of ``piece``'s words appear, in order, in ``whole``."""
    if not piece:
        return False
    common = Indel.distance(list(piece), list(whole))
    matched = (len(piece) + len(whole) - common) / 2
    return matched / len(piece) >= CONTAINED


def align(old: Sequence[Item], new: Sequence[Item]) -> list[Op]:
    """The operations that turn ``old`` into ``new``, in new order, then deletions in old order."""
    old_words = [words(i.text) for i in old]
    new_words = [words(i.text) for i in new]
    pairs: dict[int, int] = {}  # old index → new index

    # 2. Exact pass: a text that occurs exactly once in each version anchors a pair. Repeated
    # texts ("", "[Reserved]", "A complete current address consisting of:") are placed by the
    # scoring, where the parent and the position tell them apart.
    old_count: dict[str, list[int]] = {}
    new_count: dict[str, list[int]] = {}
    for i, item in enumerate(old):
        old_count.setdefault(normalize_text(item.text), []).append(i)
    for j, item in enumerate(new):
        new_count.setdefault(normalize_text(item.text), []).append(j)
    for text, olds in old_count.items():
        news = new_count.get(text, [])
        if len(olds) == 1 and len(news) == 1:
            pairs[olds[0]] = news[0]
    taken = set(pairs.values())

    # 3-5. Blocking, scoring and assignment among the rest.
    rest_old = [i for i in range(len(old)) if i not in pairs]
    rest_new = [j for j in range(len(new)) if j not in taken]
    if rest_old and rest_new:
        same_path = {
            (a, b) for a, i in enumerate(rest_old) for b, j in enumerate(rest_new)
            if old[i].path == new[j].path
        }  # fmt: skip
        candidates = _candidates(
            [old_words[i] for i in rest_old], [new_words[j] for j in rest_new], same_path
        )
        paired_new = {old[i].path: new[j].path for i, j in pairs.items()}
        weights = np.zeros((len(rest_old), len(rest_new)))
        for a, b in candidates:
            i, j = rest_old[a], rest_new[b]
            old_parent = old[i].parent
            parent = 1.0 if old_parent is not None and (
                paired_new.get(old_parent) == new[j].parent or old_parent == new[j].parent
            ) else 0.0  # fmt: skip
            position = 1.0 - abs(i / max(len(old), 1) - j / max(len(new), 1))
            score = 0.75 * similarity(old_words[i], new_words[j]) + 0.15 * parent + 0.10 * position
            weights[a, b] = score if score >= THRESHOLD else 0.0
        for a, b in maximum_assignment(weights):
            if weights[a, b] >= THRESHOLD:
                pairs[rest_old[a]] = rest_new[b]

    # 7. Moves: matched pairs outside the longest increasing subsequence of new positions.
    ordered = sorted(pairs.items())
    keep = _lis([j for _, j in ordered])
    moved = {ordered[k][0] for k in range(len(ordered)) if k not in keep}

    # 6. Classify.
    by_new = {j: i for i, j in pairs.items()}
    ops: list[Op] = []
    for j, item in enumerate(new):
        match = by_new.get(j)
        if match is None:
            ops.append(Op(INSERTED, None, j))
            continue
        i = match
        same_text = normalize_text(old[i].text) == normalize_text(item.text)
        path_changed = old[i].path != item.path
        kind = MODIFIED if not same_text else (RENUMBERED if path_changed else UNCHANGED)
        score = 1.0 if same_text else round(similarity(old_words[i], new_words[j]), 4)
        op = Op(kind, i, j, score, moved=i in moved, path_changed=path_changed)
        if not same_text:
            op.words = word_diff(old[i].text, item.text)
        ops.append(op)
    for i in range(len(old)):
        if i not in pairs:
            ops.append(Op(DELETED, i, None))

    # Splits and merges: an unmatched piece contained in a matched counterpart.
    for op in ops:
        if op.kind == INSERTED and op.new is not None:
            for other in ops:
                if (
                    other.old is not None
                    and other.new is not None
                    and _contained(new_words[op.new], old_words[other.old])
                    and not _contained(new_words[op.new], new_words[other.new])
                ):
                    op.split_from = other.old
                    break
        elif op.kind == DELETED and op.old is not None:
            for other in ops:
                if (
                    other.old is not None
                    and other.new is not None
                    and _contained(old_words[op.old], new_words[other.new])
                    and not _contained(old_words[op.old], old_words[other.old])
                ):
                    op.merged_into = other.new
                    break
    return ops


def _lis(values: Sequence[int]) -> set[int]:
    """Indexes of one longest strictly increasing subsequence (patience sorting)."""
    tails: list[int] = []  # value at the end of the best subsequence of each length
    tail_index: list[int] = []
    previous = [-1] * len(values)
    for index, value in enumerate(values):
        position = bisect_left(tails, value)
        if position == len(tails):
            tails.append(value)
            tail_index.append(index)
        else:
            tails[position] = value
            tail_index[position] = index
        previous[index] = tail_index[position - 1] if position else -1
    chosen: set[int] = set()
    cursor = tail_index[-1] if tail_index else -1
    while cursor != -1:
        chosen.add(cursor)
        cursor = previous[cursor]
    return chosen


def word_diff(old: str, new: str) -> list[WordOp]:
    """A word-level diff (``difflib`` on word tokens), merged into runs."""
    a = re.findall(r"\S+", normalize_text(old))
    b = re.findall(r"\S+", normalize_text(new))
    matcher = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    return [
        WordOp(tag, " ".join(a[i1:i2]), " ".join(b[j1:j2]))
        for tag, i1, i2, j1, j2 in matcher.get_opcodes()
    ]
