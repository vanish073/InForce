"""Frozen external ground truth: the eCFR version index of 31 CFR Chapter X (EVALUATION §3.1).

Two files under ``eval/ground_truth/``:

* ``ecfr_31_chX_versions.jsonl``: one canonical JSON record per section version, sorted by
  (section, date, issue_date). Never edited by hand.
* ``ecfr_31_chX_versions.meta.json``: where it came from (endpoint, parts, freshness, the sha256 of
  every raw API response), when it was frozen, its counts, and the sha256 of the records file.

``verify`` re-checks all of it offline, so CI can prove the labels have not changed.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from inforce.ingest import ecfr
from inforce.ingest.corpus import summarise
from inforce.ingest.ecfr import SectionVersion, TitleStatus
from inforce.ingest.store import canonical_json, sha256_hex

NAME = "ecfr_31_chX_versions"
LICENCE = "US Government work, not subject to copyright in the US (17 U.S.C. 105)"


class GroundTruthError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class GroundTruth:
    versions: tuple[SectionVersion, ...]
    meta: dict[str, Any]


def paths(directory: Path) -> tuple[Path, Path]:
    return directory / f"{NAME}.jsonl", directory / f"{NAME}.meta.json"


def render(
    versions: Sequence[SectionVersion],
    status: TitleStatus,
    *,
    parts: Sequence[str],
    raw_responses: Mapping[str, str],
    frozen_on: date,
) -> tuple[bytes, bytes]:
    """The two files' bytes. Deterministic: the same inputs always give the same bytes."""
    ordered = sorted(versions, key=lambda v: v.sort_key)
    records = "".join(canonical_json(v.to_record()) + "\n" for v in ordered).encode("utf-8")
    meta = {
        "name": NAME,
        "description": (
            "Every version of every section of 31 CFR Chapter X in the eCFR Versioner API. "
            "date is valid time (the version takes effect), issue_date is knowledge time "
            "(eCFR published it). Placeholder and removed versions are kept as they are."
        ),
        "source": {
            "api": "eCFR Versioner API",
            "endpoint": f"{ecfr.BASE}/versions/title-{ecfr.TITLE}.json?part={{part}}",
            "parts": list(parts),
            "licence": LICENCE,
        },
        "title_status": {
            "latest_amended_on": status.latest_amended_on.isoformat(),
            "latest_issue_date": status.latest_issue_date.isoformat(),
            "up_to_date_as_of": status.up_to_date_as_of.isoformat(),
        },
        "raw_responses_sha256": dict(sorted(raw_responses.items())),
        "frozen_on": frozen_on.isoformat(),
        "counts": summarise(ordered),
        "records_sha256": sha256_hex(records),
    }
    return records, (json.dumps(meta, indent=2, sort_keys=True) + "\n").encode("utf-8")


def write(directory: Path, records: bytes, meta: bytes, *, overwrite: bool = False) -> bool:
    """Write both files. Returns False if they already hold exactly this content.

    Refuses to replace a different frozen ground truth unless ``overwrite`` is set: labels change
    only through a deliberate, reviewed refreeze.
    """
    records_path, meta_path = paths(directory)
    if records_path.exists() and meta_path.exists():
        if records_path.read_bytes() == records and meta_path.read_bytes() == meta:
            return False
        if not overwrite:
            raise GroundTruthError(
                f"{records_path} already holds a different frozen ground truth; "
                "refreezing needs overwrite=True and a reviewed commit"
            )
    directory.mkdir(parents=True, exist_ok=True)
    records_path.write_bytes(records)
    meta_path.write_bytes(meta)
    return True


def load(directory: Path) -> GroundTruth:
    """Load and fully verify the frozen ground truth (no network)."""
    records_path, meta_path = paths(directory)
    raw = records_path.read_bytes()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if sha256_hex(raw) != meta.get("records_sha256"):
        raise GroundTruthError("records file does not match records_sha256 in the metadata")
    parts = set(meta["source"]["parts"])
    versions = []
    for number, line in enumerate(raw.decode("utf-8").splitlines(), 1):
        record = json.loads(line)
        if canonical_json(record) != line:
            raise GroundTruthError(f"line {number} is not in canonical form")
        version = SectionVersion.from_record(record)
        if version.part not in parts:
            raise GroundTruthError(f"line {number}: part {version.part} is not a frozen part")
        versions.append(version)
    if [v.sort_key for v in versions] != sorted(v.sort_key for v in versions):
        raise GroundTruthError("records are not sorted by (section, date, issue_date)")
    if summarise(versions) != meta["counts"]:
        raise GroundTruthError("record counts do not match the metadata")
    return GroundTruth(tuple(versions), meta)
