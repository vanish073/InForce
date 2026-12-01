"""The ``anthropic`` adapter: the official Anthropic SDK (DESIGN §12, ADR-016).

* Adaptive thinking with an explicit effort per route (``claude-opus-5-5`` defaults to ``medium``).
* Strict tool schemas; ``tool_choice`` stays ``auto`` (forced tool choice is a 400 on Opus 5.5).
* A cache breakpoint on the frozen system prompt, and automatic caching of the growing history.
* Assistant turns are replayed with their own content blocks, unchanged, so thinking blocks stay
  valid; operator instructions mid-run are ``role: "system"`` messages, never edits.
* On routes that allow it, server-side refusal fallbacks (``fallbacks: "default"``): a declined
  request is re-run on a fallback model inside the same call. The reply then names the model that
  served it, and the ledger records that model (DESIGN §12, Models).
"""

from __future__ import annotations

from typing import Any

import anthropic

from inforce.llm.config import Route
from inforce.llm.types import (
    Json,
    Message,
    ProviderError,
    QuotaExceeded,
    Request,
    Response,
    StopReason,
    ToolCall,
    Usage,
)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
_STOPS = {
    "tool_use": StopReason.TOOL_USE,
    "end_turn": StopReason.END_TURN,
    "stop_sequence": StopReason.END_TURN,
    "max_tokens": StopReason.MAX_TOKENS,
    "refusal": StopReason.REFUSAL,
    "pause_turn": StopReason.PAUSE,
}


def _message(message: Message) -> Json:
    if message.role == "system":
        return {"role": "system", "content": message.text}
    if message.role == "assistant":
        if message.native is not None and message.native_provider == "anthropic":
            return {"role": "assistant", "content": message.native}
        blocks: list[Json] = [{"type": "text", "text": message.text}] if message.text else []
        blocks += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.input}
                   for c in message.tool_calls]  # fmt: skip
        return {"role": "assistant", "content": blocks}
    content: list[Json] = [
        {"type": "tool_result", "tool_use_id": r.tool_use_id, "content": r.content,
         "is_error": r.is_error}
        for r in message.tool_results
    ]  # fmt: skip
    if message.text:
        content.append({"type": "text", "text": message.text})
    return {"role": "user", "content": content}


class AnthropicAdapter:
    kind = "anthropic"

    def __init__(self, client: Any | None = None, *, api_key: str | None = None) -> None:
        self._client = client
        self._api_key = api_key

    @property
    def client(self) -> Any:
        if self._client is None:  # created on the first live call: replay needs no key
            if not self._api_key:
                raise ProviderError("anthropic: no API key is configured (ANTHROPIC_API_KEY)")
            self._client = anthropic.Anthropic(api_key=self._api_key)
        return self._client

    def body(self, request: Request, route: Route) -> Json:
        body: Json = {
            "model": route.model,
            "max_tokens": route.max_tokens,
            "system": [{"type": "text", "text": request.system,
                        "cache_control": {"type": "ephemeral"}}],
            "tools": [
                {"name": t.name, "description": t.description, "input_schema": t.input_schema,
                 "strict": True}
                for t in request.tools
            ],
            "messages": [_message(m) for m in request.messages],
            "thinking": {"type": "adaptive"},
            "cache_control": {"type": "ephemeral"},
        }  # fmt: skip
        if route.effort is not None:
            body["output_config"] = {"effort": route.effort}
        if route.fallbacks:
            body["betas"] = [FALLBACK_BETA]
            body["fallbacks"] = "default"
        return body

    def send(self, body: Json) -> Json:
        try:
            response = self.client.beta.messages.create(**body)
        except anthropic.RateLimitError as error:
            raise QuotaExceeded(f"anthropic: rate limited ({error.status_code})") from error
        except anthropic.APIStatusError as error:
            raise ProviderError(f"anthropic: HTTP {error.status_code}: {error.message}") from error
        except anthropic.APIConnectionError as error:
            raise ProviderError(f"anthropic: connection failed: {error}") from error
        result: Json = response.to_dict(mode="json")
        return result

    def parse(self, raw: Json, provider: str) -> Response:
        content: list[Json] = list(raw.get("content") or [])
        text = "".join(b.get("text", "") for b in content if b.get("type") == "text")
        calls = tuple(
            ToolCall(b["id"], b["name"], dict(b.get("input") or {}))
            for b in content
            if b.get("type") == "tool_use"
        )
        usage = raw.get("usage") or {}
        iterations = usage.get("iterations") or []
        fallback = any(b.get("type") == "fallback" for b in content) or any(
            (i or {}).get("type") == "fallback_message" for i in iterations
        )
        details = raw.get("stop_details") or {}
        return Response(
            text=text,
            tool_calls=calls,
            stop_reason=_STOPS.get(str(raw.get("stop_reason")), StopReason.END_TURN),
            usage=Usage(
                input_tokens=int(usage.get("input_tokens") or 0),
                output_tokens=int(usage.get("output_tokens") or 0),
                cache_read_tokens=int(usage.get("cache_read_input_tokens") or 0),
                cache_write_tokens=int(usage.get("cache_creation_input_tokens") or 0),
            ),
            provider=provider,
            model=str(raw.get("model") or ""),
            native=tuple(content),
            fallback=fallback,
            refusal_category=details.get("category") if details else None,
        )
