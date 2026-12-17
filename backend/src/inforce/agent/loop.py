"""The agent loop, by hand (DESIGN §12): a short state machine with explicit budgets, logged
step by step so a crashed run resumes where it stopped.

One run: the task's frozen system prompt and tool set, the task in the first user message, then
model call → tool calls → results until a terminal tool ends it. Every exit is a clean outcome:

* ``submit_answer`` whose citations name clauses this run read, with verbatim quotes → answered.
  An answer that fails that check comes back to the model as a tool error.
* ``hand_off`` → handed off with the model's reason.
* Budgets (steps, cost, wall time): when one is spent, a ``role: "system"`` message asks for a
  terminal tool; if the next reply still has none → ``BUDGET_EXHAUSTED``.
* A provider quota (client-side, or the provider's 429) → ``PROVIDER_QUOTA``; another provider
  failure → ``PROVIDER_ERROR``; a refusal → ``MODEL_REFUSAL``.
* A reply with no tool call is nudged; a second one in a row → ``PROTOCOL``.

**Durable** (decision 2). Each model reply is appended to the run log before any of its tool calls
runs, and the tool results (with what they added to the evidence ledger) right after. ``Run.run``
first replays the log: it rebuilds the message history byte for byte, the budgets spent and the
evidence, then continues. A reply whose tools had not all been logged is acted on again without a
new model call; write tools are idempotent per step, so nothing is staged twice.

**Segments** (decision 3). The history inside a segment is append-only. When the next request
would pass ``segment_tokens``, the run continues in a new conversation seeded with the task, the
evidence ledger (every clause read, with its interval and text) and a work log of the calls so far.
Both are built from the run's own records, never by a model, so no evidence is summarised away and
a rollover replays exactly.

A tool outside the task's own set is refused before anything runs: the as-of task cannot stage,
whatever a document tells it (DESIGN §15).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from typing import Any, Protocol

from inforce.agent.runlog import RUNNING, RunLog
from inforce.agent.tools import (
    AS_OF_TOOLS,
    BUDGET_SPENT,
    HAND_OFF,
    MODEL_HAND_OFFS,
    NUDGE,
    SUBMIT,
    SYSTEM,
    TERMINAL_TOOLS,
    HandOff,
    prompt_hash,
)
from inforce.agent.write import STAGE_EDGE, WRITE_NAMES, stage_edge
from inforce.llm.gateway import Gateway
from inforce.llm.ledger import Entry, Ledger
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
    ToolSpec,
    Usage,
)
from inforce.tools.read import ReadContext, call
from inforce.verify.verifier import Verifier, quoted

ANSWERED = "answered"
HANDED_OFF = "handed_off"
TERMINAL_NAMES = frozenset(t.name for t in TERMINAL_TOOLS)
QUOTE_MIN = 8  # characters: a shorter quote proves nothing
SEGMENT_TOKENS = 60_000  # a prompt above this starts a new segment
EXCERPT = 600  # characters of each clause in a segment's seed
# A seed's parts, in characters: what fits beside the frozen prefix (about 6,400 characters)
# under the smallest segment limit (Groq's 5,200 tokens) with room left for a long tool result.
SEED_EVIDENCE = 4000  # clauses repeated with their text, the latest reads first
SEED_SHORT = 160  # characters of each clause's text in its short seed line
SEED_NAMED = 400  # the other clauses read, named only
SEED_WORK = 2000  # the work log's latest lines
LAST_CALLS = 2  # model calls after the budget warning: a late read call is refused, and the
# next call can still finish
# A run that gives up (its budget spent, or the model finding too little) after a read found the
# text asked about only outside the as-of date hands off for that reason: the tools know it.
OUT_OF_WINDOW = {
    "NO_MATCH_IN_FORCE": HandOff.NOT_IN_FORCE,
    "WITHDRAWN_AS_OF": HandOff.NOT_IN_FORCE,
    "NOT_YET_EFFECTIVE": HandOff.NOT_YET_EFFECTIVE,
}
VAGUE_HAND_OFFS = {str(HandOff.BUDGET_EXHAUSTED), str(HandOff.INSUFFICIENT_EVIDENCE)}

type Checkpoint = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class Budget:
    steps: int = 12  # model calls
    cost_usd: float = 0.50
    wall_seconds: float = 600.0  # of model calls: a free tier can take 45 s a call


class Task(Protocol):
    @property
    def kind(self) -> str: ...
    @property
    def known_at(self) -> date: ...
    @property
    def system(self) -> str: ...
    @property
    def tools(self) -> tuple[ToolSpec, ...]: ...
    def render(self) -> str: ...
    def spec(self) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class AsOfTask:
    question: str
    as_of: date
    known_at: date

    @property
    def kind(self) -> str:
        return "ask"

    @property
    def system(self) -> str:
        return SYSTEM

    @property
    def tools(self) -> tuple[ToolSpec, ...]:
        return AS_OF_TOOLS

    def render(self) -> str:
        return (
            f"Question: {self.question}\n"
            f"As of: {self.as_of.isoformat()} (answer with the law in force on this date)"
        )

    def spec(self) -> dict[str, Any]:
        return {"kind": self.kind, "question": self.question, "as_of": self.as_of.isoformat(),
                "known_at": self.known_at.isoformat()}  # fmt: skip


@dataclass(slots=True)
class Evidence:
    """What the run has read: the evidence ledger (DESIGN §12). It never passes through a model."""

    clause_id: str
    citation: str
    interval: dict[str, Any]
    text: str
    complete: bool  # the whole clause, not a search snippet
    fetched: bool = False  # read by fetch_clause, not only returned by a search
    # The clause whose fetch returned this one as a subparagraph. A table's citation is its
    # section's ("31 CFR 1010.821"), so the citation alone does not say it lies within it.
    parent: str | None = None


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
    run_id: str = "run"
    proposals: list[str] = field(default_factory=list)  # ids this run staged
    refused_tools: list[str] = field(default_factory=list)  # calls outside the task's tools
    tool_inputs: list[dict[str, Any]] = field(default_factory=list)  # every call, as made
    segments: int = 1
    verification: dict[str, Any] | None = None  # the verifier's last report on this run's answer
    rejections: int = 0  # answers the verifier sent back
    events: list[dict[str, Any]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        body = asdict(self)
        del body["events"]
        return body

    @classmethod
    def from_json(cls, body: dict[str, Any], events: list[dict[str, Any]]) -> RunResult:
        fields = dict(body)
        fields["citations"] = [Citation(**c) for c in body["citations"]]
        fields["evidence"] = [Evidence(**e) for e in body["evidence"]]
        return cls(**fields, events=events)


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
        if not data.get("adjusted_in"):  # absent unless a penalty was read (older recordings)
            data.pop("adjusted_in", None)
        for key in ("context", "subparagraphs", "adjusted_in"):  # intervals: in the ledger
            if data.get(key):
                data[key] = [{k: v for k, v in x.items() if k != "interval"} for x in data[key]]
    return {**envelope, "data": data}


def _wire(name: str, envelope: dict[str, Any]) -> str:
    """A tool result as the model receives it. The bytes are part of every recorded request, so
    they never change: the terminal tools' results keep ``json.dumps``'s default form (as since
    Shift 09), every other tool's the compact form."""
    if name in (SUBMIT, HAND_OFF):
        return json.dumps(envelope)
    return json.dumps(compact(envelope), ensure_ascii=False, separators=(",", ":"))


def _summary(name: str, envelope: dict[str, Any]) -> str:
    """One line of the work log: what a call returned, without its text."""
    error = envelope.get("error")
    if isinstance(error, dict):
        return f"error {error.get('code') or error.get('reason')}"
    if isinstance(error, str):
        return f"rejected: {error}"
    data = envelope.get("data")
    if not isinstance(data, dict):
        return "accepted" if envelope.get("accepted") else "done"
    if name == "search":
        return f"{len(data['hits'])} hits: " + ", ".join(h["citation"] for h in data["hits"])
    if name == "fetch_clause":
        return f"read {data['citation']} ({data['clause_id']})"
    if name == "outline":
        return f"{len(data['entries'])} entries of {data['section']}"
    if name == "resolve_reference":
        return "candidates: " + ", ".join(c["ref"] for c in data["candidates"][:5])
    if name == "history":
        return f"{len(data['versions'])} versions, {len(data['edges'])} edges"
    if name == STAGE_EDGE:
        return f"staged {data['proposal_id']}"
    return "done"


def response_json(response: Response) -> dict[str, Any]:
    return {
        "text": response.text,
        "tool_calls": [{"id": c.id, "name": c.name, "input": c.input} for c in response.tool_calls],
        "stop_reason": str(response.stop_reason),
        "usage": asdict(response.usage),
        "provider": response.provider,
        "model": response.model,
        "native": list(response.native),
        "fallback": response.fallback,
        "refusal_category": response.refusal_category,
    }


def response_from(body: dict[str, Any]) -> Response:
    return Response(
        text=body["text"],
        tool_calls=tuple(ToolCall(c["id"], c["name"], c["input"]) for c in body["tool_calls"]),
        stop_reason=StopReason(body["stop_reason"]),
        usage=Usage(**body["usage"]),
        provider=body["provider"],
        model=body["model"],
        native=tuple(body["native"]),
        fallback=body["fallback"],
        refusal_category=body["refusal_category"],
    )


def _paragraph(citation: str) -> str:
    """A citation's top-level paragraph: "31 CFR 1010.380(a)(1)(ii)" → "31 CFR 1010.380(a)"."""
    match = re.match(r"^.*?\d+\.\d+(?:\([^)]*\))?", citation)
    return match.group(0) if match else citation


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


def salvaged(response: Response, step: int) -> Response:
    """A reply that writes a terminal call's arguments as plain text (gpt-oss does, near the end
    of a run: '{"answer": ..., "citations": [...]}'), as that call. Done before the reply is
    logged, so the run, its replay and the next request all see an ordinary tool call."""
    if response.tool_calls or not response.text.strip():
        return response
    try:
        body = json.loads(_FENCE.sub("", response.text.strip()))
    except json.JSONDecodeError:
        return response
    if not isinstance(body, dict):
        return response
    if isinstance(body.get("arguments"), dict) and body.get("name") in (SUBMIT, HAND_OFF):
        name, arguments = str(body["name"]), body["arguments"]
    elif "answer" in body and "citations" in body:
        name, arguments = SUBMIT, body
    elif body.get("reason") in [str(h) for h in MODEL_HAND_OFFS]:
        name, arguments = HAND_OFF, body
    else:
        return response
    call = ToolCall(f"salvaged-{step}", name, arguments)
    # native is dropped: a provider replaying its own content would send a turn without the call
    return replace(response, text="", tool_calls=(call,), stop_reason=StopReason.TOOL_USE,
                   native=())  # fmt: skip


class Run:
    def __init__(
        self,
        gateway: Gateway,
        context: ReadContext,
        task: Task,
        budget: Budget,
        *,
        log: RunLog | None = None,
        segment_tokens: int | None = None,
        checkpoint: Checkpoint | None = None,
        verifier: Verifier | None = None,
    ) -> None:
        """``segment_tokens``: the prompt size that starts a new segment; by default the planner
        route's own setting (a provider with a small per-request limit), else SEGMENT_TOKENS."""
        self.gateway = gateway
        self.reader = context.at(task.known_at)  # known_at is context, never a tool input
        self.task = task
        self.budget = budget
        self.log = log or RunLog.memory()
        routes = gateway.provider.routes
        configured = routes["planner"].segment_tokens if "planner" in routes else None
        self.segment_tokens = segment_tokens or configured or SEGMENT_TOKENS
        self.checkpoint = checkpoint or (lambda _: None)
        self.tools = task.tools
        self.tool_names = frozenset(t.name for t in self.tools)
        self.messages: list[Message] = [Message(role="user", text=task.render())]
        self.evidence: dict[str, Evidence] = {}
        self.entries: list[Entry] = []
        self.steps = 0
        self.tool_calls = 0
        self.nudged = False
        self.warned_at: int | None = None  # the step count when the budget warning went out
        self.refused: list[str] = []
        self.tool_inputs: list[dict[str, Any]] = []
        self.work: list[str] = []
        self.segments = 1
        self._pending: Response | None = None  # a logged reply not yet acted on
        self._outcome: dict[str, Any] | None = None  # a logged terminal outcome not yet finished
        self._result: RunResult | None = None
        self.verifier = verifier
        self.verification: dict[str, Any] | None = None
        self.rejections = 0
        self._verifier_entries: list[Entry] = []  # the verifier's calls in the current step

    # -- the log --------------------------------------------------------------------------------

    def _append(self, kind: str, payload: dict[str, Any]) -> None:
        self.log.append(kind, payload)
        self.checkpoint(kind)

    def _replay(self) -> None:
        """Rebuild the state of a run from its log (nothing in it is run again)."""
        for event in self.log.events:
            kind, payload = event["type"], event["payload"]
            if kind == "run_started":
                if payload["task"] != self.task.spec():
                    raise ValueError(f"run {self.log.run_id} is a run of another task")
            elif kind == "model_call":
                response = response_from(payload["response"])
                self.entries.append(Entry(**payload["entry"]))
                self.steps = payload["step"]
                self.messages.append(response.message())
                self._pending = response
                if response.tool_calls:
                    self.nudged = False
            elif kind == "message":
                self.messages.append(Message(role=payload["role"], text=payload["text"]))
                if payload["purpose"] == "nudge":
                    self.nudged = True
                    self._pending = None
                elif payload["purpose"] == "budget":
                    self.warned_at = payload["at_step"]
            elif kind == "tool_results":
                self._pending = None
                self._apply_results(payload)
            elif kind == "segment":
                self.messages = [Message(role="user", text=payload["seed"])]
                self.segments = payload["segment"]
            elif kind == "finished":
                self._result = RunResult.from_json(payload["result"], self.log.events)

    def _apply_results(self, payload: dict[str, Any]) -> None:
        """A step's logged results, applied to the state (in a run, and on replay alike)."""
        self.tool_calls += len(payload["results"])
        for item in payload["evidence"]:  # each moves to the end: the latest read last
            self.evidence.pop(item["clause_id"], None)
            self.evidence[item["clause_id"]] = Evidence(**item)
        self.refused += payload["refused"]
        self.tool_inputs += payload["inputs"]
        self.work += payload["work"]
        self.entries += [Entry(**e) for e in payload.get("verifier_entries", [])]
        self.rejections = payload.get("rejections", self.rejections)
        self.verification = payload.get("verification") or self.verification
        if payload["outcome"] is not None:
            self._outcome = payload["outcome"]
            return
        results = [ToolResult(r["tool_use_id"], r["content"], r["is_error"])
                   for r in payload["results"]]  # fmt: skip
        self.messages.append(Message(role="user", tool_results=results))

    # -- budgets --------------------------------------------------------------------------------

    def _cost(self) -> float:
        return sum(e.cost_usd for e in self.entries)

    def _seconds(self) -> float:
        """Wall time, counted as the model calls' durations (recorded ones under replay), so a
        replayed run stops exactly where the recorded one did; the local tools take milliseconds."""
        return sum(e.seconds for e in self.entries)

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

    def _record(self, tool: str, envelope: dict[str, Any], changed: list[str]) -> None:
        data = envelope.get("data")
        if not isinstance(data, dict):
            return
        if tool == "fetch_clause":
            known = self.evidence.get(data["clause_id"])
            self.evidence[data["clause_id"]] = Evidence(
                data["clause_id"], data["citation"], data["interval"], data["text"], True, True,
                known.parent if known else None,
            )  # fmt: skip
            changed.append(data["clause_id"])
            for part in data.get("subparagraphs") or []:  # whole, each with its own interval
                self.evidence[part["clause_id"]] = Evidence(
                    part["clause_id"], part["citation"], part["interval"], part["text"], True, True,
                    data["clause_id"],
                )  # fmt: skip
                changed.append(part["clause_id"])
            for table in data.get("adjusted_in") or []:  # read whole, and citable
                self.evidence[table["clause_id"]] = Evidence(
                    table["clause_id"], table["citation"], table["interval"], table["text"], True,
                    True,
                )  # fmt: skip
                changed.append(table["clause_id"])
        elif tool == "search":
            for hit in data["hits"]:
                known = self.evidence.get(hit["clause_id"])
                if known is None or not known.complete:
                    self.evidence[hit["clause_id"]] = Evidence(
                        hit["clause_id"], hit["citation"], hit["interval"], hit["snippet"],
                        not hit["truncated"],
                    )  # fmt: skip
                    changed.append(hit["clause_id"])

    def _quote_problem(self, clause_id: str, quote: str) -> str | None:
        seen = self.evidence.get(clause_id)
        if seen is None:
            return f"{clause_id} was not read in this run: search or fetch_clause it first"
        # A clause's text includes its subparagraphs': models quote a list through its items.
        below = [e.text for e in self._below(seen)]
        if not quoted(quote, [seen.text, *below]):
            hint = "" if seen.complete else " (only a snippet was read: fetch_clause it)"
            return f"the quote for {clause_id} is not in its text{hint}"
        return None

    def _below(self, seen: Evidence) -> list[Evidence]:
        """What the run read inside a clause: its subparagraphs, and the tables a fetch of it
        returned (a table's citation is its section's)."""
        inside = seen.citation + "("
        return [e for e in self.evidence.values()
                if e.citation.startswith(inside) or e.parent == seen.clause_id]  # fmt: skip

    def _pinpoint(self, citation: Citation) -> Citation:
        """The citation of the clause that holds its quote: a quote of a section from its table,
        or of a list from one item, cites that table or item ("31 CFR 1010.821" cited for Table
        1's row did not carry the row, 2026-12-13). A quote across a lead-in and its items keeps
        the clause cited."""
        seen = self.evidence[citation.clause_id]
        if quoted(citation.quote, [seen.text]):
            return citation
        holders = [e for e in self._below(seen) if quoted(citation.quote, [e.text])]
        if len(holders) != 1:
            return citation
        part = holders[0]
        return Citation(part.clause_id, part.citation, citation.quote, part.interval)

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
            problem = self._quote_problem(clause_id, quote)
            if problem is not None:
                return [], problem
            seen = self.evidence[clause_id]
            citations.append(Citation(clause_id, seen.citation, quote.strip(), seen.interval))
        return citations, None

    def _execute(
        self, tool_call: ToolCall, changed: list[str]
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Run one call: its envelope, and the terminal outcome it produced, if any."""
        payload = _without_nulls(tool_call.input)
        name = tool_call.name
        if name not in self.tool_names:
            return {"tool": name, "error": f"there is no tool named {name} in this task"}, None
        if self.warned_at is not None and name not in TERMINAL_NAMES:
            return {"tool": name, "error": BUDGET_SPENT}, None  # the budget is spent: finish
        if name == SUBMIT:
            citations, problem = self._check_answer(payload)
            if problem is not None:
                return {"error": problem}, None
            answer = payload["answer"].strip()
            if self.verifier is not None:
                rejected = self._verify(answer, citations)
                if rejected is not None:
                    return rejected
            # Checked as the model cited them; reported at the clause that holds each quote.
            pinpointed = [asdict(self._pinpoint(c)) for c in citations]
            outcome = {"status": ANSWERED, "answer": answer, "citations": pinpointed}
            return {"accepted": True}, outcome
        if name == HAND_OFF:
            reason = payload.get("reason")
            if reason not in [str(h) for h in MODEL_HAND_OFFS]:
                return {"error": f"reason must be one of {[str(h) for h in MODEL_HAND_OFFS]}"}, None
            outcome = {"status": HANDED_OFF, "hand_off": reason,
                       "explanation": str(payload.get("explanation") or "")}  # fmt: skip
            return {"accepted": True}, outcome
        if name in WRITE_NAMES:
            return stage_edge(self.log.store, self.log.run_id, self.steps, payload,
                              self._quote_problem), None  # fmt: skip
        envelope = call(self.reader, name, payload)
        self._record(name, envelope, changed)
        return envelope, None

    def _verify(
        self, answer: str, citations: list[Citation]
    ) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
        """Run the verifier on an accepted answer (DESIGN §13). None: it passed. Otherwise the
        envelope for the model and, on the second rejection or a provider failure, the outcome
        that ends the run."""
        assert self.verifier is not None
        as_of = getattr(self.task, "as_of", None)
        if not isinstance(as_of, date):
            raise ValueError(f"the verifier needs a task with an as_of date, not {self.task.kind}")
        before = len(self.gateway.ledger.entries)
        try:
            report = self.verifier.check(answer, [c.clause_id for c in citations], self.reader,
                                         as_of)  # fmt: skip
        except CassetteMiss:
            raise
        except QuotaExceeded as error:
            return {"error": "the verifier could not run"}, {
                "status": HANDED_OFF, "hand_off": str(HandOff.PROVIDER_QUOTA),
                "explanation": f"verifier: {error}"}  # fmt: skip
        except ProviderError as error:
            return {"error": "the verifier could not run"}, {
                "status": HANDED_OFF, "hand_off": str(HandOff.PROVIDER_ERROR),
                "explanation": f"verifier: {error}"}  # fmt: skip
        finally:
            made = self.gateway.ledger.entries[before:]
            self.entries += made
            self._verifier_entries += made
        self.verification = report.to_json()
        if report.ok:
            return None
        self.rejections += 1
        failures = report.failures()
        if self.rejections >= 2:
            return {"error": "the verifier rejected the answer again"}, {
                "status": HANDED_OFF, "hand_off": str(HandOff.VERIFIER_REJECTED),
                "explanation": "; ".join(failures)}  # fmt: skip
        return {
            "error": "The verifier rejected the answer: "
            + "; ".join(failures)
            + ". Correct these claims from the clauses you read, or call hand_off."
        }, None

    def _act(self, response: Response) -> RunResult | None:
        """Everything a logged reply leads to, up to the next model call."""
        if response.stop_reason is StopReason.REFUSAL:
            category = response.refusal_category or "unspecified"
            return self._hand_off(HandOff.MODEL_REFUSAL, f"refused ({category})")
        if not response.tool_calls:
            if response.stop_reason is StopReason.PAUSE:
                return None  # a paused turn: send it back as is to continue
            if self.nudged:
                return self._hand_off(HandOff.PROTOCOL, "two replies in a row without a tool call")
            self.nudged = True
            self.messages.append(Message(role="user", text=NUDGE))
            self._append("message", {"role": "user", "text": NUDGE, "purpose": "nudge"})
            return None
        self.nudged = False  # a nudge answers one reply in plain text, not the whole run
        self._verifier_entries = []
        results: list[dict[str, Any]] = []
        work: list[str] = []
        inputs: list[dict[str, Any]] = []
        refused: list[str] = []
        changed: list[str] = []
        outcome: dict[str, Any] | None = None
        for index, tool_call in enumerate(response.tool_calls):  # parallel: one message back
            envelope, terminal = self._execute(tool_call, changed)
            if tool_call.name not in self.tool_names:
                refused.append(tool_call.name)
            content = _wire(tool_call.name, envelope)
            results.append({"tool_use_id": tool_call.id, "content": content,
                            "is_error": "error" in envelope})  # fmt: skip
            inputs.append({"step": self.steps, "name": tool_call.name, "input": tool_call.input})
            args = json.dumps(_without_nulls(tool_call.input), ensure_ascii=False)
            work.append(f"step {self.steps}: {tool_call.name}({args[:160]}) → "
                        f"{_summary(tool_call.name, envelope)[:200]}")  # fmt: skip
            if terminal is not None and outcome is None:
                outcome = terminal
            self.checkpoint(f"tool:{index}")
        for clause_id in dict.fromkeys(changed):  # as _apply_results orders them on replay
            self.evidence[clause_id] = self.evidence.pop(clause_id)
        payload = {
            "step": self.steps, "results": results, "work": work, "inputs": inputs,
            "refused": refused, "outcome": outcome,
            "evidence": [asdict(self.evidence[c]) for c in dict.fromkeys(changed)],
        }  # fmt: skip
        if self.verifier is not None:  # absent otherwise: logs without a verifier stay as they were
            payload["verifier_entries"] = [asdict(e) for e in self._verifier_entries]
            payload["rejections"] = self.rejections
            payload["verification"] = self.verification
        self.log.append("tool_results", payload)
        # Applied from the logged payload, so a run and its replay hold the same state.
        self.tool_calls += len(results)
        self.refused += refused
        self.tool_inputs += inputs
        self.work += work
        self.checkpoint("tool_results")
        if outcome is not None:
            return self._finish(**outcome)
        self.messages.append(Message(role="user", tool_results=[
            ToolResult(str(r["tool_use_id"]), str(r["content"]), bool(r["is_error"]))
            for r in results
        ]))  # fmt: skip
        if self._next_prompt() > self.segment_tokens:
            self._rollover()
        return None

    def _next_prompt(self) -> int:
        """The size of the request about to be sent: at least the last prompt the provider
        counted, and at least the estimate of the next one, which also carries the new tool
        results (a search adds about a thousand tokens). Both replay exactly."""
        last = self.entries[-1]
        counted = last.input_tokens + last.cache_read_tokens + last.cache_write_tokens
        upcoming = Request(route="planner", system=self.task.system, tools=self.tools,
                           messages=tuple(self.messages))  # fmt: skip
        return max(counted, self.gateway.estimate(upcoming))

    def _seed(self) -> str:
        lines = [
            self.task.render(), "",
            "This run continues in a new conversation: the earlier one grew too long. Below is "
            "everything read so far and the calls made. Cite clauses by clause_id, quoting their "
            "text; fetch_clause any you need in full.", "", "Evidence read so far:",
        ]  # fmt: skip
        # The seed must leave room for the next tool result inside the segment limit, however
        # much was read: a list fetched whole adds every item to the evidence. So no paragraph
        # may crowd out another: each top-level paragraph read (§ 1010.950(a), § 1010.380(a), …)
        # gets a short line in turn, one item at a time, the latest reads first, and lines grow
        # longer only after every paragraph has had its turn. A clause the answer needs, read
        # before a long list, would otherwise drop out, and the model would fetch it again and
        # fill the next segment (a loop seen on Groq's small segments). Clauses fetch_clause read
        # come before the short whole clauses a search merely returned: three searches return up
        # to thirty, and they once pushed out a clause fetched the step before, so the model
        # handed off for want of a quote it had read. Search snippets are left out: the work log
        # names what each search found.
        read = [e for e in self.evidence.values() if e.text and e.complete]  # reading order
        fetched = [e for e in reversed(read) if e.fetched]  # the latest first
        found = [e for e in reversed(read) if not e.fetched]
        groups: dict[str, list[Evidence]] = {}
        for e in fetched:
            groups.setdefault(_paragraph(e.citation), []).append(e)
        turns = [
            group[turn]
            for turn in range(max((len(g) for g in groups.values()), default=0))
            for group in groups.values()
            if turn < len(group)
        ]
        room = SEED_EVIDENCE
        width: dict[str, int] = {}
        for e in [*turns, *found]:
            size = len(self._seed_line(e, SEED_SHORT))
            if size <= room:
                width[e.clause_id] = SEED_SHORT
                room -= size
        for e in [*(e for g in groups.values() for e in g), *found]:  # then longer lines
            if e.clause_id in width:
                extra = len(self._seed_line(e, EXCERPT)) - len(self._seed_line(e, SEED_SHORT))
                if extra <= room:
                    width[e.clause_id] = EXCERPT
                    room -= extra
        lines += [self._seed_line(e, width[e.clause_id]) for e in read if e.clause_id in width]
        others = [e.citation for e in [*fetched, *found] if e.clause_id not in width]
        if others:
            named = ", ".join(others)
            if len(named) > SEED_NAMED:
                named = named[:SEED_NAMED].rsplit(", ", 1)[0] + ", …"
            lines.append(f"- also read (fetch_clause again to quote): {named}")
        work: list[str] = []
        room = SEED_WORK
        for w in reversed(self.work):
            if len(w) + 3 > room:
                work.insert(0, "(earlier calls omitted)")
                break
            work.insert(0, w)
            room -= len(w) + 3
        lines += ["", "Work so far:", *(f"- {w}" for w in work)]
        return "\n".join(lines)

    @staticmethod
    def _seed_line(e: Evidence, limit: int = EXCERPT) -> str:
        until = e.interval.get("valid_until") or "further notice"
        text = e.text if len(e.text) <= limit else e.text[:limit].rsplit(" ", 1)[0] + " …"
        return (f"- {e.clause_id} | {e.citation} | in force {e.interval['valid_from']} to "
                f"{until} | {text}")  # fmt: skip

    def _rollover(self) -> None:
        seed = self._seed()
        self.segments += 1
        self.messages = [Message(role="user", text=seed)]
        self._append("segment", {"segment": self.segments, "seed": seed})

    # -- the loop -------------------------------------------------------------------------------

    def _finish(self, status: str, **fields: Any) -> RunResult:
        window = self._window() if fields.get("hand_off") in VAGUE_HAND_OFFS else None
        if window is not None:  # the tools said why there is no answer: that is the reason
            reason, said = window
            fields["hand_off"] = str(reason)
            fields["explanation"] = f"{fields.get('explanation') or ''} (the tools: {said})".strip()
        ledger = Ledger(list(self.entries))
        result = RunResult(
            status=status,
            answer=fields.get("answer"),
            citations=[Citation(**c) for c in fields.get("citations", [])],
            hand_off=fields.get("hand_off"),
            explanation=fields.get("explanation", ""),
            steps=self.steps,
            tool_calls=self.tool_calls,
            provider=self.gateway.label,
            prompt_hash=prompt_hash(self.task.system, self.tools),
            calls=ledger.rows(),
            totals=ledger.totals(),
            evidence=list(self.evidence.values()),
            run_id=self.log.run_id,
            proposals=[p["_id"] for p in self.log.proposals()],
            refused_tools=list(self.refused),
            tool_inputs=list(self.tool_inputs),
            segments=self.segments,
            verification=self.verification,
            rejections=self.rejections,
        )
        self.log.append("finished", {"result": result.to_json()})
        self.log.finish({"status": status, "hand_off": result.hand_off, "totals": result.totals,
                         "steps": result.steps, "proposals": len(result.proposals)})  # fmt: skip
        result.events = self.log.events
        self._result = result
        return result

    def _window(self) -> tuple[HandOff, str] | None:
        """The last read in this run that found the text asked about only outside the as-of date
        (a search's NO_MATCH_IN_FORCE, a fetch's WITHDRAWN_AS_OF or NOT_YET_EFFECTIVE), as a
        hand-off reason and the tool's words."""
        found = None
        for event in self.log.events:
            if event["type"] != "tool_results":
                continue
            for result in event["payload"]["results"]:
                if not result["is_error"]:
                    continue
                try:
                    error = json.loads(result["content"]).get("error")
                except (ValueError, AttributeError):
                    continue
                if isinstance(error, dict) and error.get("code") in OUT_OF_WINDOW:
                    found = OUT_OF_WINDOW[error["code"]], str(error.get("reason") or error["code"])
        return found

    def _hand_off(self, reason: HandOff, explanation: str) -> RunResult:
        return self._finish(HANDED_OFF, hand_off=str(reason), explanation=explanation)

    def _model(self) -> Response:
        # Every call offers every tool, even after the budget warning: a provider such as Groq
        # rejects a reply that calls a tool missing from the request (HTTP 400), and models do
        # call the tools they used earlier. _execute refuses the late read calls instead.
        request = Request(route="planner", system=self.task.system, tools=self.tools,
                          messages=tuple(self.messages))  # fmt: skip
        response = self.gateway.call(request)
        entry = self.gateway.ledger.entries[-1]
        self.steps += 1
        response = salvaged(response, self.steps)
        self.entries.append(entry)
        self.messages.append(response.message())
        self._append("model_call", {"step": self.steps, "response": response_json(response),
                                    "entry": asdict(entry)})  # fmt: skip
        return response

    def _step(self) -> RunResult | None:
        spent = self._spent()
        if spent is not None:
            if self.warned_at is not None and self.steps >= self.warned_at + LAST_CALLS:
                return self._hand_off(HandOff.BUDGET_EXHAUSTED, f"budget spent: {spent}")
            if self.warned_at is None:
                self.warned_at = self.steps
                self.messages.append(Message(role="system", text=BUDGET_SPENT))
                self._append("message", {"role": "system", "text": BUDGET_SPENT,
                                         "purpose": "budget", "at_step": self.steps,
                                         "spent": spent})  # fmt: skip
        try:
            response = self._model()
        except CassetteMiss:
            raise  # replay has no recording: a broken test, never hidden as a hand-off
        except QuotaExceeded as error:
            return self._hand_off(HandOff.PROVIDER_QUOTA, str(error))
        except ProviderError as error:
            return self._hand_off(HandOff.PROVIDER_ERROR, str(error))
        return self._act(response)

    def run(self) -> RunResult:
        self._replay()
        if self._result is not None:
            return self._result  # finished before: the same result, nothing run again
        if not self.log.events:
            self.log.save_run({"kind": self.task.kind, "input": self.task.spec(),
                               "status": RUNNING, "provider": self.gateway.label,
                               "prompt_hash": prompt_hash(self.task.system, self.tools),
                               })  # fmt: skip
            self._append("run_started", {"task": self.task.spec(), "provider": self.gateway.label,
                                         "budget": asdict(self.budget),
                                         "segment_tokens": self.segment_tokens})  # fmt: skip
        if self._outcome is not None:
            return self._finish(**self._outcome)  # its terminal call was logged, not finished
        if self._pending is not None:
            pending, self._pending = self._pending, None
            done = self._act(pending)  # its tools had not all been logged: act on it again
            if done is not None:
                return done
        while True:
            done = self._step()
            if done is not None:
                return done


def answer(
    gateway: Gateway, context: ReadContext, task: AsOfTask, budget: Budget | None = None
) -> RunResult:
    return Run(gateway, context, task, budget or Budget()).run()
