from __future__ import annotations

from datetime import date

import pytest

from inforce.domain.interval import Interval
from inforce.domain.timeline import Revision, ValidityStatus, ValidityTimeline

D = date.fromisoformat
ISSUED = D("2024-01-01")  # § 1010.380 in force
REVISED = D("2025-03-26")  # FinCEN 2025-05199, effective the day it was published


def boi_rule_2024() -> ValidityTimeline:
    """In force from 2024-01-01; on 2025-03-26 we learn it ends that same day."""
    return ValidityTimeline.single(ISSUED, Interval(ISSUED)).revise(
        REVISED, Interval(ISSUED, REVISED)
    )


def test_status_with_current_knowledge() -> None:
    timeline = boi_rule_2024()
    today = D("2026-11-13")
    assert timeline.status(D("2023-12-31"), today) is ValidityStatus.NOT_YET_EFFECTIVE
    assert timeline.status(D("2024-06-01"), today) is ValidityStatus.IN_FORCE
    assert timeline.status(REVISED, today) is ValidityStatus.NO_LONGER_IN_FORCE


def test_knowledge_time_prevents_leaking_the_future() -> None:
    """Replay asked on 2025-03-25 must not know about the revision published on 2025-03-26."""
    timeline = boi_rule_2024()
    question_day = D("2025-04-01")
    assert timeline.in_force(question_day, known_at=D("2025-03-25"))
    assert not timeline.in_force(question_day, known_at=REVISED)


def test_not_known_before_first_revision() -> None:
    timeline = boi_rule_2024()
    assert timeline.revision_at(D("2023-12-31")) is None
    assert timeline.status(D("2024-06-01"), D("2023-12-31")) is ValidityStatus.NOT_KNOWN


def test_never_in_force() -> None:
    timeline = ValidityTimeline.single(D("2025-06-01"), Interval(D("2026-01-01"))).revise(
        D("2025-09-01"), None
    )
    assert timeline.status(D("2026-02-01"), D("2025-08-31")) is ValidityStatus.IN_FORCE
    assert timeline.status(D("2026-02-01"), D("2025-09-01")) is ValidityStatus.NEVER_IN_FORCE


def test_revise_is_idempotent() -> None:
    timeline = boi_rule_2024()
    assert timeline.revise(D("2026-01-01"), Interval(ISSUED, REVISED)) is timeline


def test_same_day_revision_replaces_and_collapses() -> None:
    base = ValidityTimeline.single(ISSUED, Interval(ISSUED))
    changed = base.revise(REVISED, Interval(ISSUED, REVISED))
    corrected = changed.revise(REVISED, Interval(ISSUED, D("2026-01-01")))
    assert corrected.revisions == (
        Revision(ISSUED, Interval(ISSUED)),
        Revision(REVISED, Interval(ISSUED, D("2026-01-01"))),
    )
    # Reverting on the same day leaves no redundant revision behind.
    assert changed.revise(REVISED, Interval(ISSUED)) == base


def test_knowledge_cannot_be_back_dated() -> None:
    with pytest.raises(ValueError, match="back-date"):
        boi_rule_2024().revise(D("2024-06-01"), None)


def test_constructor_enforces_canonical_order() -> None:
    with pytest.raises(ValueError, match="at least one"):
        ValidityTimeline(())
    with pytest.raises(ValueError, match="strictly increasing"):
        ValidityTimeline(
            (Revision(REVISED, Interval(ISSUED)), Revision(ISSUED, None)),
        )
    with pytest.raises(ValueError, match="redundant"):
        ValidityTimeline(
            (Revision(ISSUED, Interval(ISSUED)), Revision(REVISED, Interval(ISSUED))),
        )
