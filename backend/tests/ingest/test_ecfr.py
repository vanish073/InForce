from __future__ import annotations

import json
from datetime import date

import pytest

from inforce.ingest import ecfr
from inforce.ingest.corpus import summarise
from inforce.ingest.ecfr import SectionVersion
from inforce.ingest.fetcher import DEFAULT_ALLOW_LIST
from tests.ingest.api_fixtures import fixture_bytes

D = date.fromisoformat


def all_versions() -> list[SectionVersion]:
    versions: list[SectionVersion] = []
    for part in ecfr.CHAPTER_X_PARTS:
        versions += ecfr.parse_versions(fixture_bytes(f"ecfr/versions_part_{part}.json"), part)
    return versions


def test_title_status_from_real_response() -> None:
    status = ecfr.parse_title_status(fixture_bytes("ecfr/titles.json"))
    assert status.number == "31"
    assert status.up_to_date_as_of == D("2026-11-10")
    assert status.latest_amended_on == D("2026-11-06")


def test_chapter_x_totals_match_sources_md() -> None:
    """The numbers quoted in SOURCES.md §2, recomputed from the recorded responses."""
    versions = all_versions()
    assert summarise(versions) == {
        "versions": 404,
        "sections": 294,
        "amendment_dates": 45,
        "distinct_section_dates": 357,
        "removed": 1,
    }
    assert sum(ecfr.is_section_range(i) for i in {v.identifier for v in versions}) == 14
    assert [(v.identifier, v.date) for v in versions if v.removed] == [
        ("1010.655", D("2020-08-10"))
    ]
    assert min(v.date for v in versions) == D("2016-12-23")
    assert all(v.issue_date >= v.date for v in versions)


def test_beneficial_ownership_history_matches_sources_md() -> None:
    history = [
        (v.date.isoformat(), v.substantive) for v in all_versions() if v.identifier == "1010.380"
    ]
    assert history == [
        ("2022-09-30", True),
        ("2023-11-08", True),
        ("2023-11-30", True),
        ("2024-01-01", True),
        ("2024-01-01", False),
        ("2024-08-06", True),
        ("2024-09-04", True),
        ("2024-10-18", True),
        ("2025-03-26", True),
        ("2026-08-14", True),
    ]


def test_part_membership_check_catches_an_ignored_filter() -> None:
    with pytest.raises(ValueError, match="filter was not applied"):
        ecfr.parse_versions(fixture_bytes("ecfr/versions_part_1010.json"), "1020")


def _payload(**overrides: object) -> bytes:
    row: dict[str, object] = {
        "date": "2020-01-01",
        "amendment_date": "2020-01-01",
        "issue_date": "2020-01-02",
        "identifier": "1010.100",
        "name": "§ 1010.100 General definitions.",
        "part": "1010",
        "substantive": True,
        "removed": False,
        "subpart": "A",
        "title": "31",
        "type": "section",
    }
    row.update(overrides)
    return json.dumps({"content_versions": [row], "meta": {}}).encode()


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"type": "appendix"}, "unexpected version type"),
        ({"date": None}, "date and amendment_date differ|missing date"),
        ({"amendment_date": "2020-01-05"}, "date and amendment_date differ"),
        ({"removed": "no"}, "must be a boolean"),
        ({"identifier": "1010.x"}, "not a section identifier"),
        ({"title": "12"}, "filter was not applied"),
    ],
)
def test_parse_versions_fails_loudly(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        ecfr.parse_versions(_payload(**overrides), "1010")


def test_parse_versions_rejects_pagination() -> None:
    payload = json.dumps({"content_versions": [], "meta": {"total_pages": "11"}}).encode()
    with pytest.raises(ValueError, match="paginated"):
        ecfr.parse_versions(payload, "1010")


def test_section_order_is_numeric_and_ranges_follow_their_first_section() -> None:
    ids = ["1010.1000", "1022.610-1022.670", "1010.230", "1022.610", "1010.100", "1010.23"]
    assert sorted(ids, key=ecfr.section_sort_key) == [
        "1010.23",
        "1010.100",
        "1010.230",
        "1010.1000",
        "1022.610",
        "1022.610-1022.670",
    ]


def test_urls_are_on_the_allow_list_and_validated() -> None:
    url = ecfr.full_section_url(D("2016-12-23"), "1010", "1010.230")
    assert DEFAULT_ALLOW_LIST.allows(url)
    assert DEFAULT_ALLOW_LIST.allows(ecfr.versions_url("1031"))
    with pytest.raises(ValueError, match="not in part"):
        ecfr.full_section_url(D("2016-12-23"), "1020", "1010.230")
    with pytest.raises(ValueError, match="part number"):
        ecfr.versions_url("X")
