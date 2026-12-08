"""The model layer (DESIGN §12, ADR-016): configuration, quota, cassettes, ledger, adapters."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anthropic
import httpx
import httpx2
import pytest

from inforce.llm import config as cfg
from inforce.llm.anthropic_adapter import FALLBACK_BETA, AnthropicAdapter
from inforce.llm.cassette import Mode, request_hash
from inforce.llm.gateway import Gateway
from inforce.llm.ledger import PRICES, Price, price_for
from inforce.llm.openai_compatible import OpenAICompatibleAdapter
from inforce.llm.quota import Limiter, QuotaPolicy
from inforce.llm.types import (
    CassetteMiss,
    Message,
    ProviderError,
    QuotaExceeded,
    Request,
    StopReason,
    ToolCall,
    ToolResult,
    ToolSpec,
    Usage,
)
from tests.llm.fakes import ScriptedAdapter, provider, reply

TOOL = ToolSpec(
    "search",
    "Search.",
    {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"],
     "additionalProperties": False},
)  # fmt: skip


def request(*messages: Message, route: str = "planner") -> Request:
    return Request(route=route, system="Frozen system prompt.", tools=(TOOL,),
                   messages=messages or (Message(role="user", text="Question?"),))  # fmt: skip


# -- configuration ------------------------------------------------------------------------------


def test_the_shipped_config_loads_and_defaults_to_replay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(cfg.PROVIDER_ENV, raising=False)
    monkeypatch.delenv(cfg.CONFIG_ENV, raising=False)
    providers = cfg.load()
    assert cfg.select(providers).name == "replay"
    assert {"anthropic", "groq", "gemini", "openrouter", "mistral", "cloudflare", "nvidia"} <= set(
        providers
    )
    planner = providers["anthropic"].route("planner")
    assert (planner.model, planner.effort, planner.fallbacks) == ("claude-opus-5-5", "medium", True)
    small = providers["anthropic"].route("small")
    assert (small.model, small.fallbacks) == ("claude-haiku-5-5", False)  # no Haiku fallback
    assert providers["groq"].free_tier
    assert providers["groq"].quota is not None
    monkeypatch.setenv(cfg.PROVIDER_ENV, "groq")
    assert cfg.select(providers).name == "groq"


def test_every_paid_route_in_the_shipped_config_has_a_price() -> None:
    for p in cfg.load().values():
        for route in p.routes.values():
            if route.model and not p.free_tier:
                price_for(p.name, route.model, free_tier=False)


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "providers.toml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('[providers.x]\nkind = "nope"\n', "kind must be one of"),
        ('[providers.x]\nkind = "openai_compatible"\n', "needs base_url"),
        ('[providers.x]\nkind = "replay"\n', "names the provider it replays"),
        ('[providers.x]\nkind = "replay"\nof = "y"\n', "replays unknown"),
        (
            '[providers.x]\nkind = "openai_compatible"\nbase_url = "https://a.invalid"\n'
            '[providers.x.routes.planner]\nmodel = "m"\neffort = "high"\n',
            "Anthropic-only",
        ),
        (
            '[providers.x]\nkind = "anthropic"\n[providers.x.routes.planner]\nmodel = "m"\n'
            'effort = "extreme"\n',
            "effort must be one of",
        ),
        (
            '[providers.x]\nkind = "anthropic"\n[providers.x.routes.planner]\nmodel = "m"\n'
            "temperature = 0\n",
            "unknown settings",
        ),
    ],
)
def test_configuration_mistakes_are_reported_before_any_call(
    tmp_path: Path, text: str, message: str
) -> None:
    with pytest.raises(cfg.ConfigError, match=message):
        cfg.load(_write(tmp_path, text))


def test_a_key_is_read_from_the_environment_or_one_line_of_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text(
        "MONGODB_URI=mongodb://h/?a=1&b=2\nexport GROQ_API_KEY='from-file'\nEMPTY_KEY=\n",
        encoding="utf-8",
    )
    inner = tmp_path / "backend"
    inner.mkdir()
    assert cfg.dotenv_value("GROQ_API_KEY", inner) == "from-file"  # a parent's .env
    assert cfg.dotenv_value("EMPTY_KEY", inner) is None
    assert cfg.dotenv_value("NOT_THERE", inner) is None
    monkeypatch.chdir(inner)
    groq = cfg.load()["groq"]
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert groq.api_key() == "from-file"
    monkeypatch.setenv("GROQ_API_KEY", "from-env")
    assert groq.api_key() == "from-env"


def test_unknown_provider_and_route_are_errors() -> None:
    providers = cfg.load()
    with pytest.raises(cfg.ConfigError, match="no provider"):
        cfg.select(providers, "nobody")
    with pytest.raises(cfg.ConfigError, match="no route"):
        providers["groq"].route("judge")


def test_a_paid_model_without_a_price_is_refused_at_construction() -> None:
    paid = provider(name="anthropic", model="model-without-a-price", free_tier=False)
    with pytest.raises(cfg.ConfigError, match="no price"):
        Gateway(paid, {}, adapter=ScriptedAdapter([]))


def test_a_route_without_a_model_is_an_error_when_used() -> None:
    providers = cfg.load()
    gateway = Gateway(providers["openrouter"], providers, adapter=ScriptedAdapter([]))
    with pytest.raises(cfg.ConfigError, match="has no model"):
        gateway.call(request())


# -- quota --------------------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def test_per_minute_limits_wait_and_per_day_limits_refuse() -> None:
    clock = Clock()
    limiter = Limiter(QuotaPolicy(requests_per_minute=2, requests_per_day=3), clock, clock.sleep)
    limiter.acquire(10)
    clock.now += 10
    limiter.acquire(10)
    limiter.acquire(10)  # the third in a minute waits for the first to leave the window
    assert clock.slept == [pytest.approx(50.0)]
    with pytest.raises(QuotaExceeded, match="3 requests per day"):
        limiter.acquire(10)


def test_token_limits_wait_refuse_and_settle_to_real_counts() -> None:
    clock = Clock()
    limiter = Limiter(QuotaPolicy(tokens_per_minute=1000, max_wait=10), clock, clock.sleep)
    with pytest.raises(QuotaExceeded, match="exceeds 1000 per minute"):
        limiter.acquire(1500)
    handle = limiter.acquire(600)
    limiter.settle(handle, 900)  # the provider counted more than the estimate
    clock.now += 40
    with pytest.raises(QuotaExceeded, match="would wait 20 s"):
        limiter.acquire(200)  # 900 + 200 > 1000, and the window frees only in 20 s
    assert clock.slept == []


def test_token_wait_within_max_wait_sleeps() -> None:
    clock = Clock()
    limiter = Limiter(QuotaPolicy(tokens_per_minute=1000, max_wait=30), clock, clock.sleep)
    limiter.acquire(900)
    clock.now += 45
    limiter.acquire(200)
    assert clock.slept == [pytest.approx(15.0)]


def test_estimates_are_calibrated_from_real_counts() -> None:
    clock = Clock()
    limiter = Limiter(QuotaPolicy(tokens_per_minute=1000), clock, clock.sleep)
    assert limiter.calibrated(800) == 800  # nothing settled yet
    limiter.settle(limiter.acquire(400), 200)  # the provider counted half the estimate
    limiter.settle(limiter.acquire(400), 200)
    assert limiter.calibrated(800) == 400
    clock.now += 61
    limiter.acquire(1500)  # 750 after calibration: within the limit, not refused


def test_a_reply_allowance_is_reserved_then_settled() -> None:
    clock = Clock()
    limiter = Limiter(QuotaPolicy(tokens_per_minute=8000, max_wait=10), clock, clock.sleep)
    handle = limiter.acquire(5000, reserve=2048)  # 7048 reserved, as the provider counts it
    with pytest.raises(QuotaExceeded, match="would wait"):
        limiter.acquire(1500, reserve=2048)  # 7048 + 3548 > 8000 until the minute passes
    limiter.settle(handle, 5300, prompt=5100)  # the real count: prompt 5100, reply 200
    assert limiter.calibrated(5000) == 5100  # only the prompt calibrates the estimate
    limiter.acquire(500, reserve=2048)  # 5300 + 2558 <= 8000: room once settled


def test_old_calls_are_pruned() -> None:
    clock = Clock()
    limiter = Limiter(QuotaPolicy(requests_per_day=2), clock, clock.sleep)
    limiter.acquire(1)
    limiter.acquire(1)
    clock.now += 86_400
    limiter.acquire(1)
    assert len(limiter._calls) == 1


def test_a_quota_hit_never_reaches_the_provider() -> None:
    adapter = ScriptedAdapter([reply(text="hi"), reply(text="again")])
    quota = QuotaPolicy(requests_per_day=1)
    gateway = Gateway(provider(quota=quota), {}, adapter=adapter)
    gateway.call(request())
    with pytest.raises(QuotaExceeded):
        gateway.call(request())
    assert len(adapter.sent) == 1


def test_a_failed_call_returns_its_reservation() -> None:
    # Groq rejected a reply calling a tool missing from the request (HTTP 400): each failure kept
    # its 2048-token reply reservation, until failures alone filled the day's 200K tokens.
    adapter = ScriptedAdapter([ProviderError("HTTP 400"), ProviderError("HTTP 400"),
                               reply(text="hi")])  # fmt: skip
    quota = QuotaPolicy(tokens_per_day=3000)
    gateway = Gateway(provider(quota=quota), {}, adapter=adapter)
    for _ in range(2):
        with pytest.raises(ProviderError):
            gateway.call(request())
    gateway.call(request())  # not refused: the two failures hold no tokens
    assert len(adapter.sent) == 3


# -- cassettes ----------------------------------------------------------------------------------


def test_record_then_replay_is_identical_and_offline(tmp_path: Path) -> None:
    adapter = ScriptedAdapter([reply(("search", {"query": "ctr"}), usage=(1200, 80))])
    recorder = Gateway(provider(), {}, cassettes=tmp_path, mode=Mode.RECORD, adapter=adapter)
    first = recorder.call(request())
    files = list((tmp_path / "scripted").rglob("*.json"))
    assert len(files) == 1
    saved = json.loads(files[0].read_text(encoding="utf-8"))
    assert set(saved) == {"provider", "request", "response", "seconds"}  # no headers, so no key
    assert "test-key" not in files[0].read_text(encoding="utf-8")

    offline = ScriptedAdapter([])  # would raise if called
    player = Gateway(provider(), {}, cassettes=tmp_path, mode=Mode.REPLAY, adapter=offline)
    second = player.call(request())
    assert second == first
    assert offline.sent == []
    assert player.ledger.entries[0].cassette == "replayed"
    assert player.ledger.cost_usd == recorder.ledger.cost_usd
    assert player.ledger.spent_usd == 0
    assert (
        player.ledger.entries[0].seconds == recorder.ledger.entries[0].seconds
    )  # timed as recorded
    assert saved["seconds"] == recorder.ledger.entries[0].seconds


def test_a_replay_miss_is_an_error_never_a_call(tmp_path: Path) -> None:
    offline = ScriptedAdapter([reply(text="should not be used")])
    player = Gateway(provider(), {}, cassettes=tmp_path, mode=Mode.REPLAY, adapter=offline)
    with pytest.raises(CassetteMiss):
        player.call(request())
    assert offline.sent == []


def test_any_change_to_the_request_changes_the_key() -> None:
    gateway = Gateway(provider(), {}, adapter=ScriptedAdapter([]))
    _, base = gateway.body(request())
    _, other_question = gateway.body(request(Message(role="user", text="Another?")))
    changed_tool = Request(route="planner", system="Frozen system prompt.",
                           tools=(ToolSpec("search", "Search!", TOOL.input_schema),),
                           messages=(Message(role="user", text="Question?"),))  # fmt: skip
    _, other_tool = gateway.body(changed_tool)
    keys = {request_hash("scripted", b) for b in (base, other_question, other_tool)}
    assert len(keys) == 3
    assert request_hash("scripted", base) != request_hash("groq", base)


def test_the_replay_provider_reads_the_recorded_providers_cassettes(tmp_path: Path) -> None:
    providers = cfg.load()
    source = providers["replay"].replays
    assert source in providers
    recorder = Gateway(
        providers[source],
        providers,
        cassettes=tmp_path,
        mode=Mode.RECORD,
        adapter=ScriptedAdapter([reply(text="recorded", model="some-model")]),
    )
    recorder.call(request())
    replay = Gateway(providers["replay"], providers, cassettes=tmp_path, mode=Mode.PASSTHROUGH)
    assert replay.mode is Mode.REPLAY  # whatever was asked: replay never calls out
    assert replay.provider.name == source
    assert replay.call(request()).text == "recorded"
    assert replay.label == f"{source} (replay)"


# -- the ledger ---------------------------------------------------------------------------------


def test_prices_come_from_one_table() -> None:
    usage = Usage(input_tokens=1_000_000, output_tokens=1_000_000, cache_read_tokens=1_000_000,
                  cache_write_tokens=1_000_000)  # fmt: skip
    assert PRICES[("anthropic", "claude-opus-5-5")] == Price(4.00, 20.00, 0.20, 5.00)
    assert price_for("anthropic", "claude-opus-5-5", free_tier=False).cost(usage) == 29.20
    assert price_for("groq", "anything", free_tier=True).cost(usage) == 0.0


def test_every_call_records_provider_models_tokens_and_cost() -> None:
    paid = provider(name="anthropic", model="claude-opus-5-5", free_tier=False)
    adapter = ScriptedAdapter([
        reply(text="a", model="claude-opus-5-5", usage=(10_000, 1_000)),
        reply(text="b", model="claude-opus-5", usage=(10_000, 1_000)),  # a fallback served it
        reply(text="c", model="claude-opus-5-5-20261101", usage=(10_000, 1_000)),
    ])  # fmt: skip
    gateway = Gateway(paid, {}, adapter=adapter)
    for _ in range(3):
        gateway.call(request())
    first, second, third = gateway.ledger.entries
    assert (first.provider, first.model_requested, first.model_served) == (
        "anthropic", "claude-opus-5-5", "claude-opus-5-5",
    )  # fmt: skip
    assert first.cost_usd == pytest.approx(0.06)  # 10k at $4 + 1k at $20 per million
    assert (second.model_served, second.priced_as) == ("claude-opus-5", "claude-opus-5")
    assert second.cost_usd == pytest.approx(0.075)
    assert third.priced_as == "claude-opus-5-5"  # unknown id: priced as asked, and said so
    totals = gateway.ledger.totals()
    assert totals["calls"] == 3
    assert totals["models"] == [
        "anthropic/claude-opus-5",
        "anthropic/claude-opus-5-5",
        "anthropic/claude-opus-5-5-20261101",
    ]
    assert totals["cost_usd"] == pytest.approx(0.195)


# -- the anthropic adapter ----------------------------------------------------------------------


class FakeMessages:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.kwargs: dict[str, Any] = {}

    def create(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FakeClient:
    def __init__(self, result: Any) -> None:
        self.beta = type("Beta", (), {})()
        self.beta.messages = FakeMessages(result)


def _anthropic_body(route: cfg.Route, *messages: Message) -> dict[str, Any]:
    return AnthropicAdapter(client=FakeClient(None)).body(request(*messages), route)


def test_anthropic_body_freezes_the_prefix_and_sets_the_planned_features() -> None:
    planner = cfg.load()["anthropic"].route("planner")
    body = _anthropic_body(planner)
    assert body["model"] == "claude-opus-5-5"
    assert body["system"] == [{"type": "text", "text": "Frozen system prompt.",
                               "cache_control": {"type": "ephemeral"}}]  # fmt: skip
    assert body["cache_control"] == {"type": "ephemeral"}
    assert body["thinking"] == {"type": "adaptive"}
    assert body["output_config"] == {"effort": "medium"}
    assert body["tools"][0]["strict"] is True
    assert "tool_choice" not in body  # auto: forced tool choice is a 400 on Opus 5.5
    assert (body["betas"], body["fallbacks"]) == ([FALLBACK_BETA], "default")
    small = _anthropic_body(cfg.load()["anthropic"].route("small"))
    assert "fallbacks" not in small
    assert "betas" not in small
    assert small["output_config"] == {"effort": "low"}


def test_anthropic_history_replays_native_blocks_and_appends_system_messages() -> None:
    native: list[dict[str, Any]] = [
        {"type": "thinking", "thinking": "", "signature": "sig"},
        {"type": "tool_use", "id": "t1", "name": "search", "input": {"query": "x"}},
    ]
    body = _anthropic_body(
        cfg.load()["anthropic"].route("planner"),
        Message(role="user", text="Q"),
        Message(role="assistant", tool_calls=[ToolCall("t1", "search", {"query": "x"})],
                native=native, native_provider="anthropic"),
        Message(role="user", tool_results=[ToolResult("t1", '{"tool":"search"}', True)]),
        Message(role="system", text="Budget exhausted."),
    )  # fmt: skip
    messages = body["messages"]
    assert messages[1] == {"role": "assistant", "content": native}  # byte for byte
    assert messages[2]["content"] == [
        {
            "type": "tool_result",
            "tool_use_id": "t1",
            "content": '{"tool":"search"}',
            "is_error": True,
        }
    ]
    assert messages[3] == {"role": "system", "content": "Budget exhausted."}


def test_anthropic_parse_reads_tools_usage_refusals_and_fallbacks() -> None:
    adapter = AnthropicAdapter(client=FakeClient(None))
    raw: dict[str, Any] = {
        "model": "claude-opus-5-5", "stop_reason": "tool_use", "stop_details": None,
        "content": [{"type": "thinking", "thinking": "", "signature": "s"},
                    {"type": "text", "text": "Looking."},
                    {"type": "tool_use", "id": "t1", "name": "search", "input": {"query": "q"}}],
        "usage": {"input_tokens": 50, "output_tokens": 20, "cache_read_input_tokens": 3000,
                  "cache_creation_input_tokens": 100},
    }  # fmt: skip
    response = adapter.parse(raw, "anthropic")
    assert response.stop_reason is StopReason.TOOL_USE
    assert response.tool_calls == (ToolCall("t1", "search", {"query": "q"}),)
    assert response.usage == Usage(50, 20, 3000, 100)
    assert response.native == tuple(raw["content"])
    assert not response.fallback
    refused = adapter.parse(
        {
            "model": "claude-opus-5-5",
            "stop_reason": "refusal",
            "content": [],
            "stop_details": {"category": "cyber"},
            "usage": {},
        },
        "anthropic",
    )
    assert (refused.stop_reason, refused.refusal_category) == (StopReason.REFUSAL, "cyber")
    fell_back = adapter.parse({
        "model": "claude-opus-5", "stop_reason": "end_turn",
        "content": [{"type": "fallback", "from": {"model": "claude-opus-5-5"},
                     "to": {"model": "claude-opus-5"}}, {"type": "text", "text": "ok"}],
        "usage": {"iterations": [{"type": "fallback_message"}]},
    }, "anthropic")  # fmt: skip
    assert fell_back.fallback
    assert fell_back.model == "claude-opus-5"


def _status_error(cls: type[anthropic.APIStatusError], status: int) -> anthropic.APIStatusError:
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("failed", response=httpx2.Response(status, request=req), body=None)


def test_anthropic_errors_map_to_quota_and_provider_errors() -> None:
    limited = AnthropicAdapter(client=FakeClient(_status_error(anthropic.RateLimitError, 429)))
    with pytest.raises(QuotaExceeded):
        limited.send({"model": "m"})
    broken = AnthropicAdapter(client=FakeClient(_status_error(anthropic.InternalServerError, 500)))
    with pytest.raises(ProviderError, match="HTTP 500"):
        broken.send({"model": "m"})
    keyless = AnthropicAdapter(api_key=None)
    with pytest.raises(ProviderError, match="no API key"):
        keyless.send({"model": "m"})


def test_anthropic_send_returns_the_reply_as_json() -> None:
    message = anthropic.types.beta.BetaMessage.model_validate({
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": "hi"}], "stop_reason": "end_turn",
        "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1},
    })  # fmt: skip
    client = FakeClient(message)
    raw = AnthropicAdapter(client=client).send({"model": "claude-opus-5-5", "max_tokens": 10})
    assert raw["content"] == [{"type": "text", "text": "hi"}]
    assert client.beta.messages.kwargs == {"model": "claude-opus-5-5", "max_tokens": 10}


# -- the openai_compatible adapter --------------------------------------------------------------


def test_openai_body_and_history() -> None:
    route = cfg.Route(model="m", max_tokens=100)
    adapter = OpenAICompatibleAdapter("https://x.invalid/v1/", "k")
    body = adapter.body(request(
        Message(role="user", text="Q"),
        Message(role="assistant", tool_calls=[ToolCall("c1", "search", {"query": "x"})],
                native=[{"type": "thinking"}], native_provider="anthropic"),
        Message(role="user", tool_results=[ToolResult("c1", "{}")]),
        Message(role="system", text="Budget exhausted."),
    ), route)  # fmt: skip
    assert adapter.base_url == "https://x.invalid/v1"
    assert body["messages"][0] == {"role": "system", "content": "Frozen system prompt."}
    assert body["messages"][2]["tool_calls"][0]["function"] == {
        "name": "search",
        "arguments": '{"query": "x"}',
    }  # rebuilt from the neutral turn: another provider's blocks are not sent
    assert body["messages"][3] == {"role": "tool", "tool_call_id": "c1", "content": "{}"}
    assert body["messages"][4] == {"role": "system", "content": "Budget exhausted."}
    assert body["tools"][0]["function"]["parameters"] == TOOL.input_schema
    assert body["tool_choice"] == "auto"


def test_openai_tool_call_extras_go_back_unchanged() -> None:
    adapter = OpenAICompatibleAdapter("https://x.invalid/v1", "k")
    raw = reply(("search", {"query": "q"}))
    signature = {"google": {"thought_signature": "c2ln"}}
    raw["choices"][0]["message"]["tool_calls"][0]["extra_content"] = signature
    turn = adapter.parse(raw, "gemini").message()
    body = adapter.body(request(Message(role="user", text="Q"), turn),
                        cfg.Route(model="m", max_tokens=10))  # fmt: skip
    [call] = body["messages"][2]["tool_calls"]
    assert call["extra_content"] == signature
    assert call["id"] == "call_0"


def test_openai_parse_maps_stops_and_bad_arguments() -> None:
    adapter = OpenAICompatibleAdapter("https://x.invalid/v1", "k")
    raw = reply(("search", {"query": "q"}), finish="stop", usage=(100, 5))
    raw["usage"]["prompt_tokens_details"] = {"cached_tokens": 40}
    response = adapter.parse(raw, "groq")
    assert response.stop_reason is StopReason.TOOL_USE  # "stop" with tool calls
    assert response.usage == Usage(input_tokens=60, output_tokens=5, cache_read_tokens=40)
    filtered = adapter.parse(reply(text="", finish="content_filter"), "groq")
    assert filtered.stop_reason is StopReason.REFUSAL
    bad = reply(("search", {}))
    bad["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = "{not json"
    assert adapter.parse(bad, "groq").tool_calls[0].input == {
        "__unparsable_arguments__": "{not json"
    }
    with pytest.raises(ProviderError, match="without choices"):
        adapter.parse({"model": "m", "choices": []}, "groq")


def _http(*responses: httpx.Response) -> tuple[httpx.Client, list[httpx.Request]]:
    seen: list[httpx.Request] = []
    queue = list(responses)

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return queue.pop(0)

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def test_openai_send_retries_short_waits_and_hands_off_long_ones() -> None:
    ok = httpx.Response(200, json=reply(text="fine"))
    slept: list[float] = []
    client, seen = _http(httpx.Response(429, headers={"retry-after": "2"}),
                         httpx.Response(503), ok)  # fmt: skip
    adapter = OpenAICompatibleAdapter("https://x.invalid/v1", "secret", http=client,
                                      sleep=slept.append)  # fmt: skip
    assert adapter.send({"model": "m"})["choices"][0]["message"]["content"] == "fine"
    assert slept == [2.0, 4.0]
    assert seen[0].url == "https://x.invalid/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer secret"

    gemini_429 = [
        {
            "error": {
                "code": 429,
                "details": [
                    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "23s"}
                ],
            }
        }
    ]
    client, _ = _http(httpx.Response(429, json=gemini_429), ok)  # fmt: skip
    slept.clear()
    adapter = OpenAICompatibleAdapter("https://x.invalid/v1", "k", http=client, sleep=slept.append)
    assert adapter.send({"model": "m"})["choices"][0]["message"]["content"] == "fine"
    assert slept == [23.0]  # the wait read from the body
    client, _ = _http(httpx.Response(429, headers={"retry-after": "3600"}))
    adapter = OpenAICompatibleAdapter("https://x.invalid/v1", "k", http=client, sleep=slept.append)
    with pytest.raises(QuotaExceeded):
        adapter.send({"model": "m"})
    slip = {"error": {"code": "output_parse_failed", "message": "Parsing failed."}}
    client, seen = _http(httpx.Response(400, json=slip), ok)
    adapter = OpenAICompatibleAdapter("https://x.invalid/v1", "k", http=client, sleep=slept.append)
    assert adapter.send({"model": "m"})["choices"][0]["message"]["content"] == "fine"
    assert len(seen) == 2  # resampled once
    listed = [{"error": {"code": 400, "message": "Invalid argument", "status": "INVALID"}}]
    client, _ = _http(httpx.Response(400, json=listed))  # Gemini's shape: a list, not a slip
    adapter = OpenAICompatibleAdapter("https://x.invalid/v1", "k", http=client, sleep=slept.append)
    with pytest.raises(ProviderError, match="Invalid argument"):
        adapter.send({"model": "m"})
    client, _ = _http(*[httpx.Response(400, json=slip)] * 3)
    adapter = OpenAICompatibleAdapter("https://x.invalid/v1", "k", http=client, sleep=slept.append)
    # every sample slipped: a plain-text reply (the agent nudges), not an error that would stop
    # the batch on this request each time it resumed
    slipped = adapter.parse(adapter.send({"model": "m"}), "groq")
    assert (slipped.tool_calls, slipped.model) == ((), "m")
    assert slipped.stop_reason is StopReason.END_TURN
    assert "output_parse_failed" in slipped.text
    client, _ = _http(httpx.Response(400, text="bad tool schema"))
    adapter = OpenAICompatibleAdapter("https://x.invalid/v1", "k", http=client, sleep=slept.append)
    with pytest.raises(ProviderError, match="HTTP 400: bad tool schema"):
        adapter.send({"model": "m"})
    with pytest.raises(ProviderError, match="no API key"):
        OpenAICompatibleAdapter("https://x.invalid/v1", None).send({"model": "m"})
