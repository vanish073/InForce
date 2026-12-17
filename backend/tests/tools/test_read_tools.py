"""The read tools on real text (§ 1010.380 through three rules): outputs, errors, and the window."""

from __future__ import annotations

from datetime import date, timedelta
from functools import cache
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from inforce.domain.timeline import ValidityStatus
from inforce.graph.build import lineage_base
from inforce.graph.materialize import materialize
from inforce.retrieval.corpus import Corpus
from inforce.retrieval.search import Retriever
from inforce.tools.read import SUBPARAGRAPHS, ReadContext, call
from tests import real_corpus


@cache
def ctx() -> ReadContext:
    return real_corpus.context()


def data(tool: str, payload: dict[str, Any], context: ReadContext | None = None) -> Any:
    out = call(context or ctx(), tool, payload)
    assert "error" not in out, out
    return out["data"]


def error(tool: str, payload: dict[str, Any], context: ReadContext | None = None) -> Any:
    out = call(context or ctx(), tool, payload)
    assert "data" not in out, out
    return out["error"]


def test_fetch_clause_returns_the_text_in_force_with_its_interval_and_witness() -> None:
    old = data("fetch_clause", {"doc_ref": "31 CFR 1010.380(a)(1)(iii)", "as_of": "2024-06-01"})
    assert old["text"].startswith("Any domestic reporting company created before January 1, 2024")
    assert old["interval"] == {"valid_from": "2024-01-01", "valid_until": "2025-03-26"}
    assert old["witness"]  # the edges that ended it
    new = data(
        "fetch_clause", {"doc_ref": "1010.380", "path": "(a)(1)(iii)", "as_of": "2025-06-01"}
    )
    assert new["text"].startswith("Any entity that no longer meets the criteria")
    assert new["clause_id"] != old["clause_id"]
    assert new["parent_path"] == "a/1"
    again = data("fetch_clause", {"clause_id": new["clause_id"], "as_of": "2025-06-01"})
    assert again == new


def test_fetch_clause_reads_a_list_in_one_call() -> None:
    """The lead-ins above a clause and its subparagraphs, in document order, each with its own
    id, citation and interval; past the size limit the rest are named in ``more``."""
    initial = data("fetch_clause", {"doc_ref": "1010.380(a)(1)", "as_of": "2025-06-01"})
    assert [c["citation"] for c in initial["context"]] == ["31 CFR 1010.380(a)"]
    items = [s["citation"] for s in initial["subparagraphs"]]
    assert items[:3] == ["31 CFR 1010.380(a)(1)(i)", "31 CFR 1010.380(a)(1)(ii)",
                         "31 CFR 1010.380(a)(1)(iii)"]  # fmt: skip
    assert all(s["interval"]["valid_from"] <= "2025-06-01" for s in initial["subparagraphs"])
    leaf = data("fetch_clause", {"doc_ref": "1010.380(a)(1)(ii)", "as_of": "2025-06-01"})
    assert leaf["subparagraphs"] == leaf["more"] == []
    assert [c["citation"] for c in leaf["context"]] == ["31 CFR 1010.380(a)",
                                                        "31 CFR 1010.380(a)(1)"]  # fmt: skip
    whole = data("fetch_clause", {"doc_ref": "1010.380", "as_of": "2025-06-01"})
    shown = sum(len(s["text"]) for s in whole["subparagraphs"])
    assert shown <= SUBPARAGRAPHS
    assert whole["more"]  # the section is longer than one call returns
    assert set(whole["more"]).isdisjoint(s["citation"] for s in whole["subparagraphs"])


def test_fetch_clause_takes_a_path_with_a_clause_id() -> None:
    parent = data("fetch_clause", {"doc_ref": "1010.380(a)(1)", "as_of": "2025-06-01"})
    for path in ("(a)(1)(ii)", "a/1/ii", "(ii)", "ii"):  # absolute, or under that clause
        child = data("fetch_clause", {"clause_id": parent["clause_id"], "path": path,
                                      "as_of": "2025-06-01"})  # fmt: skip
        assert child["citation"] == "31 CFR 1010.380(a)(1)(ii)", path
    other = data("fetch_clause", {"clause_id": parent["clause_id"], "path": "(b)",
                                  "as_of": "2025-06-01"})  # fmt: skip
    assert other["citation"] == "31 CFR 1010.380(b)"  # a path of the same section
    both = {"clause_id": parent["clause_id"], "doc_ref": "1010.380", "as_of": "2025-06-01"}
    assert error("fetch_clause", both)["code"] == "INVALID_ARGUMENT"


def test_fetch_clause_errors_say_why_and_never_carry_text() -> None:
    old_id = data("fetch_clause", {"doc_ref": "1010.380(a)(1)(iii)", "as_of": "2024-06-01"})[
        "clause_id"
    ]
    withdrawn = error("fetch_clause", {"clause_id": old_id, "as_of": "2025-06-01"})
    assert withdrawn["code"] == "WITHDRAWN_AS_OF"
    assert withdrawn["successors"] == []  # (a)(1)(iii) was removed; its lineage ended
    assert withdrawn["edges"]
    later = error("fetch_clause", {"doc_ref": "1010.380", "path": "a/2/vi", "as_of": "2024-06-01"})
    assert (later["code"], later["effective_from"]) == ("NOT_YET_EFFECTIVE", "2025-03-26")
    missing = error("fetch_clause", {"doc_ref": "1010.380", "path": "(z)", "as_of": "2024-06-01"})
    assert missing["code"] == "UNKNOWN_REFERENCE"
    unknown = error("fetch_clause", {"doc_ref": "31 CFR 1020.220", "as_of": "2024-06-01"})
    assert unknown["code"] == "UNKNOWN_REFERENCE"
    assert unknown["candidates"][0]["ref"] == "31 CFR 1020.220"
    before = error("fetch_clause", {"doc_ref": "1010.380", "as_of": "2023-06-01"})
    assert (before["code"], before["effective_from"]) == ("NOT_YET_EFFECTIVE", "2024-01-01")
    for err in (withdrawn, later, missing, unknown, before):
        assert "text" not in err


def test_invalid_arguments_name_the_field() -> None:
    assert error("fetch_clause", {"as_of": "2024-06-01"})["code"] == "INVALID_ARGUMENT"
    no_date = error("search", {"query": "beneficial owner"})
    assert (no_date["code"], no_date["field"]) == ("INVALID_ARGUMENT", "as_of")
    too_many = error("search", {"query": "x", "as_of": "2024-06-01", "k": 11})
    assert too_many["field"] == "k"
    assert error("delete_everything", {})["field"] == "tool"


def test_search_hits_are_in_force_and_say_how_they_ranked() -> None:
    found = data("search", {"query": "public utility exemption", "as_of": "2025-06-01", "k": 3})
    assert found["hits"]
    top = found["hits"][0]
    assert top["citation"].startswith("31 CFR 1010.380(c)(2)(xvi)")
    assert top["scores"]["ranks"]
    assert found["in_force"] > 0


def test_no_match_and_no_match_in_force_are_different_errors() -> None:
    assert error("search", {"query": "zebra violin", "as_of": "2025-06-01"})["code"] == "NO_MATCH"
    # Before § 1010.380 takes effect, none of its clauses is in force: every match is outside
    # the window, and the error says so instead of "no match".
    early = error("search", {"query": "beneficial owner", "as_of": "2023-06-01",
                             "sections": ["1010.380"]})  # fmt: skip
    assert early["code"] == "NO_MATCH_IN_FORCE"
    assert "successors" in early


def test_outline_lists_paths_and_headings_only() -> None:
    out = data("outline", {"doc_ref": "31 CFR 1010.380", "as_of": "2025-06-01", "depth": 1})
    assert [e["path"] for e in out["entries"]] == ["a", "b", "c", "d", "e", "f", "g"]
    assert out["interval"] == {"valid_from": "2025-03-26", "valid_until": "2026-08-14"}
    assert all("text" not in e for e in out["entries"])


def test_resolve_reference_scores_candidates() -> None:
    rule = data("resolve_reference", {"text": "the 2025 beneficial ownership interim final rule"})
    assert rule["candidates"][0]["ref"] == "fr:2025-05199"
    page = data("resolve_reference", {"text": "90 FR 13688"})
    assert page["candidates"][0] == {
        "kind": "fr_document", "ref": "fr:2025-05199", "score": 1.0, "reason": "first page",
        "title": real_corpus.TITLES["2025-05199"],
    }  # fmt: skip
    section = data("resolve_reference", {"text": "§ 1010.380(a)(1)"})
    assert section["candidates"][0]["ref"] == "31 CFR 1010.380(a)(1)"
    bare = data("resolve_reference", {"text": "1010.380(a)(1)"})  # how models often write it
    assert bare["candidates"][0]["ref"] == "31 CFR 1010.380(a)(1)"
    assert error("resolve_reference", {"text": "1099.1"})["code"] == "UNKNOWN_REFERENCE"
    assert error("resolve_reference", {"text": "the moon treaty"})["code"] == "UNKNOWN_REFERENCE"


def test_history_is_ids_and_dates_only_and_respects_known_at() -> None:
    now = data("history", {"doc_ref": "1010.380"})
    assert [v["interval"]["valid_from"] for v in now["versions"]] == [
        "2024-01-01", "2024-10-18", "2025-03-26", "2026-08-14",
    ]  # fmt: skip
    assert {e["type"] for e in now["edges"]} >= {"amends_substitute", "consolidates_into"}
    earlier = data("history", {"doc_ref": "1010.380"}, ctx().at(date(2024, 12, 1)))
    assert [v["interval"] for v in earlier["versions"]] == [
        {"valid_from": "2024-01-01", "valid_until": "2024-10-18"},
        {"valid_from": "2024-10-18", "valid_until": None},  # 2025-05199 not published yet
    ]
    assert all(e["recorded_at"] <= "2024-12-01" for e in earlier["edges"])
    clause = data("fetch_clause", {"doc_ref": "1010.380(a)(1)(iii)", "as_of": "2025-06-01"})
    lineage = next(c.lineage_id for c in ctx().corpus.clauses if c.id == clause["clause_id"])
    moved = data("history", {"lineage_id": lineage})
    assert [v["path"] for v in moved["versions"]] == ["a/1/iv", "a/1/iii"]  # redesignated


def test_diff_marks_old_text_historical() -> None:
    versions = [v.id for v in ctx().corpus.by_section["1010.380"]]
    out = data("diff", {"old_version": versions[1], "new_version": versions[2]})
    assert out["counts"]["unchanged"] > 100
    modified = [op for op in out["ops"] if op["kind"] == "modified"]
    assert modified
    assert all(op["historical"] for op in out["ops"])
    pages, cursor = [], 0
    while cursor is not None:
        page = data(
            "diff", {"old_version": versions[1], "new_version": versions[2], "cursor": cursor}
        )
        pages += page["ops"]
        cursor = page["next_cursor"]
        assert page["truncated"] == (cursor is not None)
    assert len(pages) == sum(out["counts"].values())
    assert pages[:100] == out["ops"]
    unknown = error(
        "diff", {"old_version": "derived:31/9.9@2020-01-01~0", "new_version": versions[0]}
    )
    assert (unknown["code"], unknown["field"]) == ("UNKNOWN_REFERENCE", "old_version")


# -- the window, for random dates -----------------------------------------------------------------

DAYS = st.integers(min_value=0, max_value=5 * 365).map(lambda n: date(2023, 6, 1) + timedelta(n))
WORDS = ["beneficial", "owner", "report", "company", "foreign", "30", "days", "exemption",
         "identifier", "January", "utility", "trust", "1010.380(a)(1)", "applicant"]  # fmt: skip


KNOWLEDGE = [
    date(2024, 1, 1), date(2024, 10, 18), date(2024, 12, 1), date(2025, 3, 26),
    date(2026, 8, 14), real_corpus.KNOWN,
]  # fmt: skip


@st.composite
def requests(draw: st.DrawFn) -> tuple[str, dict[str, Any], date]:
    corpus = ctx().corpus
    as_of = draw(DAYS).isoformat()
    known_at = draw(st.sampled_from(KNOWLEDGE))
    tool = draw(st.sampled_from(["search", "fetch_id", "fetch_path", "outline"]))
    if tool == "search":
        query = " ".join(draw(st.lists(st.sampled_from(WORDS), min_size=1, max_size=4)))
        return "search", {"query": query, "as_of": as_of, "k": 10}, known_at
    clause = draw(st.sampled_from(corpus.clauses))
    if tool == "fetch_id":
        return "fetch_clause", {"clause_id": clause.id, "as_of": as_of}, known_at
    if tool == "fetch_path":
        return (
            "fetch_clause",
            {"doc_ref": clause.section, "path": clause.path, "as_of": as_of},
            known_at,
        )
    return "outline", {"doc_ref": clause.section, "as_of": as_of, "depth": 8}, known_at


def returned_clause_ids(tool: str, out: dict[str, Any]) -> list[str]:
    if tool == "search":
        return [h["clause_id"] for h in out["hits"]]
    if tool == "fetch_clause":  # the clause, the lead-ins around it and its subparagraphs
        return [out["clause_id"]] + [x["clause_id"] for x in out["context"] + out["subparagraphs"]]
    return [e["clause_id"] for e in out["entries"]]


@settings(max_examples=400, deadline=None, derandomize=True,
          suppress_health_check=[HealthCheck.too_slow])  # fmt: skip
@given(requests())
def test_no_read_tool_returns_a_clause_outside_its_interval(
    request: tuple[str, dict[str, Any], date],
) -> None:
    tool, payload, known_at = request
    context = ctx().at(known_at)
    out = call(context, tool, payload)
    as_of = date.fromisoformat(payload["as_of"])
    if "error" in out:
        assert "text" not in out["error"]
        assert out["error"]["code"] != "INVALID_ARGUMENT"
        return
    for clause_id in returned_clause_ids(tool, out["data"]):
        clause = context.corpus.clauses[context.corpus.position[clause_id]]
        assert clause.status(as_of, known_at) is ValidityStatus.IN_FORCE
        revision = clause.revision(known_at)
        assert revision is not None
        assert revision.recorded_at <= known_at  # nothing learned after known_at


def test_a_fetched_civil_penalty_comes_with_the_inflation_table_in_force() -> None:
    """Penalty amounts are adjusted each year in § 1010.821's table, not where they are stated
    (pair-penalty-msb-2022: "$5,000" answered where the table said $8,708, then $9,250)."""
    rows = materialize(
        {"1010.821": real_corpus.ecfr("1010.821", "2016-12-23"),
         "1010.230": real_corpus.ecfr("1010.230", "2017-09-28")},
        [], [], {}, baseline_date=date(2017, 9, 28), lineage_base=lineage_base,
    )  # fmt: skip
    penalty = "Any person who fails to comply shall be liable for a civil penalty of $5,000."
    clauses = [
        {**c, "text": penalty} if (c["section"], c["path"]) == ("1010.230", "a") else c
        for c in rows.clauses
    ]
    corpus = Corpus.from_rows(clauses, rows.section_versions)
    context = ReadContext(corpus=corpus, retriever=Retriever(corpus), documents=[], edges=[],
                          known_at=real_corpus.KNOWN)  # fmt: skip
    as_of = {"as_of": "2020-01-02"}
    item = data("fetch_clause", {"doc_ref": "31 CFR 1010.230(a)", **as_of}, context)
    tables = item["adjusted_in"]
    assert [t["citation"] for t in tables] == ["31 CFR 1010.821"]
    assert "Money Transmitting Business" in tables[0]["text"]
    assert data("fetch_clause", {"doc_ref": "31 CFR 1010.230", **as_of}, context)["adjusted_in"]
    for quiet in ("31 CFR 1010.230(b)", "31 CFR 1010.821"):  # no penalty; the table itself
        assert data("fetch_clause", {"doc_ref": quiet, **as_of}, context)["adjusted_in"] == []
