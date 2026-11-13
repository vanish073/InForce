"""Property tests: ``ValidityTimeline`` against a brute-force model of "what was known when".

The model is the plain definition. Knowledge at ``known_at`` is the value of the last write
recorded on or before ``known_at`` (a later write on the same day wins). Whatever ``revise`` does to
keep the timeline canonical (replacing same-day revisions, collapsing reverts, ignoring no-ops)
must not change that function.
"""

from __future__ import annotations

from datetime import date, timedelta

from hypothesis import given
from hypothesis import strategies as st

from inforce.domain.interval import Interval
from inforce.domain.timeline import ValidityStatus, ValidityTimeline

ORIGIN = date(2016, 1, 1)
SPAN = 60  # days

type Writes = list[tuple[date, Interval | None]]


def _day(offset: int) -> date:
    return ORIGIN + timedelta(days=offset)


@st.composite
def intervals_or_none(draw: st.DrawFn) -> Interval | None:
    if draw(st.booleans()) and draw(st.booleans()):
        return None  # known never to have been in force
    start = draw(st.integers(0, SPAN - 1))
    if draw(st.booleans()):
        return Interval(_day(start))
    return Interval(_day(start), _day(draw(st.integers(start + 1, SPAN))))


@st.composite
def write_sequences(draw: st.DrawFn) -> Writes:
    """Writes in non-decreasing ``recorded_at`` order (knowledge cannot be back-dated)."""
    steps = draw(st.lists(st.integers(0, 3), min_size=1, max_size=12))
    day = 0
    writes: Writes = []
    for step in steps:
        day += step
        writes.append((_day(day), draw(intervals_or_none())))
    return writes


def _known(writes: Writes, known_at: date) -> tuple[bool, Interval | None]:
    """(is anything known yet, the interval known) by brute force."""
    seen = [valid for recorded_at, valid in writes if recorded_at <= known_at]
    return (bool(seen), seen[-1] if seen else None)


def _build(writes: Writes) -> ValidityTimeline:
    (first_day, first_valid), *rest = writes
    timeline = ValidityTimeline.single(first_day, first_valid)
    for recorded_at, valid in rest:
        timeline = timeline.revise(recorded_at, valid)
    return timeline


@given(write_sequences())
def test_revise_matches_the_last_write_model(writes: Writes) -> None:
    timeline = _build(writes)  # the constructor re-checks canonical form on every revise
    for offset in range(-1, SPAN + 40):
        known_at = _day(offset)
        any_known, valid = _known(writes, known_at)
        revision = timeline.revision_at(known_at)
        if not any_known:
            assert revision is None
        else:
            assert revision is not None
            assert revision.valid == valid


@given(write_sequences(), st.integers(-1, SPAN + 1), st.integers(-1, SPAN + 40))
def test_status_agrees_with_the_known_interval(
    writes: Writes, as_of_offset: int, known_offset: int
) -> None:
    timeline = _build(writes)
    as_of, known_at = _day(as_of_offset), _day(known_offset)
    any_known, valid = _known(writes, known_at)
    status = timeline.status(as_of, known_at)
    if not any_known:
        expected = ValidityStatus.NOT_KNOWN
    elif valid is None:
        expected = ValidityStatus.NEVER_IN_FORCE
    elif valid.contains(as_of):
        expected = ValidityStatus.IN_FORCE
    elif as_of < valid.start:
        expected = ValidityStatus.NOT_YET_EFFECTIVE
    else:
        expected = ValidityStatus.NO_LONGER_IN_FORCE
    assert status is expected
    assert timeline.in_force(as_of, known_at) == (expected is ValidityStatus.IN_FORCE)


@given(write_sequences())
def test_replaying_the_same_writes_is_idempotent(writes: Writes) -> None:
    timeline = _build(writes)
    last_day, last_valid = writes[-1]
    assert timeline.revise(last_day, last_valid) is timeline
    assert _build(writes + writes[-1:]) == timeline
