"""The ``openai_compatible`` adapter: one adapter for every provider that speaks the OpenAI
chat-completions format with tool calls (Groq, Google Gemini, OpenRouter, Mistral, Cloudflare
Workers AI, NVIDIA NIM), chosen by base URL (ADR-016).

Features degrade explicitly: no thinking blocks (an assistant turn is rebuilt from its neutral
text and tool calls), caching only where the provider does it on its own (``cached_tokens`` is
read when reported), no strict schemas (tool inputs are validated by the tools, which answer
``INVALID_ARGUMENT``), and a ``content_filter`` stop is a refusal. A 429 is retried when the
provider asks for a short wait, and is otherwise a quota hand-off. A generation the provider
cannot parse into a tool call is resampled, and after the last try becomes a plain-text reply.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable

import httpx

from inforce.llm.config import Route
from inforce.llm.types import (
    Json,
    ProviderError,
    QuotaExceeded,
    Request,
    Response,
    StopReason,
    ToolCall,
    Usage,
)

RETRIES = 2  # 5xx, connection failures, an unparsable generation, and a short 429 wait
_STOPS = {
    "tool_calls": StopReason.TOOL_USE,
    "function_call": StopReason.TOOL_USE,
    "stop": StopReason.END_TURN,
    "length": StopReason.MAX_TOKENS,
    "content_filter": StopReason.REFUSAL,
}


def _extras(native: list[Json] | None) -> dict[str, Json]:
    """A provider's own fields on its tool calls, by call id, to send back unchanged: Gemini's
    ``extra_content`` carries the thought signature it requires on the next request."""
    extras: dict[str, Json] = {}
    for item in native or []:
        for call in item.get("tool_calls") or []:
            if isinstance(call, dict) and "extra_content" in call:
                extras[str(call.get("id"))] = {"extra_content": call["extra_content"]}
    return extras


def _messages(request: Request) -> list[Json]:
    out: list[Json] = [{"role": "system", "content": request.system}]
    for message in request.messages:
        if message.role == "system":
            out.append({"role": "system", "content": message.text})
        elif message.role == "assistant":
            turn: Json = {"role": "assistant", "content": message.text or None}
            if message.tool_calls:
                extras = _extras(message.native)
                turn["tool_calls"] = [
                    {"id": c.id, "type": "function",
                     "function": {"name": c.name, "arguments": json.dumps(c.input, sort_keys=True)},
                     **extras.get(c.id, {})}
                    for c in message.tool_calls
                ]  # fmt: skip
            out.append(turn)
        else:
            out += [{"role": "tool", "tool_call_id": r.tool_use_id, "content": r.content}
                    for r in message.tool_results]  # fmt: skip
            if message.text:
                out.append({"role": "user", "content": message.text})
    return out


def _retry_after(value: str | None) -> float | None:
    """Seconds from a Retry-After header given in seconds; None when absent or a date."""
    try:
        return max(0.0, float(value)) if value is not None else None
    except ValueError:
        return None


def _retry_delay(response: httpx.Response) -> float | None:
    """Gemini's wait, given in the body (``RetryInfo.retryDelay``, "23s") instead of a header."""
    try:
        body = response.json()
    except ValueError:
        return None
    for item in body if isinstance(body, list) else [body]:
        error = item.get("error") if isinstance(item, dict) else None
        for detail in (error or {}).get("details") or [] if isinstance(error, dict) else []:
            delay = detail.get("retryDelay") if isinstance(detail, dict) else None
            if isinstance(delay, str) and delay.endswith("s"):
                return _retry_after(delay[:-1])
    return None


# Groq's codes for a generation it could not parse into a message or tool call.
SLIP_CODES = frozenset({"output_parse_failed", "tool_use_failed"})


def _model_slip(response: httpx.Response) -> bool:
    try:
        body = response.json()
    except ValueError:
        return False
    # Gemini sends a list of error objects; Groq and most others send one object.
    for item in body if isinstance(body, list) else [body]:
        error = item.get("error") if isinstance(item, dict) else None
        if isinstance(error, dict) and error.get("code") in SLIP_CODES:
            return True
    return False


def _slipped(body: Json, response: httpx.Response) -> Json:
    """A reply that slipped on every sample, as a plain-text reply the agent can answer (with a
    nudge) and a cassette can keep: an error here would stop a batch on the same request every
    time it resumed."""
    return {
        "model": body.get("model"),
        "choices": [{
            "index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": (
                "(The provider rejected this reply: it was not a valid call to one of the tools "
                f"offered. {response.text[:300]})")},
        }],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0},
    }  # fmt: skip


class OpenAICompatibleAdapter:
    kind = "openai_compatible"

    def __init__(
        self,
        base_url: str,
        api_key: str | None,
        *,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = 120.0,
        max_retry_wait: float = 65.0,  # a per-minute window always clears within a minute
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._http = http
        self._sleep = sleep
        self._timeout = timeout
        self._max_retry_wait = max_retry_wait

    def body(self, request: Request, route: Route) -> Json:
        # effort and fallbacks are not part of this format (the config rejects them here)
        return {
            "model": route.model,
            "max_tokens": route.max_tokens,
            "messages": _messages(request),
            "tools": [
                {"type": "function",
                 "function": {"name": t.name, "description": t.description,
                              "parameters": t.input_schema}}
                for t in request.tools
            ],
            "tool_choice": "auto",
        }  # fmt: skip

    def send(self, body: Json) -> Json:
        if not self._api_key:
            raise ProviderError("openai_compatible: no API key is configured")
        if self._http is not None:
            return self._post(self._http, body)
        with httpx.Client(timeout=self._timeout) as http:  # closed after every call
            return self._post(http, body)

    def _post(self, http: httpx.Client, body: Json) -> Json:
        headers = {"Authorization": f"Bearer {self._api_key}"}
        url = f"{self.base_url}/chat/completions"
        for attempt in range(RETRIES + 1):
            try:
                response = http.post(url, json=body, headers=headers)
            except httpx.HTTPError as error:
                if attempt == RETRIES:
                    raise ProviderError(f"openai_compatible: connection failed: {error}") from error
                self._sleep(2.0 * (attempt + 1))
                continue
            if response.status_code == 413:  # larger than the provider allows one request
                raise QuotaExceeded(f"openai_compatible: request too large for {self.base_url}")
            if response.status_code == 429:
                wait = _retry_after(response.headers.get("retry-after"))
                if wait is None:
                    wait = _retry_delay(response)
                if wait is None or wait > self._max_retry_wait or attempt == RETRIES:
                    raise QuotaExceeded(
                        f"openai_compatible: rate limited by {self.base_url}: {response.text[:300]}"
                    )
                self._sleep(wait)
                continue
            if response.status_code >= 500 and attempt < RETRIES:
                self._sleep(2.0 * (attempt + 1))
                continue
            if response.status_code == 400 and _model_slip(response):
                if attempt < RETRIES:
                    continue  # not a valid tool call: a new sample usually is
                return _slipped(body, response)
            if response.status_code >= 400:
                raise ProviderError(
                    f"openai_compatible: HTTP {response.status_code}: {response.text[:300]}"
                )
            result: Json = response.json()
            return result
        raise ProviderError("openai_compatible: no response")  # pragma: no cover

    def parse(self, raw: Json, provider: str) -> Response:
        choices = raw.get("choices") or []
        if not choices:
            raise ProviderError(f"{provider}: a reply without choices")
        choice = choices[0]
        message = choice.get("message") or {}
        calls = []
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            try:
                arguments = json.loads(function.get("arguments") or "{}")
            except json.JSONDecodeError:
                arguments = {"__unparsable_arguments__": function.get("arguments")}
            if not isinstance(arguments, dict):
                arguments = {"__unparsable_arguments__": function.get("arguments")}
            calls.append(ToolCall(str(call.get("id")), str(function.get("name")), arguments))
        stop = _STOPS.get(str(choice.get("finish_reason")), StopReason.END_TURN)
        if calls and stop is StopReason.END_TURN:
            stop = StopReason.TOOL_USE  # some providers report "stop" with tool calls
        usage = raw.get("usage") or {}
        cached = ((usage.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0
        return Response(
            text=str(message.get("content") or ""),
            tool_calls=tuple(calls),
            stop_reason=stop,
            usage=Usage(
                input_tokens=int(usage.get("prompt_tokens") or 0) - int(cached),
                output_tokens=int(usage.get("completion_tokens") or 0),
                cache_read_tokens=int(cached),
            ),
            provider=provider,
            model=str(raw.get("model") or ""),
            native=(message,),
        )
