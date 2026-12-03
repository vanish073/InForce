"""``inforce ask``: one as-of question, answered by the agent and checked by the verifier, with
its run logged in the store so a killed run resumes (DESIGN §12, §13).

``ask`` starts a run under a new id, or resumes one: the task is read back from the run's own
record, so a resume needs only the id. Each run's id is printed first, before any model call, so
a run killed at any moment can be found again.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import date

from inforce.agent.loop import AsOfTask, Budget, Run, RunResult
from inforce.agent.runlog import Retention, RunLog
from inforce.llm.gateway import Gateway
from inforce.store.base import Store
from inforce.store.schema import RUNS
from inforce.tools.read import ReadContext
from inforce.verify.verifier import Verifier


class UnknownRun(LookupError):
    pass


@dataclass(frozen=True, slots=True)
class Question:
    text: str
    as_of: date
    known_at: date


def new_run_id() -> str:
    return "ask-" + secrets.token_hex(6)


def stored_question(store: Store, run_id: str) -> Question:
    """The question a logged run was asked (for ``--resume``)."""
    row = store.get(RUNS, run_id)
    if row is None or (row.get("input") or {}).get("kind") != "ask":
        raise UnknownRun(f"no ask run {run_id!r} in this database")
    spec = row["input"]
    return Question(spec["question"], date.fromisoformat(spec["as_of"]),
                    date.fromisoformat(spec["known_at"]))  # fmt: skip


def ask(
    store: Store,
    gateway: Gateway,
    context: ReadContext,
    question: Question,
    run_id: str,
    *,
    verify: bool = True,
    budget: Budget | None = None,
    retention: Retention | None = None,
) -> RunResult:
    task = AsOfTask(question.text, question.as_of, question.known_at)
    log = RunLog(store, run_id, retention=retention)
    run = Run(gateway, context, task, budget or Budget(), log=log,
              verifier=Verifier(gateway) if verify else None)  # fmt: skip
    return run.run()


def render(result: RunResult) -> str:
    """The answer as a person reads it: the claims, what they cite, and how it was checked."""
    lines: list[str] = []
    if result.answer is not None:
        lines += [result.answer, ""]
        for c in result.citations:
            until = c.interval.get("valid_until") or "further notice"
            lines.append(f"  {c.citation} (in force {c.interval['valid_from']} to {until})")
            lines.append(f'    "{c.quote}"')
    else:
        lines.append(f"Handed off: {result.hand_off}. {result.explanation}")
    if result.verification is not None:
        verdict = "passed" if result.verification["ok"] else "failed"
        labels = ", ".join(c["label"] for c in result.verification["claims"])
        lines += ["", f"Verifier: {verdict} ({labels}); answers sent back: {result.rejections}"]
    totals = result.totals
    lines.append(
        f"Run {result.run_id}: {result.steps} model steps, {result.tool_calls} tool calls, "
        f"${totals.get('cost_usd', 0):.4f}, {', '.join(totals.get('models', []))}"
    )
    return "\n".join(lines)
