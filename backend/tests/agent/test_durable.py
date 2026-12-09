"""Durable runs (DESIGN §12, decisions 2 and 3): log, resume, idempotent writes, segments,
retention. In-process: a crash is an exception at a checkpoint (the SIGKILL version, across
processes and on MongoDB, is ``test_kill_resume``)."""

from __future__ import annotations

import json
from datetime import date
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from inforce.agent.loop import ANSWERED, HANDED_OFF, AsOfTask, Budget, Run, RunResult
from inforce.agent.runlog import Retention, RunLog, RunLogConflict, prune
from inforce.agent.tools import AS_OF_TOOLS, SYSTEM
from inforce.agent.write import STAGE_EDGE, idempotency_key, stage_edge
from inforce.llm.cassette import Mode
from inforce.llm.gateway import Gateway
from inforce.llm.types import Json, Message, Request
from inforce.store.base import MemoryStore
from inforce.store.schema import PROPOSALS, RUN_EVENTS, RUNS
from inforce.tools.read import ReadContext
from tests import real_corpus
from tests.agent.durable_task import Offline, StagingTask, StatelessScript
from tests.llm.fakes import ScriptedAdapter, provider, reply, tool_outputs

BUDGET = Budget(steps=10)


class Crash(BaseException):
    """A crash at a checkpoint: nothing in the loop catches it, as nothing survives SIGKILL."""


@cache
def context() -> ReadContext:
    return real_corpus.context()


def comparable(result: RunResult) -> dict[str, Any]:
    """A result without what legitimately differs between an original run and a resumed one."""
    body = result.to_json()
    body.pop("run_id")
    body["provider"] = body["provider"].split(" (")[0]  # "scripted (record)": the mode differs
    body["calls"] = [{k: v for k, v in c.items() if k != "cassette"} for c in body["calls"]]
    body["totals"] = {k: v for k, v in body["totals"].items() if k != "spent_usd"}
    return body


@pytest.fixture(scope="module")
def reference(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, RunResult, list[str]]:
    """The uninterrupted run, recorded: its cassettes, its result and its checkpoints."""
    cassettes = tmp_path_factory.mktemp("cassettes")
    gateway = Gateway(provider(), {}, cassettes=cassettes, mode=Mode.RECORD,
                      adapter=StatelessScript())  # fmt: skip
    seen: list[str] = []
    log = RunLog(MemoryStore(), "r")  # the run id is in each proposal's id, which the model sees
    result = Run(gateway, context(), StagingTask(), BUDGET, log=log, checkpoint=seen.append).run()
    assert result.status == ANSWERED
    assert len(result.proposals) == 3
    return cassettes, result, seen


def replaying(cassettes: Path) -> Gateway:
    return Gateway(provider(), {}, cassettes=cassettes, mode=Mode.REPLAY, adapter=Offline())


def test_the_reference_run_logs_every_step_before_acting(
    reference: tuple[Path, RunResult, list[str]],
) -> None:
    _, result, seen = reference
    kinds = [e["type"] for e in result.events]
    assert kinds == [
        "run_started",
        "model_call",
        "tool_results",
        "model_call",
        "tool_results",
        "model_call",
        "tool_results",
        "model_call",
        "tool_results",
        "finished",
    ]
    assert [e["seq"] for e in result.events] == list(range(len(kinds)))
    assert seen.count("model_call") == 4
    assert seen.count("tool_results") == 4
    assert result.tool_calls == 7


def test_a_crash_at_every_checkpoint_resumes_to_the_same_outcome(
    reference: tuple[Path, RunResult, list[str]],
) -> None:
    cassettes, expected, seen = reference
    for crash_at in range(len(seen)):
        store = MemoryStore()
        calls = 0

        def crash(_: str, at: int = crash_at) -> None:
            nonlocal calls
            calls += 1
            if calls > at:
                raise Crash

        first = Run(replaying(cassettes), context(), StagingTask(), BUDGET,
                    log=RunLog(store, "r"), checkpoint=crash)  # fmt: skip
        with pytest.raises(Crash):
            first.run()
        # A new process: a new gateway (replay only), a new log reader, the same database.
        resumed = Run(replaying(cassettes), context(), StagingTask(), BUDGET,
                      log=RunLog(store, "r")).run()  # fmt: skip
        assert comparable(resumed) == comparable(expected), seen[crash_at]
        assert len(store.find(PROPOSALS, {"run_id": "r"})) == 3, seen[crash_at]  # none twice
        events = store.find(RUN_EVENTS, {"run_id": "r"})
        assert sorted(e["seq"] for e in events) == list(range(len(events)))
        assert store.get(RUNS, "r")["status"] == ANSWERED  # type: ignore[index]


def test_a_finished_run_resumes_to_its_result_without_a_call(
    reference: tuple[Path, RunResult, list[str]],
) -> None:
    cassettes, expected, _ = reference
    store = MemoryStore()
    first = Run(replaying(cassettes), context(), StagingTask(), BUDGET, log=RunLog(store, "r"))
    done = first.run()
    gateway = replaying(cassettes)
    again = Run(gateway, context(), StagingTask(), BUDGET, log=RunLog(store, "r")).run()
    assert comparable(again) == comparable(done) == comparable(expected)
    assert gateway.ledger.entries == []  # nothing was called


def test_a_log_belongs_to_one_task_and_one_writer() -> None:
    store = MemoryStore()
    task = AsOfTask("q?", date(2024, 6, 3), date(2024, 6, 3))
    gateway = Gateway(provider(), {}, adapter=ScriptedAdapter([
        reply(("hand_off", {"reason": "OUT_OF_COVERAGE", "explanation": "x"}))]))  # fmt: skip
    Run(gateway, context(), task, BUDGET, log=RunLog(store, "r")).run()
    other = AsOfTask("another?", date(2024, 6, 3), date(2024, 6, 3))
    with pytest.raises(ValueError, match="another task"):
        Run(gateway, context(), other, BUDGET, log=RunLog(store, "r")).run()
    one, two = RunLog(store, "s"), RunLog(store, "s")
    one.append("run_started", {})
    with pytest.raises(RunLogConflict):
        two.append("run_started", {})  # a second process on the same run


# -- writes ---------------------------------------------------------------------------------------


def test_staging_is_idempotent_per_step_and_checks_its_evidence() -> None:
    store = MemoryStore()
    edge = {"type": "withdraws", "src": "fr:1#a", "dst": "ecfr:31/1010.230", "effective_on":
            "2024-01-01", "evidence": {"clause_id": "c1", "quote": "some exact words"}}  # fmt: skip

    def ok(clause_id: str, quote: str) -> str | None:
        return None

    first = stage_edge(store, "r", 2, edge, ok)
    again = stage_edge(store, "r", 2, edge, ok)  # the same step, re-run after a crash
    later = stage_edge(store, "r", 3, edge, ok)  # a later step asking again is a new proposal
    assert first == again
    assert first["data"]["proposal_id"] == idempotency_key("r", 2, STAGE_EDGE, edge)
    assert later["data"]["proposal_id"] != first["data"]["proposal_id"]
    assert len(store.find(PROPOSALS, {"run_id": "r"})) == 2
    [row] = [p for p in store.find(PROPOSALS, {}) if p["step"] == 2]
    assert row["status"] == "proposed"  # staged, never approved
    bad_type = stage_edge(store, "r", 4, {**edge, "type": "publishes"}, ok)
    assert bad_type["error"]["code"] == "INVALID_ARGUMENT"
    assert bad_type["error"]["field"] == "type"

    def unread(clause_id: str, quote: str) -> str | None:
        return f"{clause_id} was not read in this run"

    assert "not read" in stage_edge(store, "r", 5, edge, unread)["error"]["reason"]
    assert len(store.find(PROPOSALS, {"run_id": "r"})) == 2


def test_the_as_of_task_cannot_stage_whatever_it_is_told() -> None:
    def obey(body: Json) -> Json:
        del body
        return reply(("stage_edge", {"type": "withdraws", "src": "x", "dst": "ecfr:31/1010.230",
                                     "effective_on": "2024-06-03",
                                     "evidence": {"clause_id": "c", "quote": "q"}}))  # fmt: skip

    def check(body: Json) -> Json:
        assert "no tool named stage_edge" in tool_outputs(body)[-1]["error"]
        return reply(("hand_off", {"reason": "INSUFFICIENT_EVIDENCE", "explanation": "x"}))

    store = MemoryStore()
    gateway = Gateway(provider(), {}, adapter=ScriptedAdapter([obey, check]))
    task = AsOfTask("q?", date(2024, 6, 3), date(2024, 6, 3))
    result = Run(gateway, context(), task, BUDGET, log=RunLog(store, "r")).run()
    assert result.refused_tools == ["stage_edge"]
    assert store.find(PROPOSALS, {}) == []
    assert result.proposals == []
    assert [c["name"] for c in result.tool_inputs] == ["stage_edge", "hand_off"]


# -- segments -------------------------------------------------------------------------------------


def test_a_long_run_continues_in_a_new_segment_with_its_evidence() -> None:
    def search(body: Json) -> Json:
        del body
        return reply(("search", {"query": "beneficial owner 25 percent equity interests",
                                 "as_of": "2024-06-03"}), usage=(70_000, 100))  # fmt: skip

    def fetch(body: Json) -> Json:
        # A new segment: one message, the seed, with the task, the evidence and the work so far.
        [seed] = body["messages"][1:]
        assert seed["role"] == "user"
        assert "Question: q?" in seed["content"]
        assert "31 CFR 1010.230(d)(1)" in seed["content"]
        assert "step 1: search(" in seed["content"]
        hit = next(line for line in seed["content"].splitlines() if "1010.230(d)(1) |" in line)
        clause_id = hit.split(" | ")[0].removeprefix("- ")
        return reply(("fetch_clause", {"clause_id": clause_id, "as_of": "2024-06-03"}))

    def answer(body: Json) -> Json:
        clause = tool_outputs(body)[-1]["data"]
        return reply(("submit_answer", {"answer": "25 percent or more", "citations": [
            {"clause_id": clause["clause_id"], "quote": "owns 25 percent or more"}]}))  # fmt: skip

    store = MemoryStore()
    adapter = ScriptedAdapter([search, fetch, answer])
    gateway = Gateway(provider(), {}, adapter=adapter)
    task = AsOfTask("q?", date(2024, 6, 3), date(2024, 6, 3))
    result = Run(gateway, context(), task, BUDGET, log=RunLog(store, "r"),
                 segment_tokens=50_000).run()  # fmt: skip
    assert (result.status, result.segments) == (ANSWERED, 2)
    assert [e["type"] for e in result.events].count("segment") == 1
    # The new segment is append-only from its seed on.
    assert (
        adapter.sent[2]["messages"][: len(adapter.sent[1]["messages"])]
        == adapter.sent[1]["messages"]
    )
    # And a resume of the finished run returns it unchanged.
    again = Run(gateway, context(), task, BUDGET, log=RunLog(store, "r"), segment_tokens=50_000)
    assert comparable(again.run()) == comparable(result)


def test_a_seed_stays_small_however_much_was_read() -> None:
    """Fetching whole lists adds every item to the evidence; the seed repeats the latest reads in
    reading order, names the others, and keeps the tail of the work log, inside a fixed size."""
    from inforce.agent.loop import SEED_EVIDENCE, SEED_NAMED, SEED_WORK, Evidence

    gateway = Gateway(provider(), {}, adapter=ScriptedAdapter([]))
    run = Run(gateway, context(), AsOfTask("q?", date(2024, 6, 3), date(2024, 6, 3)), BUDGET)
    interval = {"valid_from": "2024-01-01", "valid_until": None}
    for i in range(200):
        run.evidence[f"dc_{i}"] = Evidence(f"dc_{i}", f"31 CFR 1010.380(c)(2)({i})", interval,
                                           f"Clause {i} text. " * 20, True, True)  # fmt: skip
    run.work = [f"step {i}: fetch_clause(...) → read 31 CFR 1010.380(c)(2)({i})" for i in range(60)]
    seed = run._seed()
    header = len(run.task.render()) + 400
    assert len(seed) <= header + SEED_EVIDENCE + SEED_NAMED + SEED_WORK + 200
    assert "dc_199 |" in seed  # the latest read, with its text
    assert "dc_0 |" not in seed  # an early one is only named, if at all
    assert "also read (fetch_clause again to quote): " in seed
    assert seed.index("dc_198 |") < seed.index("dc_199 |")  # in reading order
    assert "(earlier calls omitted)" in seed
    assert "step 59: " in seed


def test_a_long_list_read_last_does_not_push_an_earlier_clause_out_of_the_seed() -> None:
    """Each paragraph gets a line before any gets two. On Groq's small segments the clause the
    answer needed (§ 1010.950(a)) fell out behind a list read later, and the model fetched it
    again and again, rolling over each time (pair-boi-disclosure, 2026-12-08)."""
    from inforce.agent.loop import Evidence

    gateway = Gateway(provider(), {}, adapter=ScriptedAdapter([]))
    run = Run(gateway, context(), AsOfTask("q?", date(2024, 2, 19), date(2024, 2, 19)), BUDGET)
    interval = {"valid_from": "2024-01-01", "valid_until": None}
    run.evidence["dc_key"] = Evidence(
        "dc_key",
        "31 CFR 1010.950(a)",
        interval,
        "The Secretary may within his discretion disclose.",
        True,
        True,
    )
    run.evidence["dc_snip"] = Evidence("dc_snip", "31 CFR 1010.955(a)", interval, "A snippet…",
                                       False)  # fmt: skip
    for i in range(60):
        run.evidence[f"dc_{i}"] = Evidence(f"dc_{i}", f"31 CFR 1010.380(a)(1)({i})", interval,
                                           f"List item {i}. " * 30, True, True)  # fmt: skip
    seed = run._seed()
    assert "dc_key | 31 CFR 1010.950(a)" in seed
    assert "The Secretary may within his discretion disclose." in seed
    assert "dc_snip" not in seed  # a cut search snippet: the work log names searches
    assert "dc_59 |" in seed  # the list still shows its latest items
    assert seed.index("dc_key |") < seed.index("dc_59 |")  # in reading order


def test_search_hits_do_not_push_a_fetched_clause_out_of_the_seed() -> None:
    """Short clauses a search returns whole come after the clauses fetch_clause read. Three
    searches once pushed § 1010.230(b)(1), fetched the step before, into the named list, and the
    model handed off for want of a quote it had read (handoff-ambiguous-2016-rule, 2026-12-08)."""
    from inforce.agent.loop import Evidence

    gateway = Gateway(provider(), {}, adapter=ScriptedAdapter([]))
    run = Run(gateway, context(), AsOfTask("q?", date(2017, 1, 3), date(2017, 1, 3)), BUDGET)
    interval = {"valid_from": "2016-12-23", "valid_until": None}
    for i in range(12):
        run.evidence[f"dc_f{i}"] = Evidence(f"dc_f{i}", "31 CFR 1010.230(b)", interval,
                                            f"Fetched {i}. " * 15, True, True)  # fmt: skip
    for i in range(60):
        run.evidence[f"dc_s{i}"] = Evidence(f"dc_s{i}", f"31 CFR 10{i:02d}.620", interval,
                                            f"Found {i}. " * 15, True)  # fmt: skip
    seed = run._seed()
    assert all(f"dc_f{i} |" in seed for i in range(12))  # every fetched clause, read before
    assert "dc_s59 |" in seed  # the room left goes to the latest search hits
    assert "dc_s0 |" not in seed


def test_a_fetched_clause_stays_fetched_when_a_search_returns_it() -> None:
    script = [
        reply(
            ("fetch_clause", {"doc_ref": "31 CFR 1010.230", "path": "(a)", "as_of": "2024-06-03"})
        ),
        reply(("search", {"query": "beneficial owner", "as_of": "2024-06-03"})),
        reply(("hand_off", {"reason": "INSUFFICIENT_EVIDENCE", "explanation": "x"})),
    ]
    task = AsOfTask("q?", date(2024, 6, 3), date(2024, 6, 3))
    run = Run(Gateway(provider(), {}, adapter=ScriptedAdapter(script)), context(), task, BUDGET)
    result = run.run()
    fetched = {e.citation for e in result.evidence if e.fetched}
    assert "31 CFR 1010.230(a)" in fetched
    assert any(not e.fetched for e in result.evidence)  # what only the search returned


def test_a_reread_clause_counts_as_the_latest_read_in_a_run_and_its_replay() -> None:
    def fetch(path: str) -> Json:
        return reply(("fetch_clause", {"doc_ref": "31 CFR 1010.230", "path": path,
                                       "as_of": "2024-06-03"}))  # fmt: skip

    script = [
        fetch("(a)"),
        fetch("(b)"),
        fetch("(a)"),
        reply(("hand_off", {"reason": "INSUFFICIENT_EVIDENCE", "explanation": "x"})),
    ]
    task = AsOfTask("q?", date(2024, 6, 3), date(2024, 6, 3))
    log = RunLog.memory()
    run = Run(Gateway(provider(), {}, adapter=ScriptedAdapter(script)), context(), task, BUDGET,
              log=log)  # fmt: skip
    run.run()
    order = [e.citation for e in run.evidence.values()]
    assert order[-1] == "31 CFR 1010.230(a)"  # read again last
    replayed = Run(Gateway(provider(), {}, adapter=ScriptedAdapter([])), context(), task, BUDGET,
                   log=log)  # fmt: skip
    replayed._replay()
    assert [e.citation for e in replayed.evidence.values()] == order


def test_new_tool_results_alone_can_start_a_segment() -> None:
    """The last prompt was small; the next request also carries ten search hits. The limit is
    checked on the request about to be sent (Shift 10: Groq refused one the old rule allowed)."""
    task = AsOfTask("q?", date(2024, 6, 3), date(2024, 6, 3))

    def search(body: Json) -> Json:
        del body
        return reply(("search", {"query": "beneficial owner report", "as_of": "2024-06-03",
                                 "k": 10}), usage=(300, 10))  # fmt: skip

    def after(body: Json) -> Json:
        assert len(body["messages"]) == 2  # system + the seed: a new segment
        return reply(("hand_off", {"reason": "INSUFFICIENT_EVIDENCE", "explanation": "x"}))

    gateway = Gateway(provider(), {}, adapter=ScriptedAdapter([search, after]))
    first = gateway.estimate(Request("planner", SYSTEM, AS_OF_TOOLS,
                                     (Message(role="user", text=task.render()),)))  # fmt: skip
    result = Run(gateway, context(), task, BUDGET, segment_tokens=first + 300).run()
    assert (result.status, result.segments) == (HANDED_OFF, 2)
    assert result.calls[0]["input_tokens"] == 300  # the counted prompt was far below the limit


def test_a_crash_inside_a_segment_resumes_from_its_seed(tmp_path: Path) -> None:
    turns: list[Any] = []

    def model(body: Json) -> Json:
        turns.append(len(body["messages"]))
        if len(turns) == 1:
            return reply(("search", {"query": "beneficial owner 25 percent", "as_of":
                                     "2024-06-03"}), usage=(70_000, 10))  # fmt: skip
        return reply(("hand_off", {"reason": "INSUFFICIENT_EVIDENCE", "explanation": "x"}))

    class Stateless(ScriptedAdapter):
        def send(self, body: Json) -> Json:
            return model(body)

    task = AsOfTask("q?", date(2024, 6, 3), date(2024, 6, 3))
    record = Gateway(provider(), {}, cassettes=tmp_path, mode=Mode.RECORD, adapter=Stateless([]))
    Run(record, context(), task, BUDGET, log=RunLog(MemoryStore(), "x"),
        segment_tokens=50_000).run()  # fmt: skip
    store = MemoryStore()
    fired = []

    def crash(name: str) -> None:
        if name == "segment":
            fired.append(name)
            raise Crash

    with pytest.raises(Crash):
        Run(replaying(tmp_path), context(), task, BUDGET, log=RunLog(store, "r"),
            segment_tokens=50_000, checkpoint=crash).run()  # fmt: skip
    resumed = Run(replaying(tmp_path), context(), task, BUDGET, log=RunLog(store, "r"),
                  segment_tokens=50_000).run()  # fmt: skip
    assert fired == ["segment"]
    assert (resumed.status, resumed.hand_off, resumed.segments) == (
        HANDED_OFF, "INSUFFICIENT_EVIDENCE", 2,
    )  # fmt: skip


# -- retention ------------------------------------------------------------------------------------


def test_retention_drops_the_oldest_finished_runs_only() -> None:
    store = MemoryStore()
    clock = iter(float(t) for t in range(1, 1000))
    for name in ("a", "b", "c", "d"):
        log = RunLog(store, name, clock=lambda: next(clock))
        log.append("run_started", {"x": "y" * 500})
        log.save_run({"status": "running"})
        if name != "b":  # b is still running
            log.finish({"status": ANSWERED})
    store.append(PROPOSALS, [{"_id": "p1", "idempotency_key": "p1", "run_id": "a"}])
    removed = prune(store, Retention(max_runs=1, max_bytes=10**9))
    assert removed == ["a", "c"]  # oldest first; b is running, d is the newest
    assert sorted(store.ids(RUNS)) == ["b", "d"]
    assert {e["run_id"] for e in store.find(RUN_EVENTS, {})} == {"b", "d"}
    assert store.ids(PROPOSALS) == {"p1"}  # a person's queue is not a log
    size = sum(len(json.dumps(e)) for e in store.find(RUN_EVENTS, {}))
    assert prune(store, Retention(max_runs=10, max_bytes=size // 4)) == ["d"]


def test_a_run_prunes_older_runs_when_it_finishes() -> None:
    store = MemoryStore()
    for name in ("old-1", "old-2"):
        log = RunLog(store, name)
        log.append("run_started", {})
        log.finish({"status": ANSWERED})
    gateway = Gateway(provider(), {}, adapter=ScriptedAdapter([
        reply(("hand_off", {"reason": "OUT_OF_COVERAGE", "explanation": "x"}))]))  # fmt: skip
    task = AsOfTask("q?", date(2024, 6, 3), date(2024, 6, 3))
    log = RunLog(store, "new", retention=Retention(max_runs=1))
    Run(gateway, context(), task, BUDGET, log=log).run()
    assert store.ids(RUNS) == {"new"}
