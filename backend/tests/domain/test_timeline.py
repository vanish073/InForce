from __future__ import annotations

from datetime import date

import pytest

from inforce.domain.interval import Interval
from inforce.domain.timeline import Revision, ValidityStatus, ValidityTimeline

D = date.fromisoformat
ISSUED = D("2016-02-25")
CONSOLIDATION = D("2025-11-28")


def kyc_md_2016() -> ValidityTimeline:
    """In force from 2016-02-25; on 2025-11-28 we learn it is withdrawn that same day."""
    return ValidityTimeline.single(ISSUED, Interval(ISSUED)).revise(
        CONSOLIDATION, Interval(ISSUED, CONSOLIDATION)
    )


def test_status_with_current_knowledge() -> None:
    timeline = kyc_md_2016()
    today = D("2026-11-13")
    assert timeline.status(D("2016-02-24"), today) is ValidityStatus.NOT_YET_EFFECTIVE
    assert timeline.status(D("2020-06-01"), today) is ValidityStatus.IN_FORCE
    assert timeline.status(CONSOLIDATION, today) is ValidityStatus.NO_LONGER_IN_FORCE


def test_knowledge_time_prevents_leaking_the_future() -> None:
    """Replay asked on 2025-11-27 must not know about the withdrawal published on 2025-11-28."""
    timeline = kyc_md_2016()
    question_day = D("2025-12-01")
    assert timeline.in_force(question_day, known_at=D("2025-11-27"))
    assert not timeline.in_force(question_day, known_at=CONSOLIDATION)


def test_not_known_before_first_revision() -> None:
    timeline = kyc_md_2016()
    assert timeline.revision_at(D("2016-02-24")) is None
    assert timeline.status(D("2020-01-01"), D("2016-02-24")) is ValidityStatus.NOT_KNOWN


def test_never_in_force() -> None:
    timeline = ValidityTimeline.single(D("2025-06-01"), Interval(D("2026-01-01"))).revise(
        D("2025-09-01"), None
    )
    assert timeline.status(D("2026-02-01"), D("2025-08-31")) is ValidityStatus.IN_FORCE
    assert timeline.status(D("2026-02-01"), D("2025-09-01")) is ValidityStatus.NEVER_IN_FORCE


def test_revise_is_idempotent() -> None:
    timeline = kyc_md_2016()
    assert timeline.revise(D("2026-01-01"), Interval(ISSUED, CONSOLIDATION)) is timeline


def test_same_day_revision_replaces_and_collapses() -> None:
    base = ValidityTimeline.single(ISSUED, Interval(ISSUED))
    changed = base.revise(CONSOLIDATION, Interval(ISSUED, CONSOLIDATION))
    corrected = changed.revise(CONSOLIDATION, Interval(ISSUED, D("2026-01-01")))
    assert corrected.revisions == (
        Revision(ISSUED, Interval(ISSUED)),
        Revision(CONSOLIDATION, Interval(ISSUED, D("2026-01-01"))),
    )
    # Reverting on the same day leaves no redundant revision behind.
    assert changed.revise(CONSOLIDATION, Interval(ISSUED)) == base


def test_knowledge_cannot_be_back_dated() -> None:
    with pytest.raises(ValueError, match="back-date"):
        kyc_md_2016().revise(D("2020-01-01"), None)


def test_constructor_enforces_canonical_order() -> None:
    with pytest.raises(ValueError, match="at least one"):
        ValidityTimeline(())
    with pytest.raises(ValueError, match="strictly increasing"):
        ValidityTimeline(
            (Revision(CONSOLIDATION, Interval(ISSUED)), Revision(ISSUED, None)),
        )
    with pytest.raises(ValueError, match="redundant"):
        ValidityTimeline(
            (Revision(ISSUED, Interval(ISSUED)), Revision(CONSOLIDATION, Interval(ISSUED))),
        )
