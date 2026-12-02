"""One process of the SIGKILL test: run (or resume) the staging task on MongoDB, killing itself
with SIGKILL at a chosen checkpoint (nothing gets to clean up), or finishing and printing its
result.

Usage: python -m tests.agent.kill_probe <json: uri, database, run_id, cassettes, mode, kill_at>
"""

from __future__ import annotations

import json
import os
import signal
import sys
from pathlib import Path

from inforce.agent.loop import Budget, Run
from inforce.agent.runlog import RunLog
from inforce.llm.cassette import Mode
from inforce.llm.gateway import Gateway
from inforce.store import mongo
from tests import real_corpus
from tests.agent.durable_task import Offline, StagingTask, StatelessScript
from tests.llm.fakes import provider


def main(args: dict[str, object]) -> None:
    mode = Mode(str(args["mode"]))
    adapter = StatelessScript() if mode is Mode.RECORD else Offline()
    gateway = Gateway(provider(), {}, cassettes=Path(str(args["cassettes"])), mode=mode,
                      adapter=adapter)  # fmt: skip
    store = mongo.connect(str(args["uri"]), database=str(args["database"]))
    store.ensure_indexes()
    kill_at = int(str(args["kill_at"]))
    seen: list[str] = []

    def checkpoint(name: str) -> None:
        seen.append(name)
        if len(seen) == kill_at + 1:
            os.kill(os.getpid(), signal.SIGKILL)

    log = RunLog(store, str(args["run_id"]))
    result = Run(gateway, real_corpus.context(), StagingTask(), Budget(steps=10), log=log,
                 checkpoint=checkpoint).run()  # fmt: skip
    body = result.to_json()
    print(json.dumps({"result": body, "checkpoints": seen}, sort_keys=True))


if __name__ == "__main__":
    main(json.loads(sys.argv[1]))
