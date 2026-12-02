"""A task with a write tool and a stateless scripted model, for the durability tests.

The model's reply depends only on the request (how many replies the history already holds, and
what the tools returned), so a resumed process, which has no memory of the script, gets exactly
the replies an uninterrupted run got. Its run reads two clauses, stages three edges over two steps
(two of them in parallel with a read) and answers.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from typing import Any

from inforce.agent.tools import READ_TOOLS, TERMINAL_TOOLS
from inforce.agent.write import STAGE_EDGE_TOOL
from inforce.llm.types import Json, ProviderError, ToolSpec
from tests.llm.fakes import ScriptedAdapter, reply

AS_OF = "2024-06-03"
CDD_D1 = "31 CFR 1010.230(d)(1)"
QUOTE = "owns 25 percent or more of the equity interests"


@dataclass(frozen=True, slots=True)
class StagingTask:
    """Not a product task (change runs are Shift 12): the smallest task that writes."""

    question: str = "Stage the edges this test asks for, then answer."
    known_at: date = date(2024, 6, 3)

    @property
    def kind(self) -> str:
        return "test_staging"

    @property
    def system(self) -> str:
        return "A test task: stage the requested edges and answer."

    @property
    def tools(self) -> tuple[ToolSpec, ...]:
        return (*READ_TOOLS, STAGE_EDGE_TOOL, *TERMINAL_TOOLS)

    def render(self) -> str:
        return self.question

    def spec(self) -> dict[str, Any]:
        return {"kind": self.kind, "question": self.question, "known_at": self.known_at.isoformat()}


def _clause_id(body: Json) -> str:
    for message in body["messages"]:
        if message["role"] == "tool":
            data = json.loads(message["content"]).get("data") or {}
            if data.get("citation") == CDD_D1 and "text" in data:
                return str(data["clause_id"])
    raise AssertionError("the script expects § 1010.230(d)(1) to have been fetched")


def _edge(clause_id: str, dst: str, effective_on: str) -> dict[str, Any]:
    return {
        "type": "amends_substitute",
        "src": "fr:2016-10567#regtext-1",
        "dst": dst,
        "effective_on": effective_on,
        "evidence": {"clause_id": clause_id, "quote": QUOTE},
    }


def script(body: Json) -> Json:
    turn = sum(1 for m in body["messages"] if m["role"] == "assistant")
    if turn == 0:
        return reply(
            ("search", {"query": "beneficial owner 25 percent equity interests", "as_of": AS_OF}),
            ("fetch_clause", {"doc_ref": "31 CFR 1010.230", "path": "(d)(1)", "as_of": AS_OF}),
        )
    clause = _clause_id(body)
    if turn == 1:
        return reply(
            ("stage_edge", _edge(clause, "ecfr:31/1010.230#d/1", "2018-05-11")),
            ("stage_edge", _edge(clause, "ecfr:31/1010.230#d/2", "2018-05-11")),
            ("outline", {"doc_ref": "31 CFR 1010.230", "as_of": AS_OF, "depth": 1}),
        )
    if turn == 2:
        return reply(("stage_edge", _edge(clause, "ecfr:31/1010.230#e/1", "2018-05-11")))
    if turn == 3:
        return reply(("submit_answer", {
            "answer": "Each individual who owns 25 percent or more of the equity interests.",
            "citations": [{"clause_id": clause, "quote": QUOTE}]}))  # fmt: skip
    raise ProviderError(f"the script has no turn {turn}")


class StatelessScript(ScriptedAdapter):
    def __init__(self) -> None:
        super().__init__([])

    def send(self, body: Json) -> Json:
        self.sent.append(body)
        return script(body)


class Offline(ScriptedAdapter):
    """Replay only: any call reaching the provider is a failed test."""

    def __init__(self) -> None:
        super().__init__([])

    def send(self, body: Json) -> Json:
        raise AssertionError("a resumed run called the model: its history was not byte-exact")
