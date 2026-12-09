"""A scripted provider for tests: real request bodies and real parsing (the OpenAI-compatible
wire format), with replies written by the test. Nothing reaches a network."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

from inforce.llm.config import Provider, Route
from inforce.llm.openai_compatible import OpenAICompatibleAdapter
from inforce.llm.quota import QuotaPolicy
from inforce.llm.types import Json, ProviderError

type Step = Callable[[Json], Json] | Json | Exception


def reply(
    *calls: tuple[str, dict[str, Any]],
    text: str = "",
    finish: str | None = None,
    model: str = "test-model",
    usage: tuple[int, int] = (1000, 100),
) -> Json:
    """One chat-completions reply with these tool calls."""
    message: Json = {"role": "assistant", "content": text or None}
    if calls:
        message["tool_calls"] = [
            {"id": f"call_{i}", "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}
            for i, (name, args) in enumerate(calls)
        ]  # fmt: skip
    return {
        "model": model,
        "choices": [{"message": message,
                     "finish_reason": finish or ("tool_calls" if calls else "stop")}],
        "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1]},
    }  # fmt: skip


def tool_outputs(body: Json) -> list[Json]:
    """The tool results in a request, oldest first, parsed."""
    return [json.loads(m["content"]) for m in body["messages"] if m["role"] == "tool"]


class ScriptedAdapter(OpenAICompatibleAdapter):
    """Answers each send with the next step: a reply, a function of the request body, or an
    exception to raise. Keeps every body it was sent."""

    def __init__(self, steps: Sequence[Step]) -> None:
        super().__init__("https://scripted.invalid/v1", "test-key")
        self.steps = list(steps)
        self.sent: list[Json] = []

    def send(self, body: Json) -> Json:
        self.sent.append(body)
        if not self.steps:
            raise ProviderError("the script has no more replies")
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        if callable(step):
            return step(body)
        return step


def provider(
    name: str = "scripted",
    *,
    model: str = "test-model",
    free_tier: bool = True,
    quota: QuotaPolicy | None = None,
) -> Provider:
    return Provider(
        name=name, kind="openai_compatible",
        routes={"planner": Route(model=model, max_tokens=1024),
                "small": Route(model=model, max_tokens=512)},
        base_url="https://scripted.invalid/v1", api_key_env=None, free_tier=free_tier,
        quota=quota,
    )  # fmt: skip
