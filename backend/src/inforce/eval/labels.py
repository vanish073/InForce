"""External labels from eCFR's point-in-time texts (EVALUATION §3.2, §5).

Never from InForce's own graph: for a section and a day, the eCFR version with the latest date on
or before that day says what was in force. A placeholder version means "not yet in force"; a removed
one, "removed". Texts are compared after normalisation (whitespace, compatibility characters, and
dash style, which eCFR's XML changed in 2018: SOURCES §2.5).
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from pathlib import Path

from inforce.domain.ids import normalize_text
from inforce.parse.document import ECFR_SECTION_VERSION
from inforce.parse.run import parse_catalog
from inforce.parse.tree import Clause

_DASH = re.compile("\\s*(?:\u2014|\u2013|(?<=\\s)-(?=\\s|$))\\s*")


def norm(text: str) -> str:
    """The form every comparison uses."""
    return _DASH.sub("\u2014", normalize_text(text))


def line(clause: Clause) -> str:
    """A clause as it reads: marker and text (the unit chunks and section texts are built of)."""
    return " ".join(part for part in (clause.marker, clause.text) if part)


class Status(StrEnum):
    IN_FORCE = "in_force"
    NOT_YET_IN_FORCE = "not_yet_in_force"  # before its first version, or a placeholder
    REMOVED = "removed"
    UNKNOWN = "unknown"  # not a Chapter X section in the corpus


@dataclass(frozen=True, slots=True)
class LabelVersion:
    section: str
    day: date
    placeholder: bool
    removed: bool
    clauses: dict[str, str]  # path → normalised text (markers excluded)
    text: str  # every clause's line (marker and text), normalised, joined by spaces


@dataclass(slots=True)
class Labels:
    versions: dict[str, list[LabelVersion]] = field(default_factory=dict)

    @classmethod
    def from_data(cls, data_dir: Path) -> Labels:
        labels = cls()
        for outcome in parse_catalog(data_dir):
            record = outcome.record
            if record.get("source_kind") != ECFR_SECTION_VERSION or record.get("reserved_range"):
                continue
            section = str(record["citation"]).rsplit(" ", 1)[-1]
            day = date.fromisoformat(str(record["version_date"]))
            parsed = outcome.parsed
            clauses: dict[str, str] = {}
            lines: list[str] = []
            if parsed is not None and not record.get("removed"):
                for clause in parsed.clauses():
                    clauses[clause.path] = norm(clause.text)
                    if line(clause):
                        lines.append(line(clause))
            labels.add(LabelVersion(
                section=section, day=day, placeholder=bool(parsed and parsed.placeholder),
                removed=bool(record.get("removed")), clauses=clauses, text=norm(" ".join(lines)),
            ))  # fmt: skip
        return labels

    def add(self, version: LabelVersion) -> None:
        versions = self.versions.setdefault(version.section, [])
        versions.append(version)
        versions.sort(key=lambda v: v.day)

    def version_on(self, section: str, day: date) -> LabelVersion | None:
        versions = self.versions.get(section, [])
        index = bisect_right([v.day for v in versions], day)
        return versions[index - 1] if index else None

    def status(self, section: str, day: date) -> Status:
        if section not in self.versions:
            return Status.UNKNOWN
        version = self.version_on(section, day)
        if version is None or version.placeholder:
            return Status.NOT_YET_IN_FORCE
        if version.removed:
            return Status.REMOVED
        return Status.IN_FORCE

    def clause(self, section: str, path: str, day: date) -> str | None:
        """The normalised text of a paragraph in force on ``day`` (None: not in force then)."""
        if self.status(section, day) is not Status.IN_FORCE:
            return None
        version = self.version_on(section, day)
        assert version is not None
        return version.clauses.get(path)

    def in_force(self, section: str, text: str, day: date) -> bool:
        """``text`` (normalised) is part of the section's text in force on ``day``."""
        if self.status(section, day) is not Status.IN_FORCE:
            return False
        version = self.version_on(section, day)
        assert version is not None
        wanted = norm(text)
        return bool(wanted) and wanted in version.text

    def sections(self) -> Iterable[str]:
        return self.versions.keys()
