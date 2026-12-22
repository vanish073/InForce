from __future__ import annotations

import random
from datetime import date, datetime, timedelta

import pytest

from inforce.domain.interval import Interval

D = date.fromisoformat
INTERIM_RULE = D("2025-03-26")  # FinCEN 2025-05199: § 1010.380 revised, effective on publication


def test_start_is_inclusive_end_is_exclusive() -> None:
    old = Interval(D("2024-01-01"), INTERIM_RULE)
    assert old.contains(D("2024-01-01"))
    assert old.contains(D("2025-03-25"))
    assert not old.contains(INTERIM_RULE)
    assert not old.contains(D("2016-02-24"))


def test_open_interval_is_in_force_until_further_notice() -> None:
    successor = Interval(INTERIM_RULE)
    assert successor.is_open
    assert successor.contains(INTERIM_RULE)
    assert successor.contains(D("2099-01-01"))
    assert not successor.contains(D("2025-03-25"))


def test_withdrawal_and_successor_leave_no_gap_and_no_overlap() -> None:
    old = Interval(D("2024-01-01"), INTERIM_RULE)
    new = Interval(INTERIM_RULE)
    assert not old.overlaps(new)
    for day in (D("2025-03-25"), INTERIM_RULE, D("2025-03-27")):
        assert old.contains(day) != new.contains(day)  # exactly one is in force


@pytest.mark.parametrize(
    ("start", "end"),
    [(D("2020-01-02"), D("2020-01-02")), (D("2020-01-02"), D("2020-01-01"))],
)
def test_empty_or_inverted_intervals_are_rejected(start: date, end: date) -> None:
    with pytest.raises(ValueError, match="empty or inverted"):
        Interval(start, end)


def test_datetime_is_rejected_everywhere() -> None:
    with pytest.raises(TypeError):
        Interval(datetime(2020, 1, 1, 10, 0))
    with pytest.raises(TypeError):
        Interval(D("2020-01-01"), datetime(2020, 2, 1))
    with pytest.raises(TypeError):
        Interval(D("2020-01-01")).contains(datetime(2020, 1, 5))


def test_intersect() -> None:
    a = Interval(D("2020-01-01"), D("2020-03-01"))
    b = Interval(D("2020-02-01"))
    assert a.intersect(b) == Interval(D("2020-02-01"), D("2020-03-01"))
    assert b.intersect(a) == a.intersect(b)
    assert Interval(D("2021-01-01")).intersect(b) == Interval(D("2021-01-01"))
    assert a.intersect(Interval(D("2020-03-01"))) is None  # adjacent: no shared day


def test_close_at_keeps_the_earlier_end() -> None:
    a = Interval(D("2020-01-01"), D("2020-03-01"))
    assert a.close_at(D("2020-02-01")) == Interval(D("2020-01-01"), D("2020-02-01"))
    assert a.close_at(D("2021-01-01")) == a
    assert Interval(D("2020-01-01")).close_at(D("2020-05-01")) == Interval(
        D("2020-01-01"), D("2020-05-01")
    )


def test_close_at_or_before_start_means_never_in_force() -> None:
    a = Interval(D("2026-01-01"))  # issued earlier, effective 2026-01-01
    assert a.close_at(D("2026-01-01")) is None
    assert a.close_at(D("2025-12-01")) is None


@pytest.mark.parametrize(
    "interval",
    [Interval(D("2024-01-01"), INTERIM_RULE), Interval(INTERIM_RULE)],
)
def test_str_and_parse_round_trip(interval: Interval) -> None:
    assert Interval.parse(str(interval)) == interval


def test_str_format() -> None:
    assert str(Interval(D("2024-01-01"), INTERIM_RULE)) == "[2024-01-01, 2025-03-26)"
    assert str(Interval(INTERIM_RULE)) == "[2025-03-26, ∞)"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("2020-01-01, 2020-02-01", "must look like"),
        ("[2020-01-01)", "exactly two bounds"),
        ("[a, b, c)", "exactly two bounds"),
        ("[2020-02-01, 2020-01-01)", "empty or inverted"),
    ],
)
def test_parse_rejects_malformed_text(text: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Interval.parse(text)


# --- Randomised check against a brute-force "set of days" oracle --------------------------------

ORIGIN = D("2020-01-01")
WINDOW = 40  # days; open intervals are treated as extending past the window


def _days(interval: Interval | None) -> frozenset[date]:
    if interval is None:
        return frozenset()
    return frozenset(
        ORIGIN + timedelta(days=i)
        for i in range(WINDOW + 5)
        if interval.contains(ORIGIN + timedelta(days=i))
    )


def _random_interval(rng: random.Random) -> Interval:
    start = rng.randrange(WINDOW)
    if rng.random() < 0.3:
        return Interval(ORIGIN + timedelta(days=start))
    end = rng.randrange(start + 1, WINDOW + 1)
    return Interval(ORIGIN + timedelta(days=start), ORIGIN + timedelta(days=end))


def test_operations_agree_with_day_set_oracle() -> None:
    rng = random.Random(20251128)
    for _ in range(3000):
        a, b = _random_interval(rng), _random_interval(rng)
        cut = ORIGIN + timedelta(days=rng.randrange(WINDOW + 1))
        assert _days(a.intersect(b)) == _days(a) & _days(b)
        assert a.overlaps(b) == bool(_days(a) & _days(b))
        assert _days(a.close_at(cut)) == {d for d in _days(a) if d < cut}
