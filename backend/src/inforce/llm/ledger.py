"""The cost ledger: one price table, and one entry per model call (DESIGN §12, §17).

Prices are USD per million tokens, first-party list prices as of November 2026 (Anthropic:
``claude-opus-5-5`` $4 input, $20 output, $0.20 cache reads; ``claude-haiku-5-5`` $0.10 / $0.50 for
prompts up to 100K tokens). Cache writes are priced at 1.25 times input, the five-minute cache's
multiplier. A price change is a one-line edit here. A free tier costs $0 and its tokens are still
counted. A model with no price is an error at configuration time, never a silent $0.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from inforce.llm.types import Usage


@dataclass(frozen=True, slots=True)
class Price:
    input: float
    output: float
    cache_read: float
    cache_write: float

    def cost(self, usage: Usage) -> float:
        return (
            usage.input_tokens * self.input
            + usage.output_tokens * self.output
            + usage.cache_read_tokens * self.cache_read
            + usage.cache_write_tokens * self.cache_write
        ) / 1_000_000


FREE = Price(0.0, 0.0, 0.0, 0.0)
PRICES: dict[tuple[str, str], Price] = {
    ("anthropic", "claude-opus-5-5"): Price(4.00, 20.00, 0.20, 5.00),
    # The targets of claude-opus-5-5's server-side refusal fallbacks ($5 / $25; cache reads at
    # the standard 0.1x of input).
    ("anthropic", "claude-opus-5"): Price(5.00, 25.00, 0.50, 6.25),
    ("anthropic", "claude-opus-4-8"): Price(5.00, 25.00, 0.50, 6.25),
    # Prompts up to 100K tokens; the agent's prompts stay far below. Cache reads at the standard
    # 0.1x of input.
    ("anthropic", "claude-haiku-5-5"): Price(0.10, 0.50, 0.01, 0.125),
}


class UnknownPrice(ValueError):
    pass


def price_for(provider: str, model: str, *, free_tier: bool) -> Price:
    if free_tier:
        return FREE
    try:
        return PRICES[(provider, model)]
    except KeyError:
        raise UnknownPrice(
            f"no price for {model} on {provider}: add it to llm/ledger.PRICES, or mark the "
            "provider as a free tier"
        ) from None


@dataclass(frozen=True, slots=True)
class Entry:
    route: str
    provider: str
    model_requested: str
    model_served: str
    priced_as: str
    fallback: bool
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cost_usd: float
    request_hash: str
    cassette: str  # live | recorded | replayed
    seconds: float = 0.0  # how long the call took (when recorded, for a replayed call)


@dataclass(slots=True)
class Ledger:
    entries: list[Entry] = field(default_factory=list)

    def add(self, entry: Entry) -> None:
        self.entries.append(entry)

    @property
    def cost_usd(self) -> float:
        """What the calls cost (a replayed call at what it cost when recorded)."""
        return round(sum(e.cost_usd for e in self.entries), 6)

    @property
    def spent_usd(self) -> float:
        """What this process paid: calls made now, not replayed."""
        return round(sum(e.cost_usd for e in self.entries if e.cassette != "replayed"), 6)

    def totals(self) -> dict[str, Any]:
        tokens = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
        return {
            "calls": len(self.entries),
            "cost_usd": self.cost_usd,
            "spent_usd": self.spent_usd,
            **{name: sum(getattr(e, name) for e in self.entries) for name in tokens},
            "models": sorted({f"{e.provider}/{e.model_served}" for e in self.entries}),
            "fallbacks": sum(e.fallback for e in self.entries),
            "model_seconds": round(sum(e.seconds for e in self.entries), 3),
        }

    def rows(self) -> list[dict[str, Any]]:
        return [asdict(e) for e in self.entries]
