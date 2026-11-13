"""Half-open validity intervals on calendar dates.

A rule is *in force* on day ``d`` when ``start <= d < end``. ``end is None`` means the rule is in
force until further notice.

Half-open intervals make succession exact. When a circular is withdrawn "with immediate effect" on
day D, the old interval ends at D and the successor's begins at D, with no gap and no overlap.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

OPEN_END = "∞"


def require_date(value: object, name: str) -> date:
    """Return ``value`` if it is a calendar date, else raise ``TypeError``.

    ``datetime`` is a subclass of ``date``, and mixing the two compares wrongly (or raises) deep
    inside comparisons, so it is rejected at the boundary.
    """
    if isinstance(value, datetime) or not isinstance(value, date):
        kind = type(value).__name__
        raise TypeError(f"{name} must be a datetime.date (not datetime), got {kind}")
    return value


def _min_end(a: date | None, b: date | None) -> date | None:
    """The earlier of two interval ends, where ``None`` means open (later than any date)."""
    if a is None:
        return b
    if b is None:
        return a
    return min(a, b)


@dataclass(frozen=True, slots=True)
class Interval:
    """A non-empty half-open interval ``[start, end)`` of calendar dates."""

    start: date
    end: date | None = None

    def __post_init__(self) -> None:
        require_date(self.start, "start")
        if self.end is not None:
            require_date(self.end, "end")
            if self.end <= self.start:
                raise ValueError(f"empty or inverted interval: [{self.start}, {self.end})")

    @property
    def is_open(self) -> bool:
        """True when the rule is in force until further notice."""
        return self.end is None

    def contains(self, day: date) -> bool:
        """True when the rule is in force on ``day``."""
        require_date(day, "day")
        return self.start <= day and (self.end is None or day < self.end)

    def intersect(self, other: Interval) -> Interval | None:
        """The days in both intervals, or ``None`` if they share no day."""
        start = max(self.start, other.start)
        end = _min_end(self.end, other.end)
        if end is not None and end <= start:
            return None
        return Interval(start, end)

    def overlaps(self, other: Interval) -> bool:
        """True when the intervals share at least one day. Adjacent intervals do not overlap."""
        return self.intersect(other) is not None

    def close_at(self, day: date) -> Interval | None:
        """End the interval at ``day`` (exclusive), keeping an earlier end if there is one.

        Returns ``None`` when ``day <= start``. In that case the rule was withdrawn before it
        ever came into force.
        """
        require_date(day, "day")
        end = _min_end(self.end, day)
        if end is not None and end <= self.start:
            return None
        return Interval(self.start, end)

    def __str__(self) -> str:
        end = self.end.isoformat() if self.end is not None else OPEN_END
        return f"[{self.start.isoformat()}, {end})"

    @classmethod
    def parse(cls, text: str) -> Interval:
        """Parse the ``__str__`` form, e.g. ``[2016-02-25, 2025-11-28)`` or ``[2025-11-28, ∞)``."""
        stripped = text.strip()
        if not (stripped.startswith("[") and stripped.endswith(")")):
            raise ValueError(f"interval must look like '[start, end)': {text!r}")
        parts = [p.strip() for p in stripped[1:-1].split(",")]
        if len(parts) != 2:
            raise ValueError(f"interval must have exactly two bounds: {text!r}")
        start = date.fromisoformat(parts[0])
        end = None if parts[1] == OPEN_END else date.fromisoformat(parts[1])
        return cls(start, end)
