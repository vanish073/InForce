"""``inforce ask``: a verified answer, a durable run, and resume by id."""

from __future__ import annotations

import json
import os
from datetime import date
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from inforce import cli
from inforce.agent.ask import Question, UnknownRun, ask, render, stored_question
from inforce.agent.loop import ANSWERED
from inforce.llm import config as cfg
from inforce.llm.cassette import Mode
from inforce.llm.gateway import Gateway
from inforce.store import mongo
from inforce.store.base import MemoryStore
from inforce.store.schema import DERIVED_CLAUSES, RUNS, SECTION_VERSIONS
from inforce.tools.read import ReadContext
from tests import real_corpus
from tests.agent.test_loop import ANSWER, _fetch_top, _search, _submit
from tests.llm.fakes import ScriptedAdapter, provider, reply

QUESTION = Question("What ownership share makes a beneficial owner?", date(2024, 6, 3),
                    date(2024, 6, 3))  # fmt: skip
QUOTE = "owns 25 percent or more of the equity interests"
SUPPORTED = reply(("verdict", {"label": "SUPPORTED", "reason": "stated", "quote": QUOTE}))


@cache
def context() -> ReadContext:
    return real_corpus.context()


def script() -> list[Any]:
    return [_search, _fetch_top, _submit, SUPPORTED]


def test_ask_answers_verifies_and_renders() -> None:
    store = MemoryStore()
    gateway = Gateway(provider(), {}, adapter=ScriptedAdapter(script()))
    result = ask(store, gateway, context(), QUESTION, "ask-1")
    assert (result.status, result.answer) == (ANSWERED, ANSWER)
    assert result.verification is not None
    assert result.verification["ok"]
    text = render(result)
    assert ANSWER in text
    assert "31 CFR 1010.230(d)(1) (in force 2024-01-01 to further notice)" in text
    assert "Verifier: passed (SUPPORTED); answers sent back: 0" in text
    assert store.get(RUNS, "ask-1")["status"] == ANSWERED  # type: ignore[index]
    assert stored_question(store, "ask-1") == QUESTION
    with pytest.raises(UnknownRun):
        stored_question(store, "ask-nope")


def test_a_killed_ask_resumes_from_its_id(tmp_path: Path) -> None:
    recorder = Gateway(provider(), {}, cassettes=tmp_path, mode=Mode.RECORD,
                       adapter=ScriptedAdapter(script()))  # fmt: skip
    expected = ask(MemoryStore(), recorder, context(), QUESTION, "ask-1")

    class Crash(BaseException):
        pass

    store = MemoryStore()
    replay = Gateway(provider(), {}, cassettes=tmp_path, mode=Mode.REPLAY,
                     adapter=ScriptedAdapter([]))  # fmt: skip
    calls = 0

    def crash(name: str) -> None:
        nonlocal calls
        calls += 1
        if name == "tool_results" and calls > 4:
            raise Crash

    from inforce.agent.loop import AsOfTask, Budget, Run
    from inforce.agent.runlog import RunLog
    from inforce.verify.verifier import Verifier

    task = AsOfTask(QUESTION.text, QUESTION.as_of, QUESTION.known_at)
    with pytest.raises(Crash):
        Run(replay, context(), task, Budget(), log=RunLog(store, "ask-1"),
            verifier=Verifier(replay), checkpoint=crash).run()  # fmt: skip
    again = Gateway(provider(), {}, cassettes=tmp_path, mode=Mode.REPLAY,
                    adapter=ScriptedAdapter([]))  # fmt: skip
    resumed = ask(store, again, context(), stored_question(store, "ask-1"), "ask-1")
    assert (resumed.status, resumed.answer) == (expected.status, expected.answer)
    assert resumed.verification == expected.verification


# -- the command, end to end, on MongoDB ----------------------------------------------------------


def test_the_ask_command_answers_and_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    uri = os.environ.get("INFORCE_TEST_MONGODB_URI")
    if not uri:
        pytest.skip("set INFORCE_TEST_MONGODB_URI to run the MongoDB tests (CI does)")
    # A provider the command can name, whose replies were recorded by the same scripted model.
    config = tmp_path / "providers.toml"
    config.write_text(
        '[providers.scripted]\nkind = "openai_compatible"\nbase_url = "https://scripted.invalid/v1"'
        '\nfree_tier = true\n[providers.scripted.routes.planner]\nmodel = "test-model"\n'
        'max_tokens = 1024\n[providers.scripted.routes.small]\nmodel = "test-model"\n'
        "max_tokens = 512\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(cfg.CONFIG_ENV, str(config))
    providers = cfg.load(config)
    cassettes = tmp_path / "cassettes"
    database = f"inforce_ask_{os.getpid()}"
    store = mongo.connect(uri, database=database)
    try:
        rows = real_corpus.materialized()
        store.upsert(DERIVED_CLAUSES, rows.clauses)
        store.upsert(SECTION_VERSIONS, rows.section_versions)
        # Record with the context the command will build (from the database, BM25 only).
        from inforce.tools.context import load_context

        recorder = Gateway(providers["scripted"], providers, cassettes=cassettes, mode=Mode.RECORD,
                           adapter=ScriptedAdapter(script()))  # fmt: skip
        ask(MemoryStore(), recorder, load_context(store, None, QUESTION.known_at), QUESTION,
            "ask-cli")  # fmt: skip
        base = ["ask", "--mongodb-uri", f"{uri.split('?')[0].rstrip('/')}/{database}?"
                + (uri.split("?")[1] if "?" in uri else ""), "--embedder", "none",
                "--llm-provider", "scripted", "--cassettes", "replay",
                "--cassette-dir", str(cassettes)]  # fmt: skip
        argv = [*base, QUESTION.text, "--as-of", "2024-06-03", "--known-at", "2024-06-03",
                "--run-id", "ask-cli", "--json"]  # fmt: skip
        assert cli.main(argv) == 0
        first = json.loads(capsys.readouterr().out)
        assert (first["status"], first["answer"]) == (ANSWERED, ANSWER)
        assert cli.main([*base, "--resume", "ask-cli", "--json"]) == 0
        again = json.loads(capsys.readouterr().out)
        assert again == first  # finished: the same result, nothing called again
        assert cli.main([*base, "--resume", "ask-nope"]) == 2
        assert "no ask run" in capsys.readouterr().err
    finally:
        store.client.drop_database(database)
        store.client.close()
