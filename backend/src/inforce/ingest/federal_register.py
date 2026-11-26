"""Federal Register API adapter: URLs and strict parsers (SOURCES.md §3)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from typing import Any
from urllib.parse import urlencode

BASE = "https://www.federalregister.gov/api/v1"
FINCEN = "financial-crimes-enforcement-network"
# API document types (`conditions[type][]`) and the `type` label each one returns.
DOC_TYPES: dict[str, str] = {"RULE": "Rule", "PRORULE": "Proposed Rule"}
FIELDS: tuple[str, ...] = (
    "action",
    "cfr_references",
    "citation",
    "correction_of",
    "document_number",
    "effective_on",
    "full_text_xml_url",
    "publication_date",
    "title",
    "type",
)
PER_PAGE = 100


def documents_url(doc_type: str, *, agency: str = FINCEN, per_page: int = PER_PAGE) -> str:
    """First page of an agency's documents of one type, oldest first (a stable order)."""
    if doc_type not in DOC_TYPES:
        raise ValueError(f"unsupported document type {doc_type!r}")
    params: list[tuple[str, str]] = [
        ("conditions[agencies][]", agency),
        ("conditions[type][]", doc_type),
        ("order", "oldest"),
        ("per_page", str(per_page)),
    ]
    params += [("fields[]", name) for name in FIELDS]
    return f"{BASE}/documents.json?{urlencode(params)}"


def part_documents_url(doc_type: str, part: str, *, per_page: int = PER_PAGE) -> str:
    """First page of every document of one type that the API files under a part of title 31.

    The agency listing alone misses rules that change Chapter X: the API tags some only with
    "Treasury Department" (2020-20325, the CIP/AML/CDD rule for banks lacking a federal functional
    regulator; 2018-05550, a Treasury-wide penalty adjustment; 2025-06353). SOURCES.md §3.
    """
    if doc_type not in DOC_TYPES:
        raise ValueError(f"unsupported document type {doc_type!r}")
    if not (part.isdigit() and len(part) == 4):
        raise ValueError(f"not a Chapter X part number: {part!r}")
    params: list[tuple[str, str]] = [
        ("conditions[cfr][title]", "31"),
        ("conditions[cfr][part]", part),
        ("conditions[type][]", doc_type),
        ("order", "oldest"),
        ("per_page", str(per_page)),
    ]
    params += [("fields[]", name) for name in FIELDS]
    return f"{BASE}/documents.json?{urlencode(params)}"


@dataclass(frozen=True, slots=True)
class CfrReference:
    title: str
    part: str


@dataclass(frozen=True, slots=True)
class FrDocument:
    document_number: str
    citation: str | None
    title: str
    type: str
    action: str | None
    publication_date: date
    effective_on: date | None
    cfr_references: tuple[CfrReference, ...]
    full_text_xml_url: str | None
    correction_of: str | None

    def to_record(self) -> dict[str, Any]:
        return {
            "document_number": self.document_number,
            "citation": self.citation,
            "title": self.title,
            "type": self.type,
            "action": self.action,
            "publication_date": self.publication_date.isoformat(),
            "effective_on": None if self.effective_on is None else self.effective_on.isoformat(),
            "cfr_references": [{"title": r.title, "part": r.part} for r in self.cfr_references],
            "full_text_xml_url": self.full_text_xml_url,
            "correction_of": self.correction_of,
        }


@dataclass(frozen=True, slots=True)
class DocumentsPage:
    documents: tuple[FrDocument, ...]
    count: int  # total matching documents across all pages
    next_page_url: str | None


def parse_documents_page(data: bytes, doc_type: str) -> DocumentsPage:
    """Parse one listing page, checking every document has the requested type."""
    expected_type = DOC_TYPES[doc_type]
    payload = json.loads(data)
    if not isinstance(payload, dict) or not isinstance(payload.get("count"), int):
        raise ValueError("documents listing: expected an object with an integer 'count'")
    results = payload.get("results", [])  # the API omits 'results' when count is 0
    if not isinstance(results, list):
        raise ValueError("documents listing: 'results' must be a list")
    documents = []
    for row in results:
        if not isinstance(row, dict):
            raise ValueError("documents listing: every result must be an object")
        if row.get("type") != expected_type:
            raise ValueError(
                f"document {row.get('document_number')} has type {row.get('type')!r}, "
                f"expected {expected_type!r}: the query filter was not applied"
            )
        documents.append(_parse_document(row))
    next_url = payload.get("next_page_url")
    if next_url is not None and not isinstance(next_url, str):
        raise ValueError("documents listing: 'next_page_url' must be a string or null")
    return DocumentsPage(tuple(documents), payload["count"], next_url)


def _parse_document(row: dict[str, Any]) -> FrDocument:
    number = row.get("document_number")
    title = row.get("title")
    if not isinstance(number, str) or not number or not isinstance(title, str):
        raise ValueError(f"document without a number or title: {row}")
    references = []
    for ref in row.get("cfr_references") or []:
        if not isinstance(ref, dict) or ref.get("title") is None:
            raise ValueError(f"bad cfr_references entry in {number}: {ref!r}")
        part = ref.get("part")
        references.append(CfrReference(str(ref["title"]), "" if part is None else str(part)))
    return FrDocument(
        document_number=number,
        citation=_optional_str(row, "citation"),
        title=title,
        type=str(row["type"]),
        action=_optional_str(row, "action"),
        publication_date=date.fromisoformat(str(row["publication_date"])),
        effective_on=_optional_date(row, "effective_on"),
        cfr_references=tuple(references),
        full_text_xml_url=_optional_str(row, "full_text_xml_url"),
        correction_of=_optional_str(row, "correction_of"),
    )


def _optional_str(row: dict[str, Any], key: str) -> str | None:
    value = row.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError(f"field {key!r} of {row.get('document_number')} must be a string")
    return value


def _optional_date(row: dict[str, Any], key: str) -> date | None:
    value = _optional_str(row, key)
    return None if value is None else date.fromisoformat(value)
