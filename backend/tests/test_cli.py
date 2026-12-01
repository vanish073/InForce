"""The ``inforce parse | load | report`` commands on the offline corpus."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from inforce import cli
from inforce.graph.materialize import write_rows
from inforce.retrieval.search import Retriever
from inforce.store import mongo
from inforce.store.base import MemoryStore
from inforce.store.schema import DOCUMENTS, EDGES, EMBEDDINGS, SECTION_VERSIONS
from tests import real_corpus


def test_parse_checks_every_text(fixture_corpus: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["parse", "--data-dir", str(fixture_corpus)]) == 0
    out = capsys.readouterr().out
    assert "texts parsed:   486 ({'ecfr_section_version': 342, 'fr_document': 144})" in out
    assert "without text:   21" in out
    assert "FAILED" not in out
    assert "TEXT LOST" not in out


def test_parse_shows_one_tree(fixture_corpus: Path, capsys: pytest.CaptureFixture[str]) -> None:
    doc = "ecfr:31/1010.230@2016-12-23"
    assert cli.main(["parse", "--data-dir", str(fixture_corpus), "--doc", doc, "--show"]) == 0
    out = capsys.readouterr().out
    assert f"== {doc}" in out
    assert "  b/1 [paragraph] (1) " in out
    assert "texts parsed:   1 " in out


def test_parse_rejects_an_unknown_id(
    fixture_corpus: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["parse", "--data-dir", str(fixture_corpus), "--doc", "fr:nope"]) == 2
    assert "not in the catalog: fr:nope" in capsys.readouterr().err


def test_report_writes_json_and_markdown(fixture_corpus: Path, tmp_path: Path) -> None:
    out = tmp_path / "report"
    assert cli.main(["report", "--data-dir", str(fixture_corpus), "--out", str(out)]) == 0
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["corpus"]["manifest_records"] == 507
    assert report["corpus"]["without_text"] == 21
    assert report["corpus"]["ecfr_up_to_date_as_of"] == "2026-11-10"
    assert report["summary"]["passed"] is True
    assert report["summary"]["documents"] == 486
    assert "# Parse quality report" in (out / "report.md").read_text(encoding="utf-8")
    # Deterministic: a second run writes the same bytes.
    first = (out / "report.json").read_bytes()
    assert cli.main(["report", "--data-dir", str(fixture_corpus), "--out", str(out)]) == 0
    assert (out / "report.json").read_bytes() == first


def test_load_without_a_database_explains_how_to_start_one(
    fixture_corpus: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unavailable(uri: str, **_: object) -> mongo.MongoStore:
        raise mongo.StoreUnavailableError(f"cannot reach MongoDB at {uri}: refused")

    monkeypatch.setattr(mongo, "connect", unavailable)
    code = cli.main(["load", "--data-dir", str(fixture_corpus), "--mongodb-uri", "mongodb://x"])
    assert code == 2
    assert "make mongo-up" in capsys.readouterr().err


class _ClosableMemoryStore(MemoryStore):
    """A MemoryStore with the context-manager surface ``load`` uses on a MongoStore."""

    class _Db:
        name = "memory"

    db = _Db()

    def __enter__(self) -> _ClosableMemoryStore:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def close(self) -> None:
        return None


def test_load_reports_a_second_run_as_unchanged(
    fixture_corpus: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _ClosableMemoryStore()
    monkeypatch.setattr(mongo, "connect", lambda uri, **_: store)
    assert cli.main(["load", "--data-dir", str(fixture_corpus)]) == 0
    assert "documents:      507 inserted" in capsys.readouterr().out
    assert cli.main(["load", "--data-dir", str(fixture_corpus)]) == 0
    out = capsys.readouterr().out
    assert "changed rows:   0" in out
    assert store.count(DOCUMENTS) == 507


def test_load_into_mongodb(
    fixture_corpus: Path,
    mongo_store: mongo.MongoStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(mongo, "connect", lambda uri, **_: mongo_store)
    mongo_store.close = lambda: None  # type: ignore[method-assign]  # the fixture closes it
    assert cli.main(["load", "--data-dir", str(fixture_corpus)]) == 0
    assert cli.main(["load", "--data-dir", str(fixture_corpus)]) == 0
    assert "changed rows:   0" in capsys.readouterr().out
    assert mongo_store.count(DOCUMENTS) == 507


def test_graph_writes_its_report_and_loads_idempotently(
    fixture_corpus: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """On the offline corpus most texts are synthetic, so the check against eCFR fails (the rule
    that adds § 1010.380 has no real text there) and the command says so with exit code 1."""
    store = _ClosableMemoryStore()
    monkeypatch.setattr(mongo, "connect", lambda uri, **_: store)
    out = tmp_path / "validity"
    args = ["graph", "--data-dir", str(fixture_corpus), "--out", str(out), "--load"]
    assert cli.main(args) == 1
    printed = capsys.readouterr().out
    assert "against eCFR:" in printed
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["passed"] is False
    assert report["oracle"]["summary"]["mismatch"] > 0
    assert report["instructions"]["total"] == sum(report["instructions"]["by_outcome"].values())
    assert "# Validity report" in (out / "report.md").read_text(encoding="utf-8")
    assert store.count(EDGES) == sum(report["edges"]["by_type"].values())
    assert store.count(SECTION_VERSIONS) == report["derivation"]["section_versions"]
    first = (out / "report.json").read_bytes()
    snapshot = store.snapshot()
    assert cli.main(args) == 1
    assert (out / "report.json").read_bytes() == first  # deterministic
    assert store.snapshot() == snapshot  # a second load changes nothing


def test_embed_fills_the_cache_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _ClosableMemoryStore()
    write_rows(store, real_corpus.materialized())
    monkeypatch.setattr(mongo, "connect", lambda uri, **_: store)
    assert cli.main(["embed", "--embedder", "hash"]) == 0
    first = capsys.readouterr().out
    assert "model:          test/hash-384" in first
    distinct = len(set(Retriever(real_corpus.corpus()).inputs()))
    assert store.count(EMBEDDINGS) == distinct
    assert cli.main(["embed", "--embedder", "hash"]) == 0
    assert "0 inserted, 0 updated" in capsys.readouterr().out  # a cache: nothing twice
    assert cli.main(["embed", "--embedder", "none"]) == 2


def test_eval_check_gold_checks_labels_against_ecfr(
    fixture_corpus: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """§ 1010.380 as of 2024-01-01 is a real fixture text: one consistent task, one that is not."""
    good = """
- id: fixture-boi
  type: as_of_question
  question: By when must a company that existed before 2024 file?
  point:
    as_of: 2024-03-01
    known_at: 2024-03-01
    must_include: [{fact: "January 1, 2025", values: ["not later than January 1, 2025"]}]
    required_citations: [["ecfr:31/1010.380#a/1/iii"]]
    evidence:
      - clause: "ecfr:31/1010.380#a/1/iii"
        quote: "shall file a report not later than January 1, 2025."
"""
    gold = tmp_path / "gold"
    gold.mkdir()
    (gold / "a.yaml").write_text(good, encoding="utf-8")
    args = ["eval", "check-gold", "--data-dir", str(fixture_corpus), "--gold", str(gold)]
    assert cli.main(args) == 0
    assert "gold tasks:     1 (1 entries)" in capsys.readouterr().out
    (gold / "a.yaml").write_text(good.replace("January 1, 2025.", "January 1, 2026."),
                                 encoding="utf-8")  # fmt: skip
    assert cli.main(args) == 1
    assert "PROBLEM fixture-boi: the quote is not in" in capsys.readouterr().out


def test_serve_reads_its_port_and_build_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn

    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    seen: dict[str, object] = {}
    monkeypatch.setattr(mongo, "connect", lambda uri, **_: _ClosableMemoryStore())
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: seen.update(app=app, **options))
    monkeypatch.setenv("PORT", "10000")
    monkeypatch.setenv("INFORCE_EMBEDDER", "none")  # no model load in a unit test
    monkeypatch.setenv("INFORCE_STATIC_DIR", str(tmp_path))
    code = cli.main(["serve", "--host", "0.0.0.0", "--forwarded-allow-ips", "*"])
    assert code == 0
    assert (seen["host"], seen["port"], seen["forwarded_allow_ips"]) == ("0.0.0.0", 10000, "*")
    assert seen["proxy_headers"] is True
    paths = {getattr(route, "path", "") for route in seen["app"].routes}  # type: ignore[attr-defined]
    assert "/{path:path}" in paths  # the workbench is mounted


def test_serve_without_a_database_prints_no_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    uri = "mongodb+srv://reader:hunter2@cluster0.x.mongodb.net/inforce"
    monkeypatch.setattr(
        mongo,
        "connect",
        lambda u, **_: (_ for _ in ()).throw(
            mongo.StoreUnavailableError(f"cannot reach MongoDB at {mongo.redact(u)}")
        ),
    )
    assert cli.main(["serve", "--mongodb-uri", uri]) == 2
    err = capsys.readouterr().err
    assert "hunter2" not in err
    assert "reader:***@" in err
