"""Response models of the read API. They are the contract the workbench's TypeScript types mirror.

Rows come from the store (``store.records`` shapes); the ``from_row`` constructors pick the
fields the API exposes. Validity is not a field of these source rows: the derived rows carry it
(ADR-017), and the read tools (`/api/tools/*`) serve them.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ErrorDetail(_Model):
    code: str
    message: str


class ErrorBody(_Model):
    error: ErrorDetail


class CfrRef(_Model):
    title: str
    part: str
    section: str | None = None


class Source(_Model):
    url: str | None
    sha256: str | None
    content_type: str | None


class Anomaly(_Model):
    kind: str
    block: int
    path: str
    detail: str


class Quality(_Model):
    chars: int
    coverage: float
    in_paragraphs: float
    clauses: int
    max_depth: int
    empty_clauses: int
    anomalies: dict[str, int]
    text_preserved: bool
    placeholder: bool


class ParseInfo(_Model):
    status: str  # parsed | no_text | failed
    error: str | None
    placeholder: bool
    text_preserved: bool | None
    quality: Quality | None
    anomalies: list[Anomaly]


class EcfrDetails(_Model):
    part: str
    subpart: str | None
    version_date: str
    issue_dates: list[str]
    substantive: bool | None
    removed: bool | None
    reserved_range: bool | None
    heading: str | None


class FrDetails(_Model):
    document_number: str
    type: str | None
    action: str | None
    effective_on: str | None
    correction_of: str | None
    dates_statement: str | None
    action_statement: str | None
    rin: str | None
    regtext_parts: list[str]
    amendatory_instructions: int | None
    quoted_sections: list[str]
    first_page: int | None
    last_page: int | None


class DocumentSummary(_Model):
    id: str
    source_kind: str
    kind: str
    citation: str | None
    title: str
    published_on: str | None
    effective_from: str | None
    effective_basis: str | None
    version_label: str | None
    lineage_id: str
    parse_status: str
    placeholder: bool
    clause_count: int
    anomaly_count: int

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> DocumentSummary:
        parse = row["parse"]
        quality = parse.get("quality") or {}
        return cls(
            id=row["_id"],
            source_kind=row["source_kind"],
            kind=row["kind"],
            citation=row.get("citation"),
            title=row.get("title") or "",
            published_on=row.get("published_on"),
            effective_from=row.get("effective_from"),
            effective_basis=row.get("effective_basis"),
            version_label=row.get("version_label"),
            lineage_id=row["lineage_id"],
            parse_status=parse["status"],
            placeholder=bool(parse.get("placeholder")),
            clause_count=int(quality.get("clauses", 0)),
            anomaly_count=len(parse.get("anomalies") or []),
        )


class Document(DocumentSummary):
    cfr_refs: list[CfrRef]
    source: Source
    ecfr: EcfrDetails | None
    fr: FrDetails | None
    parse: ParseInfo

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> Document:
        summary = DocumentSummary.from_row(row).model_dump()
        fr = row.get("fr")
        if fr is not None:
            fr = {k: v for k, v in fr.items() if k != "cfr_references"}  # in cfr_refs already
        parse = {k: v for k, v in row["parse"].items() if k != "text_sha"}
        return cls(
            **summary,
            cfr_refs=[CfrRef(**ref) for ref in row.get("cfr_refs") or []],
            source=Source(**row["source"]),
            ecfr=EcfrDetails(**row["ecfr"]) if row.get("ecfr") else None,
            fr=FrDetails(**fr) if fr else None,
            parse=ParseInfo(**parse),
        )


class DocumentList(_Model):
    items: list[DocumentSummary]
    total: int  # matching documents, over all pages
    next_after: str | None  # pass as ``after`` for the next page; null on the last page


class Span(_Model):
    char_start: int
    char_end: int


class Clause(_Model):
    id: str
    doc_id: str
    lineage_id: str
    path: str
    kind: str
    marker: str | None
    heading: str | None
    level: int | None
    ordinal: int | None
    text: str
    text_sha: str
    parent_id: str | None
    order: int
    depth: int
    span: Span
    attrs: dict[str, Any]

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> Clause:
        return cls(
            id=row["_id"],
            doc_id=row["doc_id"],
            lineage_id=row["lineage_id"],
            path=row["path"],
            kind=row["kind"],
            marker=row.get("marker"),
            heading=row.get("heading"),
            level=row.get("level"),
            ordinal=row.get("ordinal"),
            text=row["text"],
            text_sha=row["text_sha"],
            parent_id=row.get("parent_id"),
            order=row["order"],
            depth=row["depth"],
            span=Span(**row["span"]),
            attrs=row.get("attrs") or {},
        )


class ClausePage(_Model):
    doc_id: str
    items: list[Clause]
    total: int  # clauses in the document
    offset: int
    next_offset: int | None  # null on the last page


class Counts(_Model):
    documents: int
    by_source_kind: dict[str, int]
    by_kind: dict[str, int]
    by_part: dict[str, int]


class Health(_Model):
    status: str
    documents: int
    clauses: int
