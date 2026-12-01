"""The derived rows in memory, and the validity mask (DESIGN §9, ADR-017).

A ``Corpus`` holds every clause version (``derived_clauses``) and section version
(``section_versions``) with its ``ValidityTimeline``. ``mask(as_of, known_at)`` is the set of clause
versions that were known at ``known_at`` and whose interval, **as known at ``known_at``**, contains
``as_of``. Every ranker scores only inside it, and every read tool checks it before returning text.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import numpy as np
import numpy.typing as npt

from inforce.domain.interval import Interval
from inforce.domain.timeline import Revision, ValidityStatus, ValidityTimeline

type Mask = npt.NDArray[np.bool_]


def parse_timeline(
    validity: Iterable[Mapping[str, Any]],
) -> tuple[ValidityTimeline, dict[date, tuple[str, ...]]]:
    revisions = []
    witnesses: dict[date, tuple[str, ...]] = {}
    for entry in validity:
        recorded = date.fromisoformat(entry["recorded_at"])
        valid = entry.get("valid")
        interval = None
        if valid is not None:
            until = valid.get("until")
            interval = Interval(
                date.fromisoformat(valid["from"]), date.fromisoformat(until) if until else None
            )
        revisions.append(Revision(recorded, interval))
        witnesses[recorded] = tuple(entry.get("witness") or ())
    return ValidityTimeline(tuple(revisions)), witnesses


@dataclass(frozen=True, slots=True)
class Clause:
    id: str
    section: str
    path: str
    lineage_id: str
    kind: str
    marker: str | None
    heading: str | None
    level: int | None
    text: str
    source: str
    timeline: ValidityTimeline
    witnesses: Mapping[date, tuple[str, ...]]

    def revision(self, known_at: date) -> Revision | None:
        return self.timeline.revision_at(known_at)

    def status(self, as_of: date, known_at: date) -> ValidityStatus:
        return self.timeline.status(as_of, known_at)

    def witness(self, known_at: date) -> tuple[str, ...]:
        revision = self.revision(known_at)
        return () if revision is None else tuple(self.witnesses.get(revision.recorded_at, ()))


@dataclass(frozen=True, slots=True)
class SectionVersion:
    id: str
    section: str
    start: date
    heading: str
    clause_ids: tuple[str, ...]
    timeline: ValidityTimeline
    witnesses: Mapping[date, tuple[str, ...]]

    def status(self, as_of: date, known_at: date) -> ValidityStatus:
        return self.timeline.status(as_of, known_at)


@dataclass(slots=True)
class Corpus:
    clauses: list[Clause]
    versions: list[SectionVersion]
    position: dict[str, int] = field(default_factory=dict)  # clause id → row
    version_by_id: dict[str, SectionVersion] = field(default_factory=dict)
    by_section: dict[str, list[SectionVersion]] = field(default_factory=dict)
    by_lineage: dict[str, list[int]] = field(default_factory=dict)
    sections: npt.NDArray[np.str_] = field(default_factory=lambda: np.array([], dtype=str))

    def __post_init__(self) -> None:
        self.position = {c.id: i for i, c in enumerate(self.clauses)}
        self.version_by_id = {v.id: v for v in self.versions}
        for version in sorted(self.versions, key=lambda v: (v.section, v.start, v.id)):
            self.by_section.setdefault(version.section, []).append(version)
        for index, clause in enumerate(self.clauses):
            self.by_lineage.setdefault(clause.lineage_id, []).append(index)
        self.sections = np.array([c.section for c in self.clauses], dtype=str)

    @classmethod
    def from_rows(
        cls, clause_rows: Iterable[Mapping[str, Any]], version_rows: Iterable[Mapping[str, Any]]
    ) -> Corpus:
        clauses = []
        for row in sorted(clause_rows, key=lambda r: str(r["_id"])):
            timeline, witnesses = parse_timeline(row["validity"])
            clauses.append(Clause(
                id=row["_id"], section=row["section"], path=row["path"],
                lineage_id=row["lineage_id"], kind=row["kind"], marker=row.get("marker"),
                heading=row.get("heading"), level=row.get("level"), text=row["text"],
                source=row.get("source") or "", timeline=timeline, witnesses=witnesses,
            ))  # fmt: skip
        versions = []
        for row in sorted(version_rows, key=lambda r: str(r["_id"])):
            timeline, witnesses = parse_timeline(row["validity"])
            versions.append(SectionVersion(
                id=row["_id"], section=row["section"], start=date.fromisoformat(row["start"]),
                heading=row.get("heading") or "", clause_ids=tuple(row["clause_ids"]),
                timeline=timeline, witnesses=witnesses,
            ))  # fmt: skip
        return cls(clauses, versions)

    # -- masks ------------------------------------------------------------------------------------

    def mask(self, as_of: date, known_at: date) -> Mask:
        """Clause versions in force on ``as_of``, as known at ``known_at``."""
        return np.fromiter(
            (c.status(as_of, known_at) is ValidityStatus.IN_FORCE for c in self.clauses),
            dtype=np.bool_, count=len(self.clauses),
        )  # fmt: skip

    def known(self, known_at: date) -> Mask:
        """Clause versions known at ``known_at`` (in force at some time, or known never to be)."""
        return np.fromiter(
            (c.revision(known_at) is not None for c in self.clauses),
            dtype=np.bool_, count=len(self.clauses),
        )  # fmt: skip

    def in_sections(self, sections: Iterable[str] | None) -> Mask:
        if sections is None:
            return np.ones(len(self.clauses), dtype=np.bool_)
        return np.isin(self.sections, list(sections))

    # -- lookups ----------------------------------------------------------------------------------

    def version_at(self, section: str, as_of: date, known_at: date) -> SectionVersion | None:
        """The section version in force on ``as_of`` as known at ``known_at`` (one at most)."""
        found = [
            v for v in self.by_section.get(section, [])
            if v.status(as_of, known_at) is ValidityStatus.IN_FORCE
        ]  # fmt: skip
        if len(found) > 1:
            raise AssertionError(f"two versions of § {section} in force on {as_of}")
        return found[0] if found else None

    def known_sections(self, known_at: date) -> set[str]:
        return {v.section for v in self.versions if v.timeline.revision_at(known_at) is not None}

    def successors(self, clause: Clause, as_of: date, known_at: date) -> list[str]:
        """Ids of what stands in a clause's place on ``as_of``: the clause versions of its lineage
        in force then (never text)."""
        return [
            self.clauses[i].id for i in self.by_lineage.get(clause.lineage_id, [])
            if self.clauses[i].status(as_of, known_at) is ValidityStatus.IN_FORCE
        ]  # fmt: skip
