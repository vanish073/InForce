"""The systems under test, the runner, and the report, scoreboard and README writers."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pytest

from inforce.eval import report
from inforce.eval.gold import Task
from inforce.eval.labels import Labels, LabelVersion, norm
from inforce.eval.run import run
from inforce.eval.systems import (
    FR_COMMENTARY,
    FR_REGTEXT,
    REGULATION,
    Chunk,
    ChunkSystem,
    RulesSystem,
    VectorCache,
    _chunk,
)
from inforce.retrieval.embed import HashEmbedder
from tests import real_corpus


def test_chunks_respect_size_and_never_mix_regions() -> None:
    lines = [
        (FR_COMMENTARY, None, "one two three four five"),
        (FR_COMMENTARY, None, "six seven"),
        (FR_REGTEXT, "1010.380", "(a) eight nine"),
    ]
    assert list(_chunk(lines, 4)) == [
        (FR_COMMENTARY, None, "one two three four"),
        (FR_COMMENTARY, None, "five six seven"),
        (FR_REGTEXT, "1010.380", "(a) eight nine"),
    ]


def chunk(id_: str, text: str, published: date, latest: bool) -> Chunk:
    return Chunk(id_, f"doc-{id_}", "section", "1099.1", REGULATION, published, latest, text)


def test_chunk_systems_filter_by_publication_or_by_latest_version() -> None:
    chunks = [
        chunk("old", "banks file reports within fifteen days", date(2016, 1, 1), False),
        chunk("new", "banks file reports within thirty days", date(2022, 1, 1), True),
    ]
    embedder = HashEmbedder()
    matrix = np.stack(embedder.embed_documents([c.text for c in chunks]))
    b0 = ChunkSystem("B0", chunks, matrix, embedder)
    b1 = ChunkSystem("B1", chunks, matrix, embedder, publication_filter=True)
    b2 = ChunkSystem("B2", chunks, matrix, embedder, latest_only=True)
    question = "banks file reports within fifteen days"
    assert b0.answer(question, date(2018, 1, 1), date(2018, 1, 1)).citations[0].ref == "old"
    assert [c.ref for c in b1.answer(question, date(2018, 1, 1), date(2018, 1, 1)).context] == [
        "old"
    ]
    assert [c.ref for c in b2.answer(question, date(2018, 1, 1), date(2018, 1, 1)).context] == [
        "new"
    ]


def test_the_vector_cache_embeds_each_text_once(tmp_path: Path) -> None:
    calls: list[int] = []

    class Counting(HashEmbedder):
        def embed_documents(self, texts):  # type: ignore[no-untyped-def]
            calls.append(len(texts))
            return super().embed_documents(texts)

    path = tmp_path / "cache.npz"
    first = VectorCache(path, Counting()).matrix(["a b", "c d", "a b"])
    again = VectorCache(path, Counting()).matrix(["c d", "a b"])
    assert calls == [2]  # two distinct texts, embedded once, then read from the file
    assert np.array_equal(first[1], again[0])


def test_rules_system_hands_off_when_nothing_matches() -> None:
    system = RulesSystem(real_corpus.context())
    nothing = system.answer("zebra violin", date(2025, 6, 1), date(2025, 6, 1))
    assert nothing.hand_off == "OUT_OF_COVERAGE"
    before = system.answer("beneficial owner report", date(2023, 6, 1), date(2023, 6, 1))
    assert before.hand_off in ("OUT_OF_COVERAGE", "NOT_IN_FORCE")
    found = system.answer("public utility exemption", date(2025, 6, 1), date(2025, 6, 1))
    assert found.hand_off is None
    assert len(found.citations) <= 3 <= len(found.context)


def test_run_and_report(tmp_path: Path) -> None:
    labels = Labels()
    labels.add(LabelVersion("1099.1", date(2020, 1, 1), False, False,
                            {"a": norm("banks file reports within thirty days")},
                            norm("(a) banks file reports within thirty days")))  # fmt: skip
    tasks = [
        Task.model_validate({
            "id": "q-1", "type": "as_of_question",
            "question": "banks file reports within thirty days",
            "point": {"as_of": "2021-01-04", "known_at": "2021-01-04",
                      "must_include": [{"fact": "30", "values": ["thirty days"]}],
                      "required_citations": [["ecfr:31/1099.1#a"]]},
        }),
        Task.model_validate({
            "id": "c-1", "type": "change_task", "question": "q", "document": "fr:1",
            "known_at": "2020-01-01",
            "edges": [{"type": "withdraws", "dst": "ecfr:31/1099.1", "effective_on": "2020-02-03"}],
        }),
    ]  # fmt: skip
    chunks = [chunk("new", "banks file reports within thirty days", date(2019, 1, 1), True)]
    embedder = HashEmbedder()
    system = ChunkSystem(
        "B0", chunks, np.stack(embedder.embed_documents([chunks[0].text])), embedder
    )
    result = run(tasks, [system], labels)
    data = result["systems"]["B0"]
    assert data["not_run"] == {"change_task": 1}
    assert data["summary"]["task_success"] == 1.0
    assert data["summary"]["stale_citation_rate_output"] == 0.0
    result.update({"date": "2026-12-01", "git_sha": "abc", "tasks": 2, "entries": 2, "cite": 3})
    json_path, md_path = report.write(result, tmp_path / "reports")
    assert json_path.name == "2026-12-01-abc.json"
    assert "B0 plain vector RAG" in md_path.read_text(encoding="utf-8")
    (baseline,) = report.write_baselines(result, tmp_path / "baselines")
    assert baseline.name == "B0.json"
    readme = tmp_path / "README.md"
    before = f"# x\n\n{report.START}\nPREVIOUS-SCOREBOARD\n{report.END}\n\nafter\n"
    readme.write_text(before, encoding="utf-8")
    report.update_readme(result, readme)
    text = readme.read_text(encoding="utf-8")
    assert "PREVIOUS-SCOREBOARD" not in text
    assert "| B0 plain vector RAG" in text
    assert text.endswith("after\n")
    readme.write_text("no markers", encoding="utf-8")
    with pytest.raises(ValueError, match="no scoreboard markers"):
        report.update_readme(result, readme)
