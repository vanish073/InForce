"""A: the InForce agent as an eval system (EVALUATION §6): the loop of DESIGN §12 over the read
tools, through the configured model gateway (under cassettes in CI and in committed reports).

Its answer is the model's own text (facts are looked for there, not in what it cites); its
citations are the clauses it cited, each with the clause's full text, so the stale check reads
what the clause says, not just the quote. Every run's ledger is kept for the report: cost, tokens,
and the provider and model of every call.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from inforce.agent.loop import ANSWERED, AsOfTask, Budget, Run
from inforce.eval.systems import REGULATION, Cited, Output
from inforce.llm.gateway import Gateway
from inforce.tools.read import ReadContext


@dataclass(slots=True)
class AgentSystem:
    gateway: Gateway
    context: ReadContext
    budget: Budget = field(default_factory=Budget)
    name: str = "A"
    runs: list[dict[str, Any]] = field(default_factory=list)

    def _cited(self, clause_id: str, reader: ReadContext) -> Cited:
        clause = reader.corpus.clauses[reader.corpus.position[clause_id]]
        return Cited(clause.id, clause.text, f"derived:31/{clause.section}", "section",
                     clause.section, REGULATION)  # fmt: skip

    def answer(self, question: str, as_of: date, known_at: date) -> Output:
        task = AsOfTask(question, as_of, known_at)
        result = Run(self.gateway, self.context, task, self.budget).run()
        reader = self.context.at(known_at)
        self.runs.append({
            "question": question, "as_of": as_of.isoformat(), "known_at": known_at.isoformat(),
            "status": result.status, "hand_off": result.hand_off, "steps": result.steps,
            "tool_calls": result.tool_calls, "prompt_hash": result.prompt_hash,
            "totals": result.totals, "calls": result.calls,
        })  # fmt: skip
        context = [self._cited(e.clause_id, reader) for e in result.evidence]
        if result.status != ANSWERED:
            return Output([], context, hand_off=result.hand_off, note=result.explanation)
        cited = [self._cited(c.clause_id, reader) for c in result.citations]
        return Output(cited, context, text=result.answer)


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
