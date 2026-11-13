"""The committed ground truth is intact, matches the recorded API responses, and cannot drift."""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

import pytest

from inforce.eval import ground_truth
from inforce.ingest import ecfr
from inforce.ingest.store import sha256_hex
from tests.ingest.api_fixtures import FIXTURES, fixture_bytes, provenance

COMMITTED = Path(__file__).resolve().parents[3] / "eval" / "ground_truth"


def test_committed_ground_truth_verifies_offline() -> None:
    truth = ground_truth.load(COMMITTED)
    assert truth.meta["counts"] == {
        "versions": 404,
        "sections": 294,
        "amendment_dates": 45,
        "distinct_section_dates": 357,
        "removed": 1,
    }
    assert truth.meta["frozen_on"] == "2026-11-13"
    assert truth.meta["title_status"]["up_to_date_as_of"] == "2026-11-10"
    assert truth.meta["source"]["parts"] == list(ecfr.CHAPTER_X_PARTS)


def test_ground_truth_was_built_from_the_recorded_responses() -> None:
    """Each frozen part's raw response hash equals the committed fixture's hash."""
    truth = ground_truth.load(COMMITTED)
    recorded = {entry["url"]: entry["sha256"] for entry in provenance().values()}
    for part in ecfr.CHAPTER_X_PARTS:
        url = ecfr.versions_url(part)
        assert truth.meta["raw_responses_sha256"][url] == recorded[url]


def test_rendering_from_fixtures_reproduces_the_committed_files() -> None:
    truth = ground_truth.load(COMMITTED)
    versions = []
    raw = {}
    for part in ecfr.CHAPTER_X_PARTS:
        data = fixture_bytes(f"ecfr/versions_part_{part}.json")
        raw[ecfr.versions_url(part)] = sha256_hex(data)
        versions += ecfr.parse_versions(data, part)
    status = ecfr.parse_title_status(fixture_bytes("ecfr/titles.json"))
    records, meta = ground_truth.render(
        versions,
        status,
        parts=ecfr.CHAPTER_X_PARTS,
        raw_responses=raw,
        frozen_on=date.fromisoformat(truth.meta["frozen_on"]),
    )
    records_path, meta_path = ground_truth.paths(COMMITTED)
    assert records == records_path.read_bytes()
    assert meta == meta_path.read_bytes()


def test_fixtures_match_their_provenance() -> None:
    for name, entry in provenance().items():
        assert sha256_hex((FIXTURES / name).read_bytes()) == entry["sha256"], name


def _copy(tmp_path: Path) -> Path:
    target = tmp_path / "gt"
    shutil.copytree(COMMITTED, target)
    return target


def test_tampering_is_detected(tmp_path: Path) -> None:
    copy = _copy(tmp_path)
    records_path, _ = ground_truth.paths(copy)
    lines = records_path.read_text().splitlines(keepends=True)
    records_path.write_text("".join(lines[:-1]))  # drop one version
    with pytest.raises(ground_truth.GroundTruthError, match="records_sha256"):
        ground_truth.load(copy)


def test_refreezing_different_content_needs_overwrite(tmp_path: Path) -> None:
    copy = _copy(tmp_path)
    records_path, meta_path = ground_truth.paths(copy)
    same = (records_path.read_bytes(), meta_path.read_bytes())
    assert ground_truth.write(copy, *same) is False  # identical: nothing to do
    with pytest.raises(ground_truth.GroundTruthError, match="overwrite"):
        ground_truth.write(copy, b"{}\n", same[1])
    assert ground_truth.write(copy, b"{}\n", same[1], overwrite=True) is True
