"""Shift 10's done-when: a run killed with SIGKILL at a random step resumes to the same outcome,
with no duplicate proposals (DESIGN §12, decision 2).

Each case is two processes on a real MongoDB: the first is killed with SIGKILL at one checkpoint
(nothing in it gets to clean up or flush), the second resumes from the database. The resumed
process replays its model calls from the reference run's cassettes and fails if any call misses,
so its rebuilt history is byte-exact. Every checkpoint of the run is a case: after each model
reply is logged, after each tool call runs (including the window between staging an edge and
logging it), and after each step's results are logged.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

from inforce.store import mongo
from inforce.store.schema import PROPOSALS, RUN_EVENTS, RUNS
from tests.conftest import MONGO_ENV

BACKEND = Path(__file__).resolve().parents[2]


def probe(**args: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "tests.agent.kill_probe", json.dumps(args)],
        cwd=BACKEND, capture_output=True, text=True, timeout=600, check=False,
    )  # fmt: skip


def outcome(done: subprocess.CompletedProcess[str]) -> tuple[dict[str, Any], list[str]]:
    assert done.returncode == 0, done.stderr[-3000:]
    body = json.loads(done.stdout.strip().splitlines()[-1])
    result = body["result"]
    result["provider"] = result["provider"].split(" (")[0]
    result["calls"] = [{k: v for k, v in c.items() if k != "cassette"} for c in result["calls"]]
    result["totals"] = {k: v for k, v in result["totals"].items() if k != "spent_usd"}
    return result, body["checkpoints"]


def test_sigkill_at_every_checkpoint_resumes_to_the_same_outcome(tmp_path: Path) -> None:
    uri = os.environ.get(MONGO_ENV)
    if not uri:
        pytest.skip(f"set {MONGO_ENV} to run the MongoDB tests (CI does)")
    prefix = f"inforce_kill_{uuid.uuid4().hex[:8]}"
    cassettes = tmp_path / "cassettes"
    common = {"uri": uri, "run_id": "r", "cassettes": str(cassettes)}
    databases = [f"{prefix}_ref"]
    try:
        expected, checkpoints = outcome(probe(**common, database=databases[0], mode="record",
                                              kill_at=-1))  # fmt: skip
        assert expected["status"] == "answered"
        assert len(expected["proposals"]) == 3
        assert len(checkpoints) >= 15
        for kill_at, name in enumerate(checkpoints):
            database = f"{prefix}_{kill_at}"
            databases.append(database)
            killed = probe(**common, database=database, mode="replay", kill_at=kill_at)
            assert killed.returncode == -signal.SIGKILL, (name, killed.stderr[-2000:])
            resumed, _ = outcome(probe(**common, database=database, mode="replay", kill_at=-1))
            assert resumed == expected, name
            store = mongo.connect(uri, database=database)
            try:
                assert len(store.find(PROPOSALS, {"run_id": "r"})) == 3, name  # none twice
                seqs = sorted(e["seq"] for e in store.find(RUN_EVENTS, {"run_id": "r"}))
                assert seqs == list(range(len(seqs))), name
                assert store.get(RUNS, "r")["status"] == "answered"  # type: ignore[index]
            finally:
                store.client.close()
    finally:
        client = mongo.connect(uri).client
        for database in databases:
            client.drop_database(database)
        client.close()
