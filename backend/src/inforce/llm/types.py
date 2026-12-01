"""Provider-neutral types of the model layer (DESIGN §12, ADR-016).

The agent loop, the tools and the run log see only these. A provider adapter turns a ``Request``
into its own wire format and its reply back into a ``Response``. An assistant turn keeps the
provider's own content blocks (``native``) next to the neutral ones, and sends them back unchanged:
Anthropic's thinking blocks are valid only when replayed byte for byte (DESIGN §12, decision 3).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

type Json = dict[str, Any]


class StopReason(StrEnum):
    TOOL_USE = "tool_use"
    END_TURN = "end_turn"
    MAX_TOKENS = "max_tokens"
    REFUSAL = "refusal"  # a safety decline, or a provider's content filter
    PAUSE = "pause"  # the turn was paused and can be continued


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    input_schema: Json  # strict: every object closes with additionalProperties: false


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    input: Json


@dataclass(frozen=True, slots=True)
class ToolResult:
    tool_use_id: str
    content: str  # JSON text of the tool's envelope
    is_error: bool = False


@dataclass(slots=True)
class Message:
    """One turn. ``text`` and ``tool_calls`` (assistant) or ``tool_results`` (user) are neutral;
    ``native`` is the provider's own content for an assistant turn, replayed as is."""

    role: str  # user | assistant | system
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_results: list[ToolResult] = field(default_factory=list)
    native: list[Json] | None = None
    native_provider: str | None = None


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass(frozen=True, slots=True)
class Request:
    route: str  # planner | small
    system: str  # frozen: never changes within a run
    tools: tuple[ToolSpec, ...]
    messages: tuple[Message, ...]


@dataclass(frozen=True, slots=True)
class Response:
    text: str
    tool_calls: tuple[ToolCall, ...]
    stop_reason: StopReason
    usage: Usage
    provider: str
    model: str  # the model that served the call (a fallback may differ from the one asked for)
    native: tuple[Json, ...] = ()
    fallback: bool = False
    refusal_category: str | None = None

    def message(self) -> Message:
        return Message(
            role="assistant", text=self.text, tool_calls=list(self.tool_calls),
            native=list(self.native) or None, native_provider=self.provider,
        )  # fmt: skip


class ProviderError(RuntimeError):
    """The provider failed for good (after its own retries)."""


class QuotaExceeded(ProviderError):
    """A request or token quota would be, or was, exceeded: the run hands off PROVIDER_QUOTA."""


class CassetteMiss(ProviderError):
    """Replay mode, and no recording matches the request: CI never calls a provider silently."""
