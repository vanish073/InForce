"""The gateway: the one way the rest of InForce calls a model (DESIGN §12, ADR-016).

``Gateway.call(request)`` builds the provider's request body, looks it up in the cassettes, asks
the quota limiter, calls the provider, saves the recording, and writes a ledger entry naming the
provider and the model that served the call. The provider comes from configuration
(``config.select``); nothing else in the code names one.

Costs and durations are the same whether a call is live or replayed: a replayed call is priced at
what it cost, and timed at how long it took, when it was recorded, so budgets, and therefore runs,
behave identically under replay.
``Ledger.spent_usd`` is what this process actually paid.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from inforce.llm import config as cfg
from inforce.llm.anthropic_adapter import AnthropicAdapter
from inforce.llm.cassette import Cassette, Mode, canonical, request_hash
from inforce.llm.ledger import Entry, Ledger, UnknownPrice, price_for
from inforce.llm.openai_compatible import OpenAICompatibleAdapter
from inforce.llm.quota import Limiter
from inforce.llm.types import Json, ProviderError, Request, Response


class Adapter(Protocol):
    kind: str

    def body(self, request: Request, route: cfg.Route) -> Json: ...
    def send(self, body: Json) -> Json: ...
    def parse(self, raw: Json, provider: str) -> Response: ...


def make_adapter(provider: cfg.Provider) -> Adapter:
    if provider.kind == "anthropic":
        return AnthropicAdapter(api_key=provider.api_key())
    if provider.kind == "openai_compatible":
        assert provider.base_url is not None
        return OpenAICompatibleAdapter(provider.base_url, provider.api_key())
    raise cfg.ConfigError(f"provider {provider.name}: no adapter for kind {provider.kind}")


class Gateway:
    def __init__(
        self,
        provider: cfg.Provider,
        providers: dict[str, cfg.Provider],
        *,
        cassettes: Path | None = None,
        mode: Mode = Mode.PASSTHROUGH,
        adapter: Adapter | None = None,
        limiter: Limiter | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.clock = clock
        self.selected = provider.name
        if provider.kind == "replay":
            assert provider.replays is not None
            provider = providers[provider.replays]
            mode = Mode.REPLAY  # recorded runs only: never the network
        if provider.kind == "replay":
            raise cfg.ConfigError(f"provider {self.selected} replays another replay provider")
        self.provider = provider
        self.mode = mode
        directory = cassettes / provider.name if cassettes is not None else None
        self.cassette = Cassette(directory, mode)
        self.adapter = adapter or make_adapter(provider)
        self.limiter = limiter or (Limiter(provider.quota) if provider.quota else None)
        self.ledger = Ledger()
        for name, route in provider.routes.items():
            if route.model:
                try:
                    price_for(provider.name, route.model, free_tier=provider.free_tier)
                except UnknownPrice as error:
                    raise cfg.ConfigError(f"route {name}: {error}") from None

    @property
    def label(self) -> str:
        """Provider and mode, for run configs and reports ("groq (replay)")."""
        return f"{self.provider.name} ({self.mode})"

    def body(self, request: Request) -> tuple[cfg.Route, Json]:
        route = self.provider.route(request.route)
        if not route.model:
            raise cfg.ConfigError(
                f"provider {self.provider.name}: route {request.route} has no model; set one in "
                "providers.toml"
            )
        return route, self.adapter.body(request, route)

    def estimate(self, request: Request) -> int:
        """A request's size in tokens, from its body alone (characters / 4): the same in a run and
        in its replay, so decisions taken on it replay exactly. Within about 10% of providers'
        counts on this agent's requests."""
        _, body = self.body(request)
        return len(canonical(body)) // 4

    def call(self, request: Request) -> Response:
        route, body = self.body(request)
        key = request_hash(self.provider.name, body)
        recorded = self.cassette.lookup(key)
        origin = "replayed"
        if recorded is not None:
            raw, seconds = recorded
            response = self.adapter.parse(raw, self.provider.name)
        else:
            origin = "recorded" if self.mode is Mode.RECORD else "live"
            handle = None
            if self.limiter is not None:
                handle = self.limiter.acquire(len(canonical(body)) // 4, reserve=route.max_tokens)
            started = self.clock()
            try:
                raw = self.adapter.send(body)
            except BaseException:
                if self.limiter is not None and handle is not None:
                    # a failed call returns its reservation, or failures would fill the day's
                    # quota on their own; a provider that counted it says so with its own 429
                    self.limiter.settle(handle, 0)
                raise
            seconds = round(self.clock() - started, 3)
            self.cassette.save(key, self.provider.name, body, raw, seconds)
            response = self.adapter.parse(raw, self.provider.name)
            if self.limiter is not None and handle is not None:
                usage = response.usage
                prompt = usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
                self.limiter.settle(handle, prompt + usage.output_tokens, prompt=prompt)
        if not response.model:
            raise ProviderError(f"{self.provider.name}: a reply that names no model")
        served = response.model
        try:
            price = price_for(self.provider.name, served, free_tier=self.provider.free_tier)
            priced_as = served
        except UnknownPrice:
            # A model the table does not know served the call (a dated id, or a fallback): price
            # it as the model asked for, and say so in the entry.
            price = price_for(self.provider.name, route.model, free_tier=self.provider.free_tier)
            priced_as = route.model
        self.ledger.add(
            Entry(
                route=request.route,
                provider=self.provider.name,
                model_requested=route.model,
                model_served=served,
                priced_as=priced_as,
                fallback=response.fallback,
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                cache_read_tokens=response.usage.cache_read_tokens,
                cache_write_tokens=response.usage.cache_write_tokens,
                cost_usd=round(price.cost(response.usage), 6),
                request_hash=key,
                cassette=origin,
                seconds=seconds,
            )
        )
        return response


def from_environment(
    *, cassettes: Path | None = None, mode: Mode | None = None, provider: str | None = None
) -> Gateway:
    """The configured gateway: ``INFORCE_LLM_PROVIDER`` and ``INFORCE_LLM_CONFIG``."""
    providers = cfg.load()
    chosen = cfg.select(providers, provider)
    return Gateway(chosen, providers, cassettes=cassettes, mode=mode or Mode.PASSTHROUGH)
