"""The single parse entry point for catalog records."""

from __future__ import annotations

from pathlib import Path

import pytest

from inforce.parse.document import parse_record

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "api"


def test_section_record() -> None:
    data = (FIXTURES / "ecfr" / "full" / "1010.230@2016-12-23.xml").read_bytes()
    record = {"_id": "ecfr:31/1010.230@2016-12-23", "source_kind": "ecfr_section_version",
              "citation": "31 CFR 1010.230"}  # fmt: skip
    document = parse_record(record, data)
    assert document.doc_id == record["_id"]
    assert document.text_preserved
    assert document.meta["identifier"] == "1010.230"
    assert document.root.text.startswith("§ 1010.230")


def test_fr_record_uses_the_citation_page() -> None:
    data = (FIXTURES / "fr" / "full_text" / "2025-05199.xml").read_bytes()
    record = {"_id": "fr:2025-05199", "source_kind": "fr_document", "citation": "90 FR 13688"}
    document = parse_record(record, data)
    assert document.meta["first_page"] == 13688
    assert document.text_preserved
    assert not document.placeholder


def test_text_of_another_section_is_rejected() -> None:
    data = (FIXTURES / "ecfr" / "full" / "1010.230@2016-12-23.xml").read_bytes()
    record = {"_id": "ecfr:31/1010.100@2016-12-23", "source_kind": "ecfr_section_version",
              "citation": "31 CFR 1010.100"}  # fmt: skip
    with pytest.raises(ValueError, match=r"expected § 1010\.100"):
        parse_record(record, data)


def test_unknown_source_kind_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown source_kind"):
        parse_record({"_id": "x", "source_kind": "pdf"}, b"")
