"""The agent loop (DESIGN §12) over the real fixture corpus, with a scripted model.

Every exit is a clean outcome: an answer with checked citations, or a hand-off with a reason
(the model's, BUDGET_EXHAUSTED, PROVIDER_QUOTA, PROVIDER_ERROR, MODEL_REFUSAL, PROTOCOL). Switching
provider is configuration only: the same task runs unchanged through either adapter.
"""

from __future__ import annotations

import json
from datetime import date
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from inforce.agent.loop import ANSWERED, HANDED_OFF, AsOfTask, Budget, Citation, Run
from inforce.agent.tools import AS_OF_TOOLS, BUDGET_SPENT, NUDGE, SYSTEM, HandOff, prompt_hash
from inforce.domain.ids import normalize_text
from inforce.llm import config as cfg
from inforce.llm.anthropic_adapter import AnthropicAdapter
from inforce.llm.cassette import Mode
from inforce.llm.gateway import Gateway
from inforce.llm.quota import QuotaPolicy
from inforce.llm.types import CassetteMiss, Json, ProviderError, QuotaExceeded
from inforce.tools.read import ReadContext
from inforce.verify.verifier import fold
from tests import real_corpus
from tests.llm.fakes import ScriptedAdapter, provider, reply, tool_outputs

AS_OF = date(2024, 6, 3)
TASK = AsOfTask(
    "Under the customer due diligence rule, what ownership share makes someone a beneficial "
    "owner of a legal entity customer?",
    AS_OF,
    AS_OF,
)
QUERY = {
    "query": "25 percent or more of the equity interests beneficial owner",
    "as_of": "2024-06-03",
}
CDD_D1 = "31 CFR 1010.230(d)(1)"
ANSWER = "Each individual who owns 25 percent or more of the equity interests."


@cache
def context() -> ReadContext:
    return real_corpus.context()


def _search(body: Json) -> Json:
    del body
    return reply(("search", QUERY))


def _fetch_top(body: Json) -> Json:
    hits = tool_outputs(body)[-1]["data"]["hits"]
    target = next(h for h in hits if h["citation"] == CDD_D1)
    return reply(("fetch_clause", {"clause_id": target["clause_id"], "as_of": "2024-06-03"}))


def _submit(body: Json) -> Json:
    clause = tool_outputs(body)[-1]["data"]
    return reply((
        "submit_answer",
        {"answer": "Each individual who owns 25 percent or more of the equity interests.",
         "citations": [{"clause_id": clause["clause_id"],
                        "quote": "owns 25 percent or more of the equity interests"}]},
    ))  # fmt: skip


def gateway(steps: list[Any], **kwargs: Any) -> tuple[Gateway, ScriptedAdapter]:
    adapter = ScriptedAdapter(steps)
    return Gateway(provider(**kwargs), {}, adapter=adapter), adapter


def run(gw: Gateway, budget: Budget | None = None, **kwargs: Any) -> Any:
    return Run(gw, context(), TASK, budget or Budget(), **kwargs).run()


# -- answers ------------------------------------------------------------------------------------


def test_an_answer_cites_clauses_read_in_force_on_as_of() -> None:
    gw, adapter = gateway([_search, _fetch_top, _submit])
    result = run(gw)
    assert result.status == ANSWERED
    assert result.answer.startswith("Each individual who owns 25 percent")
    [citation] = result.citations
    assert citation.citation == CDD_D1
    assert citation.interval["valid_from"] <= "2024-06-03"
    assert (result.steps, result.tool_calls) == (3, 3)
    assert [e.complete for e in result.evidence if e.citation == CDD_D1] == [True]
    # the run's record: provider, model and cost of every call, and the prompt's hash
    assert [c["provider"] for c in result.calls] == ["scripted"] * 3
    assert [c["model_served"] for c in result.calls] == ["test-model"] * 3
    assert result.totals["cost_usd"] == 0.0  # a free tier: tokens still counted
    assert result.totals["input_tokens"] == 3000
    assert result.prompt_hash == prompt_hash(SYSTEM, AS_OF_TOOLS)
    # the frozen prefix and an append-only history: each request extends the previous one
    for before, after in zip(adapter.sent, adapter.sent[1:], strict=False):
        assert after["messages"][: len(before["messages"])] == before["messages"]
        assert after["tools"] == before["tools"]
    assert "2024-06-03" in adapter.sent[0]["messages"][1]["content"]  # the date is in messages


def test_known_at_comes_from_the_task_not_from_the_model() -> None:
    task = AsOfTask(TASK.question, AS_OF, date(2025, 1, 2))
    gw, _ = gateway([])
    assert Run(gw, context(), task, Budget()).reader.known_at == date(2025, 1, 2)
    assert all("known_at" not in str(t.input_schema) for t in AS_OF_TOOLS)


@pytest.mark.parametrize(
    ("citation", "problem"),
    [
        ({"clause_id": "dc_unread", "quote": "owns 25 percent or more"}, "was not read"),
        (None, "the quote for"),  # a quote that is not in the clause's text
    ],
)
def test_a_bad_citation_comes_back_as_a_tool_error(citation: Any, problem: str) -> None:
    def bad(body: Json) -> Json:
        clause = tool_outputs(body)[-1]["data"]
        cited = citation or {"clause_id": clause["clause_id"], "quote": "owns 10 percent or more"}
        return reply(("submit_answer", {"answer": "x", "citations": [cited]}))

    def fixed(body: Json) -> Json:
        error = tool_outputs(body)[-1]
        assert problem in error["error"]
        clause_turn = [m for m in body["messages"] if m["role"] == "tool"][-2]
        return _submit({"messages": [clause_turn]})

    gw, _ = gateway([_search, _fetch_top, bad, fixed])
    result = run(gw)
    assert result.status == ANSWERED
    assert result.steps == 4


def test_quotes_match_across_odd_spaces_hyphens_and_quote_marks() -> None:
    def odd(body: Json) -> Json:
        clause = tool_outputs(body)[-1]["data"]
        quote = "relationship or\u00a0otherwise, owns 25\u202fpercent or more"
        hyphen = "non\u2011breaking"
        assert normalize_text(hyphen) != "non-breaking"  # NFKC alone does not fold it
        assert fold(hyphen) == fold("non-breaking") == "non breaking"
        assert fold("\u201cbeneficial owner\u201d") == '"beneficial owner"'
        return reply(("submit_answer", {"answer": "25 percent", "citations": [
            {"clause_id": clause["clause_id"], "quote": quote}]}))  # fmt: skip

    gw, _ = gateway([_search, _fetch_top, odd])
    assert run(gw).status == ANSWERED


def test_the_model_sees_compact_tool_results() -> None:
    def check(body: Json) -> Json:
        search = tool_outputs(body)[-1]["data"]
        assert all(set(h) & {"scores", "section", "path"} == set() for h in search["hits"])
        assert all({"clause_id", "citation", "snippet", "interval"} <= set(h)
                   for h in search["hits"])  # fmt: skip
        return _fetch_top(body)

    def check_fetch(body: Json) -> Json:
        clause = tool_outputs(body)[-1]["data"]
        assert "witness" not in clause
        assert "section_version_id" not in clause
        assert {"clause_id", "citation", "text", "interval"} <= set(clause)
        return _submit(body)

    gw, _ = gateway([_search, check, check_fetch])
    assert run(gw).status == ANSWERED


def test_the_wire_form_of_tool_results_never_changes() -> None:
    """Recorded requests contain these bytes; a change would make every recording miss."""
    from inforce.agent.loop import _wire

    assert _wire("submit_answer", {"error": "answer is empty"}) == '{"error": "answer is empty"}'
    assert _wire("hand_off", {"accepted": True}) == '{"accepted": true}'
    assert _wire("search", {"tool": "search", "error": {"code": "NO_MATCH"}}) == (
        '{"tool":"search","error":{"code":"NO_MATCH"}}'
    )


def test_parallel_tool_calls_come_back_in_one_message() -> None:
    def both(body: Json) -> Json:
        del body
        return reply(
            ("search", QUERY),
            (
                "fetch_clause",
                {"doc_ref": "31 CFR 1010.230", "path": "(d)(1)", "as_of": "2024-06-03"},
            ),
            ("outline", {"doc_ref": "31 CFR 1010.230", "as_of": "2024-06-03", "depth": 1}),
        )

    def check(body: Json) -> Json:
        last = body["messages"][-3:]
        assert [m["role"] for m in last] == ["tool", "tool", "tool"]
        assert [m["tool_call_id"] for m in last] == ["call_0", "call_1", "call_2"]
        return reply(("hand_off", {"reason": "INSUFFICIENT_EVIDENCE", "explanation": "test"}))

    gw, _ = gateway([both, check])
    result = run(gw)
    assert (result.status, result.hand_off, result.tool_calls) == (
        HANDED_OFF, "INSUFFICIENT_EVIDENCE", 4,
    )  # fmt: skip


def test_tool_errors_reach_the_model_and_nulls_mean_absent() -> None:
    def calls(body: Json) -> Json:
        del body
        return reply(
            ("search", {**QUERY, "k": None, "sections": []}),  # null, or an empty list: absent
            (
                "fetch_clause",
                {"doc_ref": "31 CFR 1010.230", "path": "(z)(9)", "as_of": "2024-06-03"},
            ),
        )

    def check(body: Json) -> Json:
        search, fetch = tool_outputs(body)
        assert "data" in search
        assert fetch["error"]["code"] in {"NO_MATCH", "INVALID_ARGUMENT", "UNKNOWN_REFERENCE"}
        tool_turns = [m for m in body["messages"] if m["role"] == "tool"]
        assert len(tool_turns) == 2
        return reply(("hand_off", {"reason": "OUT_OF_COVERAGE", "explanation": "test"}))

    gw, _ = gateway([calls, check])
    assert run(gw).hand_off == "OUT_OF_COVERAGE"


def test_the_model_cannot_pick_a_loop_reason() -> None:
    def wrong(body: Json) -> Json:
        del body
        return reply(("hand_off", {"reason": "BUDGET_EXHAUSTED", "explanation": "lazy"}))

    def right(body: Json) -> Json:
        assert "reason must be one of" in tool_outputs(body)[-1]["error"]
        return reply(("hand_off", {"reason": "AMBIGUOUS_REFERENCE", "explanation": "two rules"}))

    gw, _ = gateway([wrong, right])
    result = run(gw)
    assert (result.hand_off, result.explanation) == ("AMBIGUOUS_REFERENCE", "two rules")


# -- protocol slips -----------------------------------------------------------------------------


def test_a_reply_without_tools_is_nudged_once() -> None:
    def check(body: Json) -> Json:
        assert body["messages"][-1] == {"role": "user", "content": NUDGE}
        return _search(body)

    gw, _ = gateway([reply(text="The answer is 25%."), check, _fetch_top, _submit])
    assert run(gw).status == ANSWERED


def test_two_replies_without_tools_hand_off_protocol() -> None:
    gw, _ = gateway([reply(text="25%."), reply(text="Still 25%.")])
    result = run(gw)
    assert (result.status, result.hand_off) == (HANDED_OFF, HandOff.PROTOCOL)


def test_a_nudge_answers_one_reply_not_the_whole_run() -> None:
    """Plain text, then research, then plain text again: two nudges, no PROTOCOL hand-off (the
    model tends to write its answer out once before calling submit_answer)."""

    def nudged(body: Json) -> Json:
        assert body["messages"][-1] == {"role": "user", "content": NUDGE}
        return _fetch_top(body)

    gw, adapter = gateway([_search, reply(text="25 percent."), nudged,
                           reply(text="It is 25 percent."), _submit])  # fmt: skip
    result = run(gw)
    assert result.status == ANSWERED
    assert sum(1 for b in adapter.sent if b["messages"][-1].get("content") == NUDGE) == 2


def test_a_resumed_run_knows_a_nudge_was_answered() -> None:
    from inforce.agent.runlog import RunLog

    log = RunLog.memory()
    gw, _ = gateway([_search, reply(text="25 percent."), _fetch_top, RuntimeError("crash")])
    with pytest.raises(RuntimeError):
        run(gw, log=log)
    gw, _ = gateway([reply(text="Still 25 percent."), _submit])
    result = Run(gw, context(), TASK, Budget(), log=log).run()
    assert result.status == ANSWERED  # the second text reply is nudged, not a PROTOCOL hand-off


def test_one_fetch_reads_a_list_and_its_items_can_be_cited_and_quoted_through() -> None:
    """fetch_clause returns the lead-in above a clause and its subparagraphs; each subparagraph
    is evidence of its own, and a quote of the parent may run through its items."""

    def fetch_list(body: Json) -> Json:
        del body
        return reply(("fetch_clause", {"doc_ref": "31 CFR 1010.230", "path": "(d)",
                                       "as_of": "2024-06-03"}))  # fmt: skip

    def cite_item(body: Json) -> Json:
        data = tool_outputs(body)[-1]["data"]
        assert "interval" not in data["subparagraphs"][0]  # kept out of the model's tokens
        item = next(x for x in data["subparagraphs"] if x["citation"] == CDD_D1)
        return reply(("submit_answer", {"answer": ANSWER, "citations": [
            {"clause_id": item["clause_id"], "quote": "owns 25 percent or more"},
            {"clause_id": data["clause_id"],
             "quote": "beneficial owner means each of the following: ... owns 25 percent or more"},
        ]}))  # fmt: skip

    gw, _ = gateway([fetch_list, cite_item])
    result = run(gw)
    assert result.status == ANSWERED, result.explanation
    assert [c.citation for c in result.citations] == [CDD_D1, "31 CFR 1010.230(d)"]
    item = next(e for e in result.evidence if e.citation == CDD_D1)
    assert item.complete
    assert item.interval["valid_from"] <= "2024-06-03"


def test_a_quote_of_a_section_may_come_from_its_table() -> None:
    """A table's citation is its section's ("31 CFR 1010.821", not "…821(table-1)"): a quote of
    the section from the table its fetch returned is in its text; another section's table is not."""
    interval = {"valid_from": "2016-12-23", "valid_until": None}
    row = "Foreign Financial Agency Transaction—Non-Willful Violation of Transaction 10,000 14,489"

    def section(clause_id: str, table: str) -> dict[str, Any]:
        return {"data": {
            "clause_id": clause_id, "citation": "31 CFR 1010.821", "interval": interval,
            "text": "§ 1010.821 Penalty adjustment and table.",
            "subparagraphs": [
                {"clause_id": f"{clause_id}-a", "citation": "31 CFR 1010.821(a)",
                 "interval": interval, "text": "(a) Scope. This section adjusts penalties."},
                {"clause_id": table, "citation": "31 CFR 1010.821", "interval": interval,
                 "text": f"Table 1 31 U.S.C. 5321(a)(5)(B)(i) {row}"},
            ],
        }}  # fmt: skip

    gw, _ = gateway([])
    loop = Run(gw, context(), TASK, Budget())
    loop._record("fetch_clause", section("dc_root", "dc_table"), [])
    assert loop._quote_problem("dc_root", row) is None
    assert loop._quote_problem("dc_table", row) is None
    assert loop._quote_problem("dc_root", "Non-Willful Violation of Transaction 10,000 99,999")
    # The table, fetched again by itself, is still read as part of its section.
    table = section("dc_root", "dc_table")["data"]["subparagraphs"][1]
    loop._record("fetch_clause", {"data": table}, [])
    assert loop._quote_problem("dc_root", row) is None
    # Reported at the clause holding the quote; a quote of the section's own words stays put.
    assert loop._pinpoint(Citation("dc_root", "31 CFR 1010.821", row, interval)).clause_id == (
        "dc_table"
    )
    own = "§ 1010.821 Penalty adjustment and table."
    assert loop._pinpoint(Citation("dc_root", "31 CFR 1010.821", own, interval)).clause_id == (
        "dc_root"
    )


def test_a_path_with_a_clause_id_reads_that_paragraph() -> None:
    def fetch_parent(body: Json) -> Json:
        del body
        return reply(("fetch_clause", {"doc_ref": "31 CFR 1010.230(d)", "as_of": "2024-06-03"}))

    def fetch_child(body: Json) -> Json:
        parent = tool_outputs(body)[-1]["data"]["clause_id"]
        return reply(
            ("fetch_clause", {"clause_id": parent, "path": "(d)(1)", "as_of": "2024-06-03"}),
            ("fetch_clause", {"clause_id": parent, "path": "1", "as_of": "2024-06-03"}),
        )

    def check(body: Json) -> Json:
        absolute, relative = tool_outputs(body)[-2:]
        assert absolute["data"]["citation"] == relative["data"]["citation"] == CDD_D1
        return _submit({"messages": [m for m in body["messages"] if m["role"] == "tool"][-1:]})

    gw, _ = gateway([fetch_parent, fetch_child, check])
    assert run(gw).status == ANSWERED


def test_an_answer_written_as_json_text_is_taken_as_the_call() -> None:
    # gpt-oss wrote submit_answer's arguments as plain text on its last call, and the run ended
    # BUDGET_EXHAUSTED with its answer unread (pair-boi-disclosure, 2026-12-08).
    def as_text(body: Json) -> Json:
        clause = tool_outputs(body)[-1]["data"]
        arguments = {
            "answer": "Each individual who owns 25 percent or more of the equity interests.",
            "citations": [
                {
                    "clause_id": clause["clause_id"],
                    "quote": "owns 25 percent or more of the equity interests",
                }
            ],
        }
        return reply(text="```json\n" + json.dumps(arguments) + "\n```")

    gw, adapter = gateway([_search, _fetch_top, as_text])
    result = run(gw)
    assert result.status == ANSWERED
    assert len(adapter.sent) == 3
    replayed = [e for e in result.events if e["type"] == "model_call"][-1]["payload"]["response"]
    assert replayed["tool_calls"][0]["name"] == "submit_answer"  # logged as the call it was


def parse_reply(raw: Json) -> Any:
    return ScriptedAdapter([]).parse(raw, "scripted")


def test_plain_text_that_is_not_a_call_is_still_nudged() -> None:
    from inforce.agent.loop import salvaged

    for text in ["The answer is 25 percent.", '{"note": "thinking"}', "[1, 2]", "{broken"]:
        response = salvaged(parse_reply(reply(text=text)), 3)
        assert response.tool_calls == ()
    hand_off = salvaged(
        parse_reply(reply(text='{"reason": "OUT_OF_COVERAGE", "explanation": "state law"}')), 3
    )
    assert [c.name for c in hand_off.tool_calls] == ["hand_off"]


# -- budgets ------------------------------------------------------------------------------------


def test_a_spent_step_budget_asks_for_a_terminal_tool_then_hands_off() -> None:
    def warned(body: Json) -> Json:
        assert body["messages"][-1] == {"role": "system", "content": BUDGET_SPENT}
        return reply(("search", QUERY))  # ignores it

    gw, adapter = gateway([_search, warned, _search, _search])
    result = run(gw, Budget(steps=1))
    assert (result.status, result.hand_off) == (HANDED_OFF, HandOff.BUDGET_EXHAUSTED)
    assert len(adapter.sent) == 3  # two calls past the budget, to let it finish
    # every call offers every tool: Groq rejects a reply calling a tool the request lacks (HTTP
    # 400), and models call the tools they used before. The late searches are refused instead.
    offered = [[t["function"]["name"] for t in b["tools"]] for b in adapter.sent]
    assert offered == [[t.name for t in AS_OF_TOOLS]] * 3
    late = [m for m in adapter.sent[2]["messages"] if m["role"] == "tool"][-1]
    assert BUDGET_SPENT in late["content"]
    assert result.tool_calls == 3  # all three logged, the last two refused, not run
    assert any(e["payload"].get("purpose") == "budget" for e in result.events)


def test_a_refused_late_call_still_lets_the_model_finish() -> None:
    def finish(body: Json) -> Json:  # answers from the clause fetched before the refusal
        assert "error" in tool_outputs(body)[-1]
        return _submit({"messages": [m for m in body["messages"] if m["role"] == "tool"][:-1]})

    gw, adapter = gateway([_search, _fetch_top, reply(("search", QUERY)), finish])
    result = run(gw, Budget(steps=2))
    assert result.status == ANSWERED
    assert len(adapter.sent) == 4


def test_giving_up_after_the_tools_said_not_yet_effective_hands_off_for_that() -> None:
    """A vague hand-off (too little evidence, or the budget spent) takes the reason the tools gave
    (banco-delta-asia-removed, 2026-12-10: three searches said NO_MATCH_IN_FORCE, then the budget
    ran out); a reason the model chose for itself stands."""
    known = AS_OF  # after the 2024 rule was published, so the tools know it
    task = AsOfTask(
        "Who must file a beneficial ownership information report?", date(2023, 6, 1), known
    )
    fetch = reply(("fetch_clause", {"doc_ref": "31 CFR 1010.380", "as_of": "2023-06-01"}))
    for said, expected in [("INSUFFICIENT_EVIDENCE", HandOff.NOT_YET_EFFECTIVE),
                           ("OUT_OF_COVERAGE", HandOff.OUT_OF_COVERAGE)]:  # fmt: skip
        give_up = reply(("hand_off", {"reason": said, "explanation": "nothing found"}))
        gw, _ = gateway([fetch, give_up])
        result = Run(gw, context(), task, Budget()).run()
        assert (result.status, result.hand_off) == (HANDED_OFF, expected)
        assert ("not in force before 2024-01-01" in result.explanation) == (said != expected)


def test_the_warning_still_lets_the_model_finish() -> None:
    def finish(body: Json) -> Json:
        assert body["messages"][-1]["content"] == BUDGET_SPENT
        return _submit(body)

    gw, _ = gateway([_search, _fetch_top, finish])
    assert run(gw, Budget(steps=2)).status == ANSWERED


def test_cost_and_wall_time_budgets() -> None:
    paid = {"name": "anthropic", "model": "claude-opus-5-5", "free_tier": False}
    expensive = reply(("search", QUERY), model="claude-opus-5-5", usage=(100_000, 1_000))
    gw, _ = gateway([expensive, expensive, expensive], **paid)
    result = run(gw, Budget(cost_usd=0.30))  # $0.42 per call: spent after the first
    assert result.hand_off == HandOff.BUDGET_EXHAUSTED
    assert result.totals["cost_usd"] == pytest.approx(1.26)  # and two calls to finish

    now = [0.0]

    def tick() -> float:  # read twice per call: each model call takes 50 s
        now[0] += 50.0
        return now[0]

    adapter = ScriptedAdapter([_search, _search, _search, _search, _search])
    gw = Gateway(provider(), {}, adapter=adapter, clock=tick)
    result = run(gw, Budget(wall_seconds=100))
    assert result.hand_off == HandOff.BUDGET_EXHAUSTED
    assert result.explanation == "budget spent: 200 s of model calls"
    assert len(adapter.sent) == 4  # spent after two calls, two more to let it finish


# -- providers ----------------------------------------------------------------------------------


def test_a_quota_hands_off_provider_quota() -> None:
    gw, adapter = gateway([_search, _fetch_top], quota=QuotaPolicy(requests_per_day=1))
    result = run(gw)
    assert (result.status, result.hand_off) == (HANDED_OFF, HandOff.PROVIDER_QUOTA)
    assert len(adapter.sent) == 1
    gw, _ = gateway([_search, QuotaExceeded("openai_compatible: rate limited")])
    assert run(gw).hand_off == HandOff.PROVIDER_QUOTA


def test_provider_failures_and_refusals_hand_off() -> None:
    gw, _ = gateway([ProviderError("HTTP 500")])
    assert run(gw).hand_off == HandOff.PROVIDER_ERROR
    gw, _ = gateway([reply(text="", finish="content_filter")])
    result = run(gw)
    assert (result.hand_off, result.explanation) == (HandOff.MODEL_REFUSAL, "refused (unspecified)")


def test_a_cassette_miss_is_never_hidden_as_a_hand_off(tmp_path: Path) -> None:
    adapter = ScriptedAdapter([])
    gw = Gateway(provider(), {}, cassettes=tmp_path, mode=Mode.REPLAY, adapter=adapter)
    with pytest.raises(CassetteMiss):
        run(gw)


class AnthropicScript(AnthropicAdapter):
    """The Anthropic wire format, scripted: the same three steps in Messages API shape."""

    def __init__(self) -> None:
        super().__init__(client=object())
        self.sent: list[Json] = []

    def send(self, body: Json) -> Json:
        self.sent.append(body)
        step = len(self.sent)
        results = [b for m in body["messages"] if m["role"] == "user"
                   for b in (m["content"] if isinstance(m["content"], list) else [])
                   if b.get("type") == "tool_result"]  # fmt: skip
        if step == 1:
            content = [{"type": "tool_use", "id": "t1", "name": "search", "input": QUERY}]
        elif step == 2:
            hits = json.loads(results[-1]["content"])["data"]["hits"]
            target = next(h for h in hits if h["citation"] == CDD_D1)
            content = [{"type": "tool_use", "id": "t2", "name": "fetch_clause",
                        "input": {"clause_id": target["clause_id"], "as_of": "2024-06-03",
                                  "doc_ref": None, "path": None}}]  # fmt: skip
        else:
            clause = json.loads(results[-1]["content"])["data"]
            content = [
                {
                    "type": "tool_use",
                    "id": "t3",
                    "name": "submit_answer",
                    "input": {
                        "answer": ANSWER,
                        "citations": [
                            {
                                "clause_id": clause["clause_id"],
                                "quote": "owns 25 percent or more of the equity interests",
                            }
                        ],
                    },
                }
            ]
        thinking = {"type": "thinking", "thinking": "", "signature": f"sig{step}"}
        return {
            "model": "claude-opus-5-5", "stop_reason": "tool_use", "stop_details": None,
            "content": [thinking, *content],
            "usage": {"input_tokens": 200, "output_tokens": 50,
                      "cache_read_input_tokens": 3000 if step > 1 else 0,
                      "cache_creation_input_tokens": 3000 if step == 1 else 0},
        }  # fmt: skip


def test_switching_provider_is_configuration_only() -> None:
    """The same task through two providers chosen by name in the shipped config: only the
    configuration differs, and each run records its own provider and model."""
    providers = cfg.load()
    groq_steps = [_search, _fetch_top, _submit]
    outcomes = {}
    for name, adapter in (
        ("groq", ScriptedAdapter(list(groq_steps))),
        ("anthropic", AnthropicScript()),
    ):
        chosen = cfg.select(providers, name)
        gw = Gateway(chosen, providers, adapter=adapter)
        result = Run(gw, context(), TASK, Budget()).run()
        outcomes[name] = result
    assert outcomes["groq"].status == outcomes["anthropic"].status == ANSWERED
    assert [c.citation for c in outcomes["groq"].citations] == [CDD_D1]
    assert [c.citation for c in outcomes["anthropic"].citations] == [CDD_D1]
    assert outcomes["groq"].totals["models"] == ["groq/test-model"]
    assert outcomes["anthropic"].totals["models"] == ["anthropic/claude-opus-5-5"]
    assert outcomes["groq"].totals["cost_usd"] == 0.0
    paid = outcomes["anthropic"].totals
    assert paid["cost_usd"] > 0
    assert paid["cache_read_tokens"] == 6000  # the frozen prefix is read from the cache


def test_anthropic_thinking_blocks_go_back_unchanged() -> None:
    providers = cfg.load()
    adapter = AnthropicScript()
    gw = Gateway(providers["anthropic"], providers, adapter=adapter)
    Run(gw, context(), TASK, Budget()).run()
    third = adapter.sent[2]["messages"]
    assistant = [m for m in third if m["role"] == "assistant"]
    assert [m["content"][0]["signature"] for m in assistant] == ["sig1", "sig2"]
