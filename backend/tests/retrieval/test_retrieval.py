"""Tokenizer, BM25, the vector index, fusion, and search with its mask and diagnostics."""

from __future__ import annotations

from datetime import date
from typing import Any

import numpy as np
import pytest

from inforce.graph.derive import Edge
from inforce.graph.instructions import Action, Op
from inforce.graph.materialize import materialize
from inforce.graph.sections import ELISION, PARAGRAPH, Node, with_lineages
from inforce.retrieval.bm25 import BM25Index
from inforce.retrieval.corpus import Corpus
from inforce.retrieval.embed import (
    HashEmbedder,
    clause_input,
    decode,
    embedding_id,
    embedding_rows,
    encode,
)
from inforce.retrieval.fusion import rrf
from inforce.retrieval.search import NO_MATCH, NO_MATCH_IN_FORCE, Retriever
from inforce.retrieval.tokenize import tokens
from inforce.retrieval.vectors import ExactVectorIndex


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("See § 1010.230(b)(1).", ["see", "1010.230(b)(1)", "1010.230", "(b)(1)"]),
        ("published at 87 FR 59498", ["published", "87fr59498"]),
        ("under 31 U.S.C. 5318(h)", ["under", "31usc5318", "31usc5318(h)"]),
        ("paragraph (a)(1)(ii) of this section", ["paragraph", "(a)(1)(ii)", "section"]),
        ("The FinCEN identifier" + chr(0x2019) + "s report", ["fincen", "identifier", "report"]),
    ],
)
def test_tokens_keep_references_whole_and_in_parts(text: str, expected: list[str]) -> None:
    assert tokens(text) == expected


def test_bm25_scores_only_inside_the_mask() -> None:
    index = BM25Index([["alpha", "beta"], ["alpha"], ["gamma"], ["alpha", "alpha", "gamma"]])
    everything = np.ones(4, dtype=np.bool_)
    scores = index.scores(["alpha"], everything)
    assert scores[2] == 0.0
    assert scores[1] > scores[0]  # shorter document, same count
    masked = index.scores(["alpha"], np.array([True, False, True, False]))
    assert masked[1] == 0.0
    assert masked[3] == 0.0
    # Statistics come from the mask: with one document left, alpha's weight differs.
    assert masked[0] != scores[0]
    assert not index.scores(["alpha"], np.zeros(4, dtype=np.bool_)).any()


def test_exact_vector_index_masks_and_skips_missing_vectors() -> None:
    matrix = np.eye(3, dtype=np.float32)
    index = ExactVectorIndex(matrix, np.array([True, True, False]))
    scores = index.scores(np.array([1, 0, 0], dtype=np.float32), np.array([True, False, True]))
    assert scores[0] == pytest.approx(1.0)
    assert scores[1] == -np.inf  # outside the mask
    assert scores[2] == -np.inf  # no vector


def test_rrf_records_each_rankers_contribution() -> None:
    fused = rrf({"bm25": [3, 1], "vector": [1, 2]})
    assert [f.key for f in fused] == [1, 3, 2]
    assert fused[0].ranks == {"bm25": 2, "vector": 1}
    assert fused[0].score == pytest.approx(1 / 62 + 1 / 61)


def test_vectors_round_trip_through_their_stored_form() -> None:
    vector = HashEmbedder().embed_query("beneficial ownership")
    assert np.array_equal(decode(encode(vector), 384), vector)
    with pytest.raises(ValueError, match="dimensions"):
        decode(encode(vector), 128)
    rows = embedding_rows(HashEmbedder(), ["a b", "a b", "c"], set())
    assert len(rows) == 2  # one row per distinct text
    known = {embedding_id(HashEmbedder().model, "a b")}
    assert len(embedding_rows(HashEmbedder(), ["a b", "c"], known)) == 1


def test_clause_input_leads_with_the_citation() -> None:
    assert (
        clause_input("1010.380", "a/1/i", None, "Any entity.") == "§ 1010.380(a)(1)(i) Any entity."
    )
    assert clause_input("1010.380", "a", "Reports", "Reports required.").startswith(
        "§ 1010.380(a) Reports required."
    )


# -- search on a small derived corpus -------------------------------------------------------------

BASE = date(2020, 1, 1)
CHANGE = date(2022, 1, 1)


def lineage_base(section: str):  # type: ignore[no-untyped-def]
    return lambda path: f"{section}:{path}"


def para(label: str, text: str) -> Node:
    return Node(label, PARAGRAPH, text, marker=f"({label})", level=1)


def small_corpus() -> Corpus:
    baseline = with_lineages(
        Node("", "section", "§ 1.1 Test.", children=(
            para("a", "Each widget dealer keeps a ledger."),
            para("b", "Records are kept for five years."),
        )),
        lineage_base("1.1"),
    )  # fmt: skip
    edge = Edge(
        "ed_1", "fr:1", 0, Op(Action.REVISE, "1.1", "a"),
        Node("", "section", "§ 1.1 Test.", children=(
            Node("e", ELISION, ""), para("a", "Each gadget seller files a return."),
        )),
        CHANGE, CHANGE, CHANGE,
    )  # fmt: skip
    rows = materialize({"1.1": baseline}, [edge], [], {}, baseline_date=BASE,
                       lineage_base=lineage_base)  # fmt: skip
    return Corpus.from_rows(rows.clauses, rows.section_versions)


def retriever(corpus: Corpus) -> Retriever:
    embedder = HashEmbedder()
    inputs = Retriever(corpus).inputs()
    vectors = {r["_id"]: r["vector"] for r in embedding_rows(embedder, inputs, set())}
    return Retriever(corpus, embedder, vectors)


def texts(corpus: Corpus, results: Any) -> list[str]:
    return [corpus.clauses[h.row].text for h in results.hits]


def test_search_returns_only_text_in_force() -> None:
    corpus = small_corpus()
    search = retriever(corpus)
    before = search.search("widget dealer ledger", as_of=date(2021, 6, 1), known_at=CHANGE)
    assert texts(corpus, before)[0] == "Each widget dealer keeps a ledger."
    after = search.search("gadget seller", as_of=date(2023, 6, 1), known_at=CHANGE)
    assert texts(corpus, after)[0] == "Each gadget seller files a return."
    assert "Each widget dealer keeps a ledger." not in texts(corpus, after)


def test_matches_only_outside_the_window_are_not_no_match() -> None:
    corpus = small_corpus()
    search = retriever(corpus)
    outside = search.search("widget", as_of=date(2023, 6, 1), known_at=CHANGE)
    assert outside.hits == []
    assert outside.code == NO_MATCH_IN_FORCE
    assert outside.matches_outside == 1
    (match,) = outside.outside
    assert match.status == "no_longer_in_force"
    successor = corpus.clauses[corpus.position[match.successors[0]]]
    assert successor.text == "Each gadget seller files a return."
    nothing = search.search("zebra violin", as_of=date(2023, 6, 1), known_at=CHANGE)
    assert (nothing.code, nothing.matches_outside) == (NO_MATCH, 0)


def test_knowledge_after_known_at_does_not_exist() -> None:
    """Asked on 2021-12-31 about 2023, the revision of 2022-01-01 is not known yet."""
    corpus = small_corpus()
    search = retriever(corpus)
    early = search.search("gadget seller", as_of=date(2023, 6, 1), known_at=date(2021, 12, 31))
    assert "Each gadget seller files a return." not in texts(corpus, early)
    assert early.code == NO_MATCH  # not even outside the window: it was not known
    old = search.search("widget dealer", as_of=date(2023, 6, 1), known_at=date(2021, 12, 31))
    assert texts(corpus, old)[0] == "Each widget dealer keeps a ledger."
