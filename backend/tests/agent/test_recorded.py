"""The agent with a real model, replayed from cassettes (DESIGN §12, ADR-016).

These runs were recorded once against a free-tier provider and are committed; CI replays them
with no key and no network (a missing recording fails the test, it never calls out). The corpus is
the fixture corpus (``tests/real_corpus``), so the tool results, and therefore the requests, are the
same on every machine. A boundary pair asks the same question on both sides of a rule's effective
date; where both halves answer, the answers must differ the way the law did. Each case pins what its
recording did, so a re-recording that changes an outcome shows up here and is pinned again, dated.

To re-record (after a prompt, tool or corpus change makes the recordings miss), with the
provider's key in the environment (``make agent-record`` reads it from ``.env``)::

    INFORCE_LLM_RECORD=1 INFORCE_LLM_PROVIDER=groq uv run pytest tests/agent/test_recorded.py

then point the ``replay`` provider in ``llm/providers.toml`` at that provider.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from functools import cache
from pathlib import Path

import pytest

from inforce.agent.loop import ANSWERED, HANDED_OFF, AsOfTask, Budget, Run
from inforce.eval.labels import norm
from inforce.llm import config as cfg
from inforce.llm.cassette import Mode
from inforce.llm.gateway import Gateway
from inforce.tools.read import ReadContext
from tests import real_corpus

CASSETTES = Path(__file__).parents[1] / "fixtures" / "cassettes"
RECORDING = os.environ.get("INFORCE_LLM_RECORD") == "1"
BUDGET = Budget(steps=10, cost_usd=0.50, wall_seconds=900)


@dataclass(frozen=True, slots=True)
class Case:
    id: str
    question: str
    as_of: date
    status: str
    cites: tuple[str, ...] = ()  # an answer must cite at least one of these
    says: str = ""  # and state this
    hand_offs: tuple[str, ...] = ()


EXISTING = (
    "By when must a company that already existed before January 1, 2024 file its initial "
    "beneficial ownership information report with FinCEN?"
)
CASES = (
    # Recorded 2026-12-22: it searched for § 1010.311, which the test corpus lacks, until it ran out
    # of calls (answered "25 percent" in the recording of 2026-12-03).
    Case(
        "cdd-ownership",
        "Under the customer due diligence rule, what ownership share makes someone a beneficial "
        "owner of a legal entity customer?",
        date(2024, 6, 3), HANDED_OFF, hand_offs=("BUDGET_EXHAUSTED",),
    ),
    Case("boi-existing-2024", EXISTING, date(2024, 6, 3), ANSWERED,
         ("31 CFR 1010.380(a)(1)(iii)",), "January 1, 2025"),
    # Recorded 2026-12-22: its answer, January 1, 2025 (the deadline before the 2025 rule), was
    # rejected, and it ran out of calls (answered "April 25, 2025" on 2026-12-03).
    Case("boi-existing-2025", EXISTING, date(2025, 6, 2), HANDED_OFF,
         hand_offs=("BUDGET_EXHAUSTED",)),
    Case("out-of-coverage", "What is the federal minimum wage for tipped employees?",
         date(2024, 6, 3), HANDED_OFF, hand_offs=("OUT_OF_COVERAGE", "INSUFFICIENT_EVIDENCE")),
)  # fmt: skip


def said(expected: str, answer: str) -> bool:
    return norm(expected).replace(",", "") in norm(answer).replace(",", "")


@cache
def context() -> ReadContext:
    return real_corpus.context()


@cache
def gateway() -> Gateway:
    """One gateway for all the cases, so the quota limiter sees every call."""
    providers = cfg.load()
    if RECORDING:
        chosen = cfg.select(providers)  # INFORCE_LLM_PROVIDER
        return Gateway(chosen, providers, cassettes=CASSETTES, mode=Mode.RECORD)
    return Gateway(providers["replay"], providers, cassettes=CASSETTES)


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_recorded_run(case: Case) -> None:
    gw = gateway()
    task = AsOfTask(case.question, case.as_of, case.as_of)
    result = Run(gw, context(), task, BUDGET).run()
    assert result.status == case.status, (result.hand_off, result.explanation)
    if case.status == ANSWERED:
        assert result.answer is not None
        assert {c.citation for c in result.citations} & set(case.cites), result.citations
        # models use odd spaces, and drop a date's comma ("January 1 2025")
        assert said(case.says, result.answer), result.answer
        for citation in result.citations:  # every citation is in force on as_of
            interval = citation.interval
            assert interval["valid_from"] <= case.as_of.isoformat()
            assert (
                interval["valid_until"] is None or case.as_of.isoformat() < interval["valid_until"]
            )
    else:
        assert result.hand_off in case.hand_offs
    # every call names its provider and model, and the run its cost
    assert result.calls
    assert all(c["provider"] == gw.provider.name and c["model_served"] for c in result.calls)
    assert result.totals["cost_usd"] >= 0.0
    if not RECORDING:
        assert {c["cassette"] for c in result.calls} == {"replayed"}
