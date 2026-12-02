"""Cassettes: recorded model calls, keyed by a hash of the canonical request (DESIGN §12).

* ``passthrough``: call the provider; record nothing.
* ``record``: replay a recording when one exists; otherwise call the provider and save the reply.
  (To re-record, delete the recordings.)
* ``replay``: replay only. A missing recording is ``CassetteMiss``, so CI can never call a provider
  silently. This is ADR-016's "replay" mode: it needs no key and costs nothing.

A recording holds the provider's request body and reply body, never headers, so no key is ever
written. The key covers the provider, the model, the system prompt, the tools, every message and
every parameter: any change to a prompt or a tool schema shows up as misses.
"""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from pathlib import Path
from typing import Any

from inforce.llm.types import CassetteMiss, Json


class Mode(StrEnum):
    PASSTHROUGH = "passthrough"
    RECORD = "record"
    REPLAY = "replay"


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def request_hash(provider: str, body: Json) -> str:
    return hashlib.sha256(canonical({"provider": provider, "request": body}).encode()).hexdigest()


class Cassette:
    def __init__(self, directory: Path | None, mode: Mode) -> None:
        if mode is not Mode.PASSTHROUGH and directory is None:
            raise ValueError(f"cassette mode {mode} needs a directory")
        self.directory = directory
        self.mode = mode

    def _path(self, key: str) -> Path:
        assert self.directory is not None
        return self.directory / key[:2] / f"{key}.json"

    def lookup(self, key: str) -> tuple[Json, float] | None:
        """The recorded reply and how long the call took, or None when the provider must be
        called."""
        if self.mode is Mode.PASSTHROUGH:
            return None
        path = self._path(key)
        if path.exists():
            record = json.loads(path.read_text(encoding="utf-8"))
            return record["response"], float(record.get("seconds", 0.0))
        if self.mode is Mode.REPLAY:
            raise CassetteMiss(f"no recording for request {key[:12]} in {self.directory}")
        return None

    def save(self, key: str, provider: str, body: Json, response: Json, seconds: float) -> None:
        if self.mode is not Mode.RECORD:
            return
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"provider": provider, "request": body, "response": response, "seconds": seconds}
        path.write_text(json.dumps(record, indent=1, sort_keys=True, ensure_ascii=False) + "\n",
                        encoding="utf-8")  # fmt: skip
