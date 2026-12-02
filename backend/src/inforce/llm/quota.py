"""A client-side quota limiter (ADR-016).

Free tiers limit requests and tokens per minute and per day. The gateway asks the limiter before
every call: within a per-minute limit it waits (up to ``max_wait`` seconds) for the window to free
up; a per-day limit, or a wait longer than that, raises ``QuotaExceeded``, and the run hands off
with ``PROVIDER_QUOTA`` instead of failing halfway. Token counts before a call are an estimate
(the request's size, scaled by how past estimates compared with the provider's counts); after it,
the provider's real count replaces the estimate.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from inforce.llm.types import QuotaExceeded

MINUTE = 60.0
DAY = 86_400.0


@dataclass(frozen=True, slots=True)
class QuotaPolicy:
    requests_per_minute: int | None = None
    requests_per_day: int | None = None
    tokens_per_minute: int | None = None
    tokens_per_day: int | None = None
    max_wait: float = 65.0  # seconds a call may wait for a per-minute window


@dataclass(slots=True)
class Limiter:
    policy: QuotaPolicy
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    _calls: dict[int, tuple[float, int]] = field(default_factory=dict)  # id → (time, tokens)
    _next: int = 0
    _raw: dict[int, int] = field(default_factory=dict)  # id → the uncalibrated estimate
    _estimated: int = 0  # over settled calls: estimates, and the provider's counts
    _counted: int = 0

    def calibrated(self, estimate: int) -> int:
        """An estimate scaled by how far past estimates were from the provider's counts."""
        if self._estimated <= 0:
            return estimate
        return max(1, round(estimate * self._counted / self._estimated))

    def _window(self, now: float, span: float) -> list[tuple[float, int]]:
        return [(t, n) for t, n in self._calls.values() if now - t < span]

    def _violations(self, now: float, tokens: int) -> tuple[float, str | None]:
        """(seconds to wait for the minute window, a per-day limit that is hit or None)."""
        p = self.policy
        day = self._window(now, DAY)
        if p.requests_per_day is not None and len(day) + 1 > p.requests_per_day:
            return 0.0, f"{p.requests_per_day} requests per day"
        if p.tokens_per_day is not None and sum(n for _, n in day) + tokens > p.tokens_per_day:
            return 0.0, f"{p.tokens_per_day} tokens per day"
        minute = self._window(now, MINUTE)
        wait = 0.0
        if p.requests_per_minute is not None and len(minute) + 1 > p.requests_per_minute:
            wait = max(wait, MINUTE - (now - minute[len(minute) - p.requests_per_minute][0]))
        if p.tokens_per_minute is not None:
            if tokens > p.tokens_per_minute:
                return (
                    0.0,
                    f"a request of ~{tokens} tokens exceeds {p.tokens_per_minute} per minute",
                )
            used = sum(n for _, n in minute)
            if used + tokens > p.tokens_per_minute:
                # wait until enough of the oldest calls leave the window
                freed, index = 0, 0
                while used - freed + tokens > p.tokens_per_minute and index < len(minute):
                    freed += minute[index][1]
                    index += 1
                wait = max(wait, MINUTE - (now - minute[index - 1][0]))
        return wait, None

    def acquire(self, tokens: int, reserve: int = 0) -> int:
        """Reserve a call whose prompt is about ``tokens`` tokens (an estimate, calibrated here),
        plus ``reserve`` for its reply: providers such as Groq count a request's ``max_tokens``
        against the minute before it runs. Returns a handle for ``settle``."""
        raw = tokens
        tokens = self.calibrated(tokens) + reserve
        now = self.clock()
        wait, hit = self._violations(now, tokens)
        if hit is not None:
            raise QuotaExceeded(f"quota: {hit}")
        if wait > self.policy.max_wait:
            raise QuotaExceeded(f"quota: the next call would wait {wait:.0f} s")
        if wait > 0:
            self.sleep(wait)
            now = self.clock()
        for key in [k for k, (t, _) in self._calls.items() if now - t >= DAY]:
            del self._calls[key]  # older than every window
            self._raw.pop(key, None)
        handle = self._next
        self._next += 1
        self._calls[handle] = (now, tokens)
        self._raw[handle] = raw
        return handle

    def settle(self, handle: int, tokens: int, prompt: int | None = None) -> None:
        """Replace a call's reservation with the provider's count (``tokens``, prompt and reply);
        ``prompt`` (its prompt tokens) calibrates later estimates."""
        if handle in self._calls:
            when, _ = self._calls[handle]
            self._calls[handle] = (when, tokens)
            raw = self._raw.pop(handle, 0)
            counted = tokens if prompt is None else prompt
            if counted > 0 and raw > 0:
                self._estimated += raw
                self._counted += counted
