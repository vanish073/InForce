"""The durable run log (DESIGN §5, §12 decision 2; invariant I6).

Every step of a run is appended to ``run_events`` *before* the run acts on it: the model's reply
(all of it, as received), then the tool results. A crashed run is resumed by reading its events
back (``Run`` rebuilds the exact message history from them) and continuing.

* ``(run_id, seq)`` is unique and an append never changes an existing row, so re-appending an
  event is a no-op. An append that finds its seq already taken by another event means a second
  process is running the same run: ``RunLogConflict``.
* ``runs`` holds one row per run: its task, configuration, status and totals.
* Retention (ADR-015: the free database has 512 MB): ``prune`` deletes the oldest finished runs,
  with their events, beyond a count and a byte budget. ``Run`` calls it when a run finishes.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from inforce.llm.cassette import canonical
from inforce.store.base import MemoryStore, Store
from inforce.store.schema import PROPOSALS, RUN_EVENTS, RUNS

RUNNING = "running"


class RunLogConflict(RuntimeError):
    """The next event's seq is already taken: another process is running this run."""


@dataclass(frozen=True, slots=True)
class Retention:
    max_runs: int = 2000
    max_bytes: int = 64 * 1024 * 1024  # of run events: an eighth of the free database


def event_id(run_id: str, seq: int) -> str:
    return f"{run_id}/{seq:08d}"


class RunLog:
    def __init__(
        self,
        store: Store,
        run_id: str,
        *,
        retention: Retention | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self.run_id = run_id
        self.retention = retention
        self.clock = clock
        self._events = sorted(store.find(RUN_EVENTS, {"run_id": run_id}), key=lambda e: e["seq"])
        if [e["seq"] for e in self._events] != list(range(len(self._events))):
            raise RunLogConflict(f"run {run_id}: its events are not contiguous")
        self.bytes = sum(len(canonical(e)) for e in self._events)

    @classmethod
    def memory(cls, run_id: str = "run") -> RunLog:
        """A log in a throwaway in-memory store: a run that need not survive its process."""
        return cls(MemoryStore(), run_id)

    @property
    def events(self) -> list[dict[str, Any]]:
        return list(self._events)

    def append(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        seq = len(self._events)
        event = {"_id": event_id(self.run_id, seq), "run_id": self.run_id, "seq": seq,
                 "type": kind, "payload": payload, "ts": round(self.clock(), 3)}  # fmt: skip
        stats = self.store.append(RUN_EVENTS, [event])
        if stats.inserted != 1:
            raise RunLogConflict(f"run {self.run_id}: event {seq} was written by someone else")
        self._events.append(event)
        self.bytes += len(canonical(event))
        return event

    def save_run(self, fields: dict[str, Any]) -> None:
        self.store.upsert(RUNS, [{"_id": self.run_id, **fields, "log_bytes": self.bytes}])

    def proposals(self) -> list[dict[str, Any]]:
        return self.store.find(PROPOSALS, {"run_id": self.run_id})

    def finish(self, fields: dict[str, Any]) -> None:
        self.save_run({**fields, "finished_at": round(self.clock(), 3)})
        if self.retention is not None:
            prune(self.store, self.retention, keep=self.run_id)


def prune(store: Store, retention: Retention, *, keep: str | None = None) -> list[str]:
    """Delete the oldest finished runs (and their events) beyond the retention limits; never a
    running run, nor ``keep``. Proposals stay: they are a person's work queue, not a log."""
    finished = [r for r in store.find(RUNS, {}) if r.get("status") != RUNNING]
    finished.sort(key=lambda r: (r.get("finished_at") or 0.0, str(r["_id"])))
    total = sum(int(r.get("log_bytes") or 0) for r in store.find(RUNS, {}))
    count = len(finished)
    removed = []
    for run in finished:
        if count <= retention.max_runs and total <= retention.max_bytes:
            break
        if run["_id"] == keep:
            continue
        events = store.find(RUN_EVENTS, {"run_id": run["_id"]})
        store.delete_ids(RUN_EVENTS, [e["_id"] for e in events])
        store.delete_ids(RUNS, [run["_id"]])
        total -= int(run.get("log_bytes") or 0)
        count -= 1
        removed.append(str(run["_id"]))
    return removed
