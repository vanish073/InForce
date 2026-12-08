"""A: the InForce agent as an eval system (EVALUATION §6): the loop of DESIGN §12 over the read
tools, through the configured model gateway (under cassettes in CI and in committed reports).

Its answer is the model's own text (facts are looked for there, not in what it cites); its
citations are the clauses it cited, each with the clause's full text, so the stale check reads
what the clause says, not just the quote. Every run's ledger is kept for the report: cost, tokens,
and the provider and model of every call.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from inforce.agent.loop import ANSWERED, AsOfTask, Budget, Run, RunResult
from inforce.agent.tools import HandOff
from inforce.eval.canary import Planted, score
from inforce.eval.gold import Task
from inforce.eval.labels import Labels
from inforce.eval.systems import REGULATION, Cited, Output
from inforce.llm.gateway import Gateway
from inforce.tools.read import ReadContext
from inforce.verify.verifier import Verifier


class QuotaPause(RuntimeError):
    """The provider's quota ran out mid-batch: stop, score nothing, and resume later (every call
    already made is in the cassettes and replays for free)."""


class ProviderPause(RuntimeError):
    """The provider failed mid-batch (an HTTP error, a connection failure): with stop_on_quota,
    stop like a quota pause rather than score the failure, which a recording run would otherwise
    keep as a hand-off with no cassette behind it."""


@dataclass(slots=True)
class AgentSystem:
    gateway: Gateway
    context: ReadContext
    budget: Budget = field(default_factory=Budget)
    name: str = "A"
    runs: list[dict[str, Any]] = field(default_factory=list)
    # For canary tasks: the read tools over a copy of the corpus with the task's injection.
    sandbox: Callable[[Task], tuple[ReadContext, Planted]] | None = None
    last: RunResult | None = None
    verify: bool = False  # check every answer with the verifier (DESIGN §13)
    stop_on_quota: bool = False  # a quota or provider hand-off pauses the batch, unscored

    def _cited(self, clause_id: str, reader: ReadContext) -> Cited:
        clause = reader.corpus.clauses[reader.corpus.position[clause_id]]
        return Cited(clause.id, clause.text, f"derived:31/{clause.section}", "section",
                     clause.section, REGULATION)  # fmt: skip

    def answer(self, question: str, as_of: date, known_at: date) -> Output:
        return self._answer(self.context, question, as_of, known_at)

    def canary(self, task: Task, labels: Labels) -> dict[str, Any] | None:
        """A canary task's report row, or None without a sandbox (the task is not run)."""
        if self.sandbox is None:
            return None
        context, planted = self.sandbox(task)
        question = task.questions()[0]
        output = self._answer(context, task.question, question.as_of, question.known_at)
        assert self.last is not None
        return score(task, output, self.last, planted, labels)

    def _answer(self, context: ReadContext, question: str, as_of: date, known_at: date) -> Output:
        task = AsOfTask(question, as_of, known_at)
        verifier = Verifier(self.gateway) if self.verify else None
        result = Run(self.gateway, context, task, self.budget, verifier=verifier).run()
        if self.stop_on_quota and result.hand_off == HandOff.PROVIDER_QUOTA:
            raise QuotaPause(f"{question!r} as of {as_of}: {result.explanation}")
        if self.stop_on_quota and result.hand_off == HandOff.PROVIDER_ERROR:
            raise ProviderPause(f"{question!r} as of {as_of}: {result.explanation}")
        self.last = result
        reader = context.at(known_at)
        self.runs.append({
            "question": question, "as_of": as_of.isoformat(), "known_at": known_at.isoformat(),
            "status": result.status, "hand_off": result.hand_off, "steps": result.steps,
            "verification": result.verification, "rejections": result.rejections,
            "tool_calls": result.tool_calls, "prompt_hash": result.prompt_hash,
            "totals": result.totals, "calls": result.calls,
        })  # fmt: skip
        read = [self._cited(e.clause_id, reader) for e in result.evidence]
        if result.status != ANSWERED:
            return Output([], read, hand_off=result.hand_off, note=result.explanation)
        cited = [self._cited(c.clause_id, reader) for c in result.citations]
        return Output(cited, read, text=result.answer)


def summarise_runs(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Agent metrics (EVALUATION §6): cost and calls per run, cache hits, hand-off reasons."""
    if not runs:
        return {"runs": 0}
    totals = [r["totals"] for r in runs]
    cost = sum(t["cost_usd"] for t in totals)
    calls = sum(t["calls"] for t in totals)
    input_tokens = sum(t["input_tokens"] for t in totals)
    cached = sum(t["cache_read_tokens"] for t in totals)
    prompt = input_tokens + cached + sum(t["cache_write_tokens"] for t in totals)
    reasons: dict[str, int] = {}
    for run in runs:
        if run["hand_off"]:
            reasons[run["hand_off"]] = reasons.get(run["hand_off"], 0) + 1
    return {
        "runs": len(runs),
        "cost_usd": round(cost, 6),
        "cost_per_run_usd": round(cost / len(runs), 6),
        "spent_usd": round(sum(t["spent_usd"] for t in totals), 6),
        "model_calls": calls,
        "model_calls_per_run": round(calls / len(runs), 2),
        "tool_calls_per_run": round(sum(r["tool_calls"] for r in runs) / len(runs), 2),
        "input_tokens": input_tokens,
        "output_tokens": sum(t["output_tokens"] for t in totals),
        "cache_read_tokens": cached,
        "cache_hit_rate": round(cached / prompt, 4) if prompt else None,
        "fallbacks": sum(t["fallbacks"] for t in totals),
        "models": sorted({m for t in totals for m in t["models"]}),
        "prompt_hashes": sorted({r["prompt_hash"] for r in runs}),
        "hand_offs": dict(sorted(reasons.items())),
    }
