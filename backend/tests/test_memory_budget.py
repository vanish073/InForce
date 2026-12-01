"""The serving process with its indexes loaded stays under the memory budget (ADR-015).

The free container has 512 MB. The API with the query encoder, every derived clause, its vectors
and the indexes must fit with room to spare, at three times today's corpus.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

BUDGET_MB = 450
CLAUSES = 10_000  # today: about 3,500 derived clause versions


def test_serving_process_stays_under_the_memory_budget() -> None:
    backend = Path(__file__).resolve().parent.parent
    done = subprocess.run(
        [sys.executable, "-m", "tests.memory_probe", str(CLAUSES)],
        cwd=backend, capture_output=True, text=True, timeout=900, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr[-2000:]
    result = json.loads(done.stdout.strip().splitlines()[-1])
    assert result["hits"] > 0
    assert result["peak_mb"] < BUDGET_MB, result
