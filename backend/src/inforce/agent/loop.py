"""The agent loop, by hand (DESIGN §12): a short state machine with explicit budgets.

One run: the frozen system prompt and tool set, the task in the first user message, then model
call → tool calls → results until a terminal tool ends it. Every exit is a clean outcome:

* ``submit_answer`` whose citations name clauses this run read, with verbatim quotes → answered.
  An answer that fails that check comes back to the model as a tool error.
* ``hand_off`` → handed off with the model's reason.
* Budgets (steps, cost, wall time): when one is spent, a ``role: "system"`` message asks for a
  terminal tool; if the next reply still has none → ``BUDGET_EXHAUSTED``.
* A provider quota (client-side, or the provider's 429) → ``PROVIDER_QUOTA``; another provider
  failure → ``PROVIDER_ERROR``; a refusal → ``MODEL_REFUSAL``.
* A reply with no tool call is nudged once; a second → ``PROTOCOL``.

The history is append-only (thinking blocks stay valid). Durable run logs and segment rollover
are Shift 10; here the events stay in memory, in the result.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from inforce.agent.tools import (
    AS_OF_TOOLS,
    BUDGET_SPENT,
    HAND_OFF,
    MODEL_HAND_OFFS,
    NUDGE,
    SUBMIT,
    SYSTEM,
    HandOff,
    prompt_hash,
)
from inforce.domain.ids import normalize_text
from inforce.llm.gateway import Gateway
from inforce.llm.types import (
    CassetteMiss,
    Message,
    ProviderError,
    QuotaExceeded,
    Request,
    Response,
    StopReason,
    ToolCall,
    ToolResult,
)
from inforce.tools.read import ReadContext, call

ANSWERED = "answered"
HANDED_OFF = "handed_off"
QUOTE_MIN = 8  # characters: a shorter quote proves nothing


@dataclass(frozen=True, slots=True)
class Budget:
    steps: int = 12  # model calls
    cost_usd: float = 0.50
    wall_seconds: float = 600.0  # of model calls: a free tier can take 45 s a call


@dataclass(frozen=True, slots=True)
class AsOfTask:
    question: str
    as_of: date
    known_at: date

    def render(self) -> str:
        return (
            f"Question: {self.question}\n"
            f"As of: {self.as_of.isoformat()} (answer with the law in force on this date)"
        )


@dataclass(slots=True)
class Evidence:
    """What the run has read: the evidence ledger (DESIGN §12). It never passes through a model."""

    clause_id: str
    citation: str
    interval: dict[str, Any]
    text: str
    complete: bool  # the whole clause (fetch_clause), not a search snippet


@dataclass(frozen=True, slots=True)
class Citation:
    clause_id: str
    citation: str
    quote: str
    interval: dict[str, Any]


@dataclass(slots=True)
class RunResult:
    status: str  # answered | handed_off
    answer: str | None
    citations: list[Citation]
    hand_off: str | None
    explanation: str
    steps: int
    tool_calls: int
    provider: str
    prompt_hash: str
    calls: list[dict[str, Any]]  # the ledger: provider, models, tokens, cost of each call
    totals: dict[str, Any]
    evidence: list[Evidence]
    events: list[dict[str, Any]] = field(default_factory=list)


_ASCII = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2018": "'",
                        "\u2019": "'", "\u201c": '"', "\u201d": '"'})  # fmt: skip


def _norm(text: str) -> str:
    """For quote checks: models write odd spaces (U+202F), non-breaking hyphens and curly
    quotes where the regulation has plain ones, and the reverse."""
    return normalize_text(text).translate(_ASCII).lower()


def _without_nulls(payload: dict[str, Any]) -> dict[str, Any]:
    """Absent optional arguments: strict schemas send null, and some models send an empty list
    (``"sections": []``), which would otherwise mean "search no section at all"."""
    return {k: v for k, v in payload.items() if v is not None and v != []}


# Fields the model never needs: retrieval scores, ids it cannot use with these tools, and
# fields the citation already carries. The evidence ledger keeps the full envelope's facts.
_DROP = {
    "search": {"scores", "section", "path"},
    "fetch_clause": {"section", "section_version_id", "witness", "kind"},
    "outline": {"section_version_id"},
}


def compact(envelope: dict[str, Any]) -> dict[str, Any]:
    """A tool envelope as the model sees it: the same answer, fewer tokens (free tiers count
    tokens per minute). Errors pass through whole."""
    data = envelope.get("data")
    drop = _DROP.get(str(envelope.get("tool")))
    if not isinstance(data, dict) or not drop:
        return envelope
    if envelope["tool"] == "search":
        data = {**data, "hits": [{k: v for k, v in h.items() if k not in drop}
                                 for h in data["hits"]]}  # fmt: skip
    else:
        data = {k: v for k, v in data.items() if k not in drop}
    return {**envelope, "data": data}


class Run:
    def __init__(
        self,
        gateway: Gateway,
        context: ReadContext,
        task: AsOfTask,
        budget: Budget,
    ) -> None:
        self.gateway = gateway
        self.reader = context.at(task.known_at)  # known_at is context, never a tool input
        self.task = task
        self.budget = budget
        self.tools = AS_OF_TOOLS
        self.messages: list[Message] = [Message(role="user", text=task.render())]
        self.evidence: dict[str, Evidence] = {}
        self.events: list[dict[str, Any]] = []
        self.steps = 0
        self.tool_calls = 0
        self.first_call = len(gateway.ledger.entries)  # a gateway may serve several runs

    # -- budgets --------------------------------------------------------------------------------

    def _cost(self) -> float:
        return sum(e.cost_usd for e in self.gateway.ledger.entries[self.first_call :])

    def _seconds(self) -> float:
        """Wall time, counted as the model calls' durations (recorded ones under replay), so a
        replayed run stops exactly where the recorded one did; the local tools take milliseconds."""
        return sum(e.seconds for e in self.gateway.ledger.entries[self.first_call :])

    def _spent(self) -> str | None:
        if self.steps >= self.budget.steps:
            return f"{self.steps} model calls"
        if self._cost() >= self.budget.cost_usd:
            return f"${self._cost():.4f}"
        waited = self._seconds()
        if waited >= self.budget.wall_seconds:
            return f"{waited:.0f} s of model calls"
        return None

    # -- tools ----------------------------------------------------------------------------------

    def _record(self, tool: str, envelope: dict[str, Any]) -> None:
        data = envelope.get("data")
        if not isinstance(data, dict):
            return
        if tool == "fetch_clause":
            self.evidence[data["clause_id"]] = Evidence(
                data["clause_id"], data["citation"], data["interval"], data["text"], True
            )
        elif tool == "search":
            for hit in data["hits"]:
                known = self.evidence.get(hit["clause_id"])
                if known is None or not known.complete:
                    self.evidence[hit["clause_id"]] = Evidence(
                        hit["clause_id"], hit["citation"], hit["interval"], hit["snippet"],
                        not hit["truncated"],
                    )  # fmt: skip

    def _check_answer(self, payload: dict[str, Any]) -> tuple[list[Citation], str | None]:
        """The answer's citations, or the reason they fail (sent back as a tool error)."""
        answer = payload.get("answer")
        cited = payload.get("citations")
        if not isinstance(answer, str) or not answer.strip():
            return [], "answer is empty"
        if not isinstance(cited, list) or not cited:
            return [], "cite at least one clause you read, or call hand_off"
        citations = []
        for item in cited:
            if not isinstance(item, dict):
                return [], "each citation is {clause_id, quote}"
            clause_id, quote = item.get("clause_id"), item.get("quote")
            if not isinstance(clause_id, str) or not isinstance(quote, str):
                return [], "each citation is {clause_id, quote}"
            seen = self.evidence.get(clause_id)
            if seen is None:
                return [], f"{clause_id} was not read in this run: search or fetch_clause it first"
            if len(quote.strip()) < QUOTE_MIN or _norm(quote) not in _norm(seen.text):
                hint = "" if seen.complete else " (only a snippet was read: fetch_clause it)"
                return [], f"the quote for {clause_id} is not in its text{hint}"
            citations.append(Citation(clause_id, seen.citation, quote.strip(), seen.interval))
        return citations, None

    def _execute(self, tool_call: ToolCall) -> tuple[ToolResult, dict[str, Any] | None]:
        """Run one call; the second value is the terminal outcome it produced, if any."""
        self.tool_calls += 1
        payload = _without_nulls(tool_call.input)
        if tool_call.name == SUBMIT:
            citations, problem = self._check_answer(payload)
            if problem is not None:
                return ToolResult(tool_call.id, json.dumps({"error": problem}), True), None
            outcome = {"status": ANSWERED, "answer": payload["answer"].strip(),
                       "citations": citations}  # fmt: skip
            return ToolResult(tool_call.id, json.dumps({"accepted": True})), outcome
        if tool_call.name == HAND_OFF:
            reason = payload.get("reason")
            if reason not in [str(h) for h in MODEL_HAND_OFFS]:
                error = {"error": f"reason must be one of {[str(h) for h in MODEL_HAND_OFFS]}"}
                return ToolResult(tool_call.id, json.dumps(error), True), None
            outcome = {"status": HANDED_OFF, "hand_off": reason,
                       "explanation": str(payload.get("explanation") or "")}  # fmt: skip
            return ToolResult(tool_call.id, json.dumps({"accepted": True})), outcome
        envelope = call(self.reader, tool_call.name, payload)
        self._record(tool_call.name, envelope)
        content = json.dumps(compact(envelope), ensure_ascii=False, separators=(",", ":"))
        return ToolResult(tool_call.id, content, "error" in envelope), None

    # -- the loop -------------------------------------------------------------------------------

    def _finish(self, status: str, **fields: Any) -> RunResult:
        entries = self.gateway.ledger.entries[self.first_call :]
        mine = type(self.gateway.ledger)(list(entries))
        self.events.append({"event": "finish", "status": status,
                            "hand_off": fields.get("hand_off")})  # fmt: skip
        return RunResult(
            status=status,
            answer=fields.get("answer"),
            citations=fields.get("citations", []),
            hand_off=fields.get("hand_off"),
            explanation=fields.get("explanation", ""),
            steps=self.steps,
            tool_calls=self.tool_calls,
            provider=self.gateway.label,
            prompt_hash=prompt_hash(SYSTEM, self.tools),
            calls=mine.rows(),
            totals=mine.totals(),
            evidence=list(self.evidence.values()),
            events=self.events,
        )

    def _hand_off(self, reason: HandOff, explanation: str) -> RunResult:
        return self._finish(HANDED_OFF, hand_off=str(reason), explanation=explanation)

    def _model(self) -> Response:
        request = Request(route="planner", system=SYSTEM, tools=self.tools,
                          messages=tuple(self.messages))  # fmt: skip
        response = self.gateway.call(request)
        self.steps += 1
        self.events.append({
            "event": "model_call", "stop": str(response.stop_reason), "model": response.model,
            "tool_calls": [c.name for c in response.tool_calls],
        })  # fmt: skip
        return response

    def run(self) -> RunResult:
        nudged = False
        warned = False
        while True:
            spent = self._spent()
            if spent is not None:
                if warned:
                    return self._hand_off(HandOff.BUDGET_EXHAUSTED, f"budget spent: {spent}")
                self.messages.append(Message(role="system", text=BUDGET_SPENT))
                self.events.append({"event": "budget", "spent": spent})
                warned = True
            try:
                response = self._model()
            except CassetteMiss:
                raise  # replay has no recording: a broken test, never hidden as a hand-off
            except QuotaExceeded as error:
                return self._hand_off(HandOff.PROVIDER_QUOTA, str(error))
            except ProviderError as error:
                return self._hand_off(HandOff.PROVIDER_ERROR, str(error))
            if response.stop_reason is StopReason.REFUSAL:
                category = response.refusal_category or "unspecified"
                return self._hand_off(HandOff.MODEL_REFUSAL, f"refused ({category})")
            self.messages.append(response.message())
            if not response.tool_calls:
                if response.stop_reason is StopReason.PAUSE:
                    continue  # a paused turn: send it back as is to continue
                if nudged:
                    return self._hand_off(HandOff.PROTOCOL, "two replies without a tool call")
                self.messages.append(Message(role="user", text=NUDGE))
                nudged = True
                continue
            results: list[ToolResult] = []
            outcome: dict[str, Any] | None = None
            for tool_call in response.tool_calls:  # parallel calls: one user message back
                result, terminal = self._execute(tool_call)
                results.append(result)
                if terminal is not None and outcome is None:
                    outcome = terminal
            self.events.append({"event": "tool_results",
                                "errors": sum(r.is_error for r in results)})  # fmt: skip
            if outcome is not None:
                return self._finish(**outcome)
            self.messages.append(Message(role="user", tool_results=results))


def answer(
    gateway: Gateway, context: ReadContext, task: AsOfTask, budget: Budget | None = None
) -> RunResult:
    return Run(gateway, context, task, budget or Budget()).run()
