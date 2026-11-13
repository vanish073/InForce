"""Bitemporal validity: *when a rule is in force* versus *when InForce learned it*.

Each clause version carries a timeline of revisions. A revision says: "from ``recorded_at`` on, our
best knowledge is that this clause is in force during ``valid``". A later circular adds a new
revision. It does not rewrite the old one. This is what keeps the replay benchmark honest. A
question asked "as of 2019-03-01, known at 2019-03-01" sees the 2019 state of knowledge, even though
the database already holds an amendment published in 2020.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from itertools import pairwise

from inforce.domain.interval import Interval, require_date


class ValidityStatus(StrEnum):
    """Where a clause version stands for a given ``(as_of, known_at)`` question."""

    IN_FORCE = "in_force"
    NOT_YET_EFFECTIVE = "not_yet_effective"
    NO_LONGER_IN_FORCE = "no_longer_in_force"
    NEVER_IN_FORCE = "never_in_force"
    NOT_KNOWN = "not_known"


@dataclass(frozen=True, slots=True)
class Revision:
    """Our knowledge about a clause version's validity, starting on ``recorded_at``.

    ``valid is None`` records that the clause is known never to have been in force (for example,
    withdrawn before its effective date).
    """

    recorded_at: date
    valid: Interval | None

    def __post_init__(self) -> None:
        require_date(self.recorded_at, "recorded_at")


@dataclass(frozen=True, slots=True)
class ValidityTimeline:
    """Revisions in strictly increasing ``recorded_at`` order."""

    revisions: tuple[Revision, ...]

    def __post_init__(self) -> None:
        if not self.revisions:
            raise ValueError("a validity timeline needs at least one revision")
        for earlier, later in pairwise(self.revisions):
            if later.recorded_at <= earlier.recorded_at:
                raise ValueError(
                    "revisions must have strictly increasing recorded_at: "
                    f"{earlier.recorded_at} then {later.recorded_at}"
                )
            if later.valid == earlier.valid:
                # Canonical form: a revision must change something. This keeps equality checks
                # meaningful and makes re-running the derivation idempotent.
                raise ValueError(f"redundant revision on {later.recorded_at}: validity unchanged")

    @classmethod
    def single(cls, recorded_at: date, valid: Interval | None) -> ValidityTimeline:
        """A timeline with one revision."""
        return cls((Revision(recorded_at, valid),))

    @property
    def current(self) -> Revision:
        """The latest revision: what we know today."""
        return self.revisions[-1]

    def revision_at(self, known_at: date) -> Revision | None:
        """The revision in effect at knowledge time ``known_at``, or ``None`` if not yet known."""
        require_date(known_at, "known_at")
        index = bisect_right([r.recorded_at for r in self.revisions], known_at)
        return self.revisions[index - 1] if index else None

    def status(self, as_of: date, known_at: date) -> ValidityStatus:
        """Classify the clause version for a question about ``as_of``, asked at ``known_at``."""
        require_date(as_of, "as_of")
        revision = self.revision_at(known_at)
        if revision is None:
            return ValidityStatus.NOT_KNOWN
        if revision.valid is None:
            return ValidityStatus.NEVER_IN_FORCE
        if revision.valid.contains(as_of):
            return ValidityStatus.IN_FORCE
        if as_of < revision.valid.start:
            return ValidityStatus.NOT_YET_EFFECTIVE
        return ValidityStatus.NO_LONGER_IN_FORCE

    def in_force(self, as_of: date, known_at: date) -> bool:
        """True when, with knowledge as of ``known_at``, the clause is in force on ``as_of``."""
        return self.status(as_of, known_at) is ValidityStatus.IN_FORCE

    def revise(self, recorded_at: date, valid: Interval | None) -> ValidityTimeline:
        """Return a timeline with new knowledge recorded on ``recorded_at``.

        * Knowledge cannot be back-dated, so ``recorded_at`` before the latest revision raises.
        * A second revision on the same day replaces that day's revision (end-of-day state).
        * Recording the same interval again changes nothing (idempotent re-runs).
        """
        require_date(recorded_at, "recorded_at")
        latest = self.current
        if recorded_at < latest.recorded_at:
            raise ValueError(
                f"cannot back-date knowledge: {recorded_at} is before {latest.recorded_at}"
            )
        if valid == latest.valid:
            return self
        revision = Revision(recorded_at, valid)
        if recorded_at == latest.recorded_at:
            if len(self.revisions) > 1 and self.revisions[-2].valid == valid:
                return ValidityTimeline(self.revisions[:-1])
            return ValidityTimeline((*self.revisions[:-1], revision))
        return ValidityTimeline((*self.revisions, revision))
