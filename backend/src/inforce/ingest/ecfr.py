"""eCFR Versioner API adapter: URLs and strict parsers (SOURCES.md §2).

The parsers fail loudly. The ground truth is built from them, so an unexpected response shape must
stop the pipeline instead of silently producing wrong labels.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass
from typing import Any

BASE = "https://www.ecfr.gov/api/versioner/v1"
TITLE = "31"
CHAPTER = "X"
# The non-reserved parts of 31 CFR Chapter X, from the structure endpoint on 2026-11-06.
CHAPTER_X_PARTS: tuple[str, ...] = (
    "1010", "1020", "1021", "1022", "1023", "1024", "1025", "1026",
    "1027", "1028", "1029", "1030", "1031", "1032", "1060",
)  # fmt: skip

_PART = re.compile(r"\d{4}")
_SECTION = re.compile(r"(\d{4})\.(\d+)([a-z]?)")
# eCFR lists runs of reserved sections as one entry, e.g. "1022.610-1022.670" (SOURCES.md §2.4).
_RANGE = re.compile(r"(\d{4}\.\d+[a-z]?)-(\d{4}\.\d+[a-z]?)")


def titles_url() -> str:
    return f"{BASE}/titles.json"


def versions_url(part: str) -> str:
    _check_part(part)
    return f"{BASE}/versions/title-{TITLE}.json?part={part}"


def structure_url(day: dt.date) -> str:
    return f"{BASE}/structure/{day.isoformat()}/title-{TITLE}.json"


def full_section_url(day: dt.date, part: str, section: str) -> str:
    """Point-in-time XML of one section as it stood on ``day`` (needs a compressed response)."""
    _check_part(part)
    if not _SECTION.fullmatch(section) or not section.startswith(f"{part}."):
        raise ValueError(f"section {section!r} is not in part {part}")
    return f"{BASE}/full/{day.isoformat()}/title-{TITLE}.xml?part={part}&section={section}"


def is_section_range(identifier: str) -> bool:
    """True for a reserved run of sections such as ``1022.610-1022.670``."""
    return _RANGE.fullmatch(identifier) is not None


def section_sort_key(identifier: str) -> tuple[int, int, str, int]:
    """Numeric order of section identifiers; a range sorts at its first section, after it."""
    range_match = _RANGE.fullmatch(identifier)
    first = range_match.group(1) if range_match else identifier
    match = _SECTION.fullmatch(first)
    if match is None or (range_match and not _SECTION.fullmatch(range_match.group(2))):
        raise ValueError(f"not a section identifier: {identifier!r}")
    return (int(match.group(1)), int(match.group(2)), match.group(3), 1 if range_match else 0)


def _check_part(part: str) -> None:
    if not _PART.fullmatch(part):
        raise ValueError(f"not a CFR part number: {part!r}")


@dataclass(frozen=True, slots=True)
class TitleStatus:
    number: str
    latest_amended_on: dt.date
    latest_issue_date: dt.date
    up_to_date_as_of: dt.date


def parse_title_status(data: bytes, title: str = TITLE) -> TitleStatus:
    payload = _json_object(data, "titles.json")
    for entry in _list(payload, "titles"):
        if str(entry.get("number")) == title:
            return TitleStatus(
                number=title,
                latest_amended_on=_date(entry, "latest_amended_on"),
                latest_issue_date=_date(entry, "latest_issue_date"),
                up_to_date_as_of=_date(entry, "up_to_date_as_of"),
            )
    raise ValueError(f"title {title} not found in titles.json")


@dataclass(frozen=True, slots=True)
class SectionVersion:
    """One row of the versions index: a section as of ``date``, published on ``issue_date``."""

    identifier: str
    part: str
    subpart: str | None
    name: str
    date: dt.date  # valid time: the version takes effect in eCFR on this day
    issue_date: dt.date  # knowledge time: eCFR published this version on this day
    substantive: bool
    removed: bool

    def to_record(self) -> dict[str, Any]:
        return {
            "identifier": self.identifier,
            "part": self.part,
            "subpart": self.subpart,
            "name": self.name,
            "date": self.date.isoformat(),
            "issue_date": self.issue_date.isoformat(),
            "substantive": self.substantive,
            "removed": self.removed,
        }

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> SectionVersion:
        subpart = record.get("subpart")
        return cls(
            identifier=str(record["identifier"]),
            part=str(record["part"]),
            subpart=None if subpart is None else str(subpart),
            name=str(record["name"]),
            date=dt.date.fromisoformat(str(record["date"])),
            issue_date=dt.date.fromisoformat(str(record["issue_date"])),
            substantive=bool(record["substantive"]),
            removed=bool(record["removed"]),
        )

    @property
    def sort_key(self) -> tuple[tuple[int, int, str, int], dt.date, dt.date]:
        return (section_sort_key(self.identifier), self.date, self.issue_date)


def parse_versions(data: bytes, part: str) -> list[SectionVersion]:
    """Parse ``versions/title-31.json?part=P``, checking that every row belongs to part ``P``.

    The check matters: the endpoint silently ignores filters it does not support (``chapter=X``
    returns all of title 31), so a wrong query would otherwise look like valid data.
    """
    _check_part(part)
    payload = _json_object(data, f"versions part {part}")
    meta = payload.get("meta", {})
    if isinstance(meta, dict) and str(meta.get("total_pages", "1")) not in ("1", "None"):
        raise ValueError(f"versions for part {part} are paginated; pagination is not supported")
    versions: list[SectionVersion] = []
    for row in _list(payload, "content_versions"):
        if str(row.get("title")) != TITLE or str(row.get("part")) != part:
            raise ValueError(
                f"versions for part {part} contain a row from title {row.get('title')} "
                f"part {row.get('part')}: the query filter was not applied"
            )
        if row.get("type") != "section":
            raise ValueError(f"unexpected version type {row.get('type')!r} in part {part}")
        if row.get("date") != row.get("amendment_date"):
            raise ValueError(f"date and amendment_date differ for {row.get('identifier')}")
        identifier = str(row["identifier"])
        section_sort_key(identifier)  # validates the identifier
        subpart = row.get("subpart")
        versions.append(
            SectionVersion(
                identifier=identifier,
                part=part,
                subpart=None if subpart is None else str(subpart),
                name=str(row["name"]),
                date=_date(row, "date"),
                issue_date=_date(row, "issue_date"),
                substantive=_bool(row, "substantive"),
                removed=_bool(row, "removed"),
            )
        )
    return sorted(versions, key=lambda v: v.sort_key)


# -- small strict JSON helpers ------------------------------------------------------------------


def _json_object(data: bytes, what: str) -> dict[str, Any]:
    payload = json.loads(data)
    if not isinstance(payload, dict):
        raise ValueError(f"{what}: expected a JSON object")
    return payload


def _list(payload: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = payload.get(key)
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError(f"expected a list of objects under {key!r}")
    return value


def _date(row: dict[str, Any], key: str) -> dt.date:
    value = row.get(key)
    if not isinstance(value, str):
        raise ValueError(f"missing date field {key!r} in {row.get('identifier', row)}")
    return dt.date.fromisoformat(value)


def _bool(row: dict[str, Any], key: str) -> bool:
    value = row.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"field {key!r} must be a boolean, got {value!r}")
    return value
