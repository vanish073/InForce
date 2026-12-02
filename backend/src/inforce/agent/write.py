"""Write tools (DESIGN §11.2): they only stage proposals for a person to decide (invariant I3).

``stage_edge`` writes one row to ``proposals`` with ``status: proposed``. Nothing here can approve,
publish or change the validity graph: an edge reaches the derivation only when a reviewer
approves it (Shift 12). The row's id is its idempotency key, ``h(run_id, step, tool, payload)``,
so a step re-run after a crash (DESIGN §12, durable runs) stages nothing twice.

Only a task whose tool set includes a write tool can call it; the loop refuses any other tool
before it runs (the as-of task has none).
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from inforce.domain.model import EdgeType
from inforce.llm.cassette import canonical
from inforce.llm.types import ToolSpec
from inforce.store.base import Store
from inforce.store.schema import PROPOSALS

STAGE_EDGE = "stage_edge"
PROPOSED = "proposed"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EvidenceInput(_Model):
    clause_id: str
    quote: str


class StageEdgeInput(_Model):
    type: EdgeType
    src: str  # the instruction: "fr:2025-05199#supplementary/regtext-2/amdpar-4"
    dst: str  # the target: "ecfr:31/1010.380#a/1/iv"
    effective_on: date
    evidence: EvidenceInput


STAGE_EDGE_TOOL = ToolSpec(
    STAGE_EDGE,
    "Stage a proposed edge of the validity graph for a person to review: what a rule does to a "
    "clause, and from when. It changes nothing until a reviewer approves it. The evidence is a "
    "clause you read in this run, with a quote copied exactly from its text.",
    {
        "type": "object",
        "properties": {
            "type": {"type": "string", "enum": [str(t) for t in EdgeType]},
            "src": {"type": "string", "description": "The instruction, as a document reference."},
            "dst": {"type": "string", "description": "The clause or section it acts on."},
            "effective_on": {"type": "string", "format": "date"},
            "evidence": {
                "type": "object",
                "properties": {"clause_id": {"type": "string"}, "quote": {"type": "string"}},
                "required": ["clause_id", "quote"],
                "additionalProperties": False,
            },
        },
        "required": ["type", "src", "dst", "effective_on", "evidence"],
        "additionalProperties": False,
    },
)
WRITE_TOOLS = (STAGE_EDGE_TOOL,)
WRITE_NAMES = frozenset(t.name for t in WRITE_TOOLS)


def idempotency_key(run_id: str, step: int, tool: str, payload: dict[str, Any]) -> str:
    body = canonical({"run_id": run_id, "step": step, "tool": tool, "payload": payload})
    return "prop_" + hashlib.sha256(body.encode()).hexdigest()[:32]


def stage_edge(
    store: Store,
    run_id: str,
    step: int,
    payload: dict[str, Any],
    check_quote: Callable[[str, str], str | None],
) -> dict[str, Any]:
    """Stage one edge; the envelope the model sees. ``check_quote(clause_id, quote)`` returns the
    reason the evidence fails, or None (the same check as an answer's citations)."""
    try:
        edge = StageEdgeInput.model_validate(payload)
    except ValidationError as invalid:
        first = invalid.errors()[0]
        field = ".".join(str(p) for p in first["loc"]) or None
        return {
            "tool": STAGE_EDGE,
            "error": {"code": "INVALID_ARGUMENT", "reason": first["msg"], "field": field},
        }
    problem = check_quote(edge.evidence.clause_id, edge.evidence.quote)
    if problem is not None:
        return {
            "tool": STAGE_EDGE,
            "error": {"code": "INVALID_ARGUMENT", "reason": problem, "field": "evidence"},
        }
    normalised = edge.model_dump(mode="json")
    key = idempotency_key(run_id, step, STAGE_EDGE, normalised)
    store.append(PROPOSALS, [{
        "_id": key, "idempotency_key": key, "run_id": run_id, "step": step, "kind": "edge",
        "payload": normalised, "status": PROPOSED,
    }])  # fmt: skip
    return {"tool": STAGE_EDGE, "data": {"proposal_id": key, "status": PROPOSED}}
