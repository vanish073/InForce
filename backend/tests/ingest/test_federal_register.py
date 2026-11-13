from __future__ import annotations

import json

import pytest

from inforce.ingest import federal_register as fr
from inforce.ingest.corpus import fr_kind
from inforce.ingest.fetcher import DEFAULT_ALLOW_LIST
from tests.ingest.api_fixtures import fixture_bytes


def page(doc_type: str) -> fr.DocumentsPage:
    return fr.parse_documents_page(fixture_bytes(f"fr/documents_{doc_type}.json"), doc_type)


def test_listings_hold_every_fincen_rule_and_proposed_rule() -> None:
    rules, proposed = page("RULE"), page("PRORULE")
    assert (rules.count, len(rules.documents), rules.next_page_url) == (78, 78, None)
    assert (proposed.count, len(proposed.documents), proposed.next_page_url) == (68, 68, None)
    assert all(d.type == "Rule" for d in rules.documents)
    assert all(fr_kind(d) == "proposed_rule" for d in proposed.documents)


def test_documents_in_sources_md_parse_as_recorded() -> None:
    by_number = {d.document_number: d for d in page("RULE").documents}
    interim = by_number["2025-05199"]
    assert interim.citation == "90 FR 13688"
    assert interim.publication_date.isoformat() == "2025-03-26"
    assert interim.effective_on is not None
    assert interim.effective_on.isoformat() == "2025-03-26"
    assert fr_kind(interim) == "interim_final_rule"
    assert interim.full_text_xml_url is not None
    assert DEFAULT_ALLOW_LIST.allows(interim.full_text_xml_url)
    original = by_number["2022-21020"]
    assert (original.publication_date.isoformat(), str(original.effective_on)) == (
        "2022-09-30",
        "2024-01-01",
    )
    assert by_number["2024-23920"].effective_on is None  # no effective date in the API


def test_type_check_catches_an_ignored_filter() -> None:
    with pytest.raises(ValueError, match="filter was not applied"):
        fr.parse_documents_page(fixture_bytes("fr/documents_RULE.json"), "PRORULE")


def test_empty_listing_without_results_key() -> None:
    empty = fr.parse_documents_page(json.dumps({"count": 0}).encode(), "RULE")
    assert empty.documents == ()
    assert empty.next_page_url is None


def test_documents_url_is_allowed_and_ordered() -> None:
    url = fr.documents_url("RULE")
    assert DEFAULT_ALLOW_LIST.allows(url)
    assert "order=oldest" in url
    with pytest.raises(ValueError, match="unsupported"):
        fr.documents_url("NOTICE")
