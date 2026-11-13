from __future__ import annotations

import pytest

from inforce.domain.ids import ID_HEX_LENGTH, clause_version_id, normalize_text, stable_id, text_sha
from inforce.domain.model import ClauseRef, EdgeStatus, EdgeType

KYC_MD = "rbi:DBR.AML.BC.No.81/14.01.001/2015-16"


def test_normalize_text_folds_pdf_artifacts() -> None:
    # Escapes keep the test input visible: U+00A0 no-break space, U+FB01 "fi" ligature.
    raw = "  Customer\u00a0Due  Diligence\n\t\ufb01le "
    assert normalize_text(raw) == "Customer Due Diligence file"


def test_normalize_text_removes_invisible_format_characters() -> None:
    raw = "Know\u200b Your\ufeff Cus\u00adtomer\u2060s"
    assert normalize_text(raw) == "Know Your Customers"
    assert normalize_text("\u0915\u094d\u200d") == "\u0915\u094d\u200d"  # ZWJ kept (Devanagari)


def test_normalize_text_is_idempotent() -> None:
    raw = " a\u00a0\u00a0b\ufb01\u200b \n"
    assert normalize_text(normalize_text(raw)) == normalize_text(raw)


def test_text_sha_ignores_layout_but_not_content() -> None:
    assert text_sha("periodic  updation\n of KYC") == text_sha("periodic updation of KYC")
    assert text_sha("once in two years") != text_sha("once in ten years")
    assert text_sha("KYC") != text_sha("kyc")  # case can carry meaning; it is kept


def test_stable_id_is_deterministic_and_unambiguous() -> None:
    first = stable_id("clause_version", "a", "bc")
    assert first == stable_id("clause_version", "a", "bc")
    assert len(first) == ID_HEX_LENGTH
    assert first != stable_id("clause_version", "ab", "c")
    assert first != stable_id("edge", "a", "bc")


@pytest.mark.parametrize(
    ("parts", "message"),
    [(("",), "namespace must be non-empty"), (("ns", "a\x1fb"), "unit separator")],
)
def test_stable_id_rejects_bad_parts(parts: tuple[str, ...], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        stable_id(*parts)


def test_clause_version_id_changes_with_text() -> None:
    v1 = clause_version_id(KYC_MD, "38(a)", text_sha("every two years"))
    v2 = clause_version_id(KYC_MD, "38(a)", text_sha("every two  years"))
    v3 = clause_version_id(KYC_MD, "38(a)", text_sha("every three years"))
    assert v1.startswith("cv_")
    assert v1 == v2
    assert v1 != v3


def test_edge_vocabulary() -> None:
    assert not EdgeType.REFERENCES.changes_validity
    assert EdgeType.WITHDRAWS.changes_validity
    assert EdgeType.AMENDS_SUBSTITUTE.requires_clause_target
    assert not EdgeType.SUPERSEDES.requires_clause_target
    assert {s for s in EdgeStatus if s.counts_for_derivation} == {
        EdgeStatus.ASSERTED,
        EdgeStatus.APPROVED,
    }


def test_clause_ref_round_trip() -> None:
    clause = ClauseRef(KYC_MD, "4.1(a)(ii)")
    assert str(clause) == f"{KYC_MD}#4.1(a)(ii)"
    assert ClauseRef.parse(str(clause)) == clause
    whole = ClauseRef.parse(KYC_MD)
    assert whole.is_document
    assert str(whole) == KYC_MD


@pytest.mark.parametrize(
    ("doc_id", "path", "message"),
    [("", None, "invalid doc_id"), ("a#b", None, "invalid doc_id"), (KYC_MD, "  ", "non-blank")],
)
def test_clause_ref_validation(doc_id: str, path: str | None, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        ClauseRef(doc_id, path)


def test_clause_ref_parse_rejects_empty_path() -> None:
    with pytest.raises(ValueError, match="non-blank"):
        ClauseRef.parse(f"{KYC_MD}#")
