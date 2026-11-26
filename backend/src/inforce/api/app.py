"""The read API (DESIGN §16.1): documents and their clause trees, for the workbench.

Routes live under ``/api``. Every error has one shape, ``{"error": {"code", "message"}}``, so the
client can act on a code instead of parsing prose.

Paging. Documents page by ``_id`` (``after`` = the last id seen). A document's clauses page by
``offset``: clause rows carry a contiguous pre-order ``order`` (0..n-1), so ``order >= offset`` is
an index range on ``(doc_id, order)``, not a skip, and the virtual viewer can fetch any window
(``scrollToIndex``) directly.

Time. ``as_of`` and ``known_at`` are part of the clause route's contract. Validity is derived
from Shift 06 on, onto the derived rows (ADR-017), and served from Shift 07. Until then the route
refuses them (``AS_OF_NOT_AVAILABLE``) rather than ignore a time filter, which would serve text
without checking that it was in force.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from inforce.api.models import (
    Clause,
    ClausePage,
    Counts,
    Document,
    DocumentList,
    DocumentSummary,
    ErrorBody,
    Health,
)
from inforce.api.web import SecurityHeaders, mount_workbench
from inforce.store.base import DocumentFilter, Store
from inforce.store.schema import CLAUSE_VERSIONS, DOCUMENTS

MAX_DOCUMENTS_PAGE = 200
MAX_CLAUSES_PAGE = 500
_ERRORS: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorBody},
    404: {"model": ErrorBody},
    422: {"model": ErrorBody},
}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def create_app(
    store: Store,
    *,
    static_dir: Path | None = None,
    on_shutdown: Callable[[], None] | None = None,
) -> FastAPI:
    """The API over ``store``; with ``static_dir`` (a workbench build) it serves the app too."""

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if on_shutdown is not None:
                on_shutdown()

    app = FastAPI(
        lifespan=lifespan,
        title="InForce",
        version="0.1.0",
        summary="Regulatory text with validity in time (read API).",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )
    app.add_middleware(GZipMiddleware, minimum_size=1000)
    app.add_middleware(SecurityHeaders)

    @app.exception_handler(ApiError)
    async def api_error(_: Request, error: ApiError) -> JSONResponse:
        return _error(error.status, error.code, error.message)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        parts = []
        for item in error.errors():
            where = ".".join(str(p) for p in item.get("loc", ()) if p not in ("query", "path"))
            parts.append(f"{where}: {item.get('msg', 'invalid')}")
        return _error(422, "VALIDATION_ERROR", "; ".join(parts) or "invalid request")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, error: StarletteHTTPException) -> JSONResponse:
        code = "NOT_FOUND" if error.status_code == 404 else f"HTTP_{error.status_code}"
        return _error(error.status_code, code, str(error.detail))

    @app.get("/api/health", response_model=Health)
    def health() -> Health:
        return Health(
            status="ok", documents=store.count(DOCUMENTS), clauses=store.count(CLAUSE_VERSIONS)
        )

    @app.get("/api/stats", response_model=Counts)
    def stats() -> Counts:
        """Document counts by source, kind and CFR part (for the list filters)."""
        by_source: Counter[str] = Counter()
        by_kind: Counter[str] = Counter()
        by_part: Counter[str] = Counter()
        after: str | None = None
        total = 0
        while True:
            rows = store.search_documents(DocumentFilter(), after=after, limit=MAX_DOCUMENTS_PAGE)
            for row in rows:
                total += 1
                by_source[row["source_kind"]] += 1
                by_kind[row["kind"]] += 1
                by_part.update({str(ref["part"]) for ref in row.get("cfr_refs") or []})
            if len(rows) < MAX_DOCUMENTS_PAGE:
                break
            after = str(rows[-1]["_id"])
        return Counts(
            documents=total,
            by_source_kind=dict(sorted(by_source.items())),
            by_kind=dict(sorted(by_kind.items())),
            by_part=dict(sorted(by_part.items())),
        )

    @app.get("/api/documents", response_model=DocumentList, responses=_ERRORS)
    def list_documents(
        source_kind: str | None = None,
        kind: str | None = None,
        part: str | None = None,
        lineage_id: str | None = None,
        q: Annotated[str | None, Query(max_length=200)] = None,
        after: str | None = None,
        limit: Annotated[int, Query(ge=1, le=MAX_DOCUMENTS_PAGE)] = 50,
    ) -> DocumentList:
        """Documents in id order. ``q`` matches the id, citation or title (case-insensitive)."""
        where = DocumentFilter(source_kind, kind, part, lineage_id, (q or "").strip() or None)
        rows = store.search_documents(where, after=after, limit=limit + 1)
        more = len(rows) > limit
        rows = rows[:limit]
        return DocumentList(
            items=[DocumentSummary.from_row(row) for row in rows],
            total=store.count_documents(where),
            next_after=str(rows[-1]["_id"]) if more and rows else None,
        )

    # Document ids contain "/" (``ecfr:31/1010.230@2016-12-23``), so they are path parameters
    # with the path converter. The more specific clause route is registered first.
    @app.get("/api/documents/{doc_id:path}/clauses", response_model=ClausePage, responses=_ERRORS)
    def document_clauses(
        doc_id: str,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=MAX_CLAUSES_PAGE)] = 200,
        path: Annotated[str | None, Query(max_length=500)] = None,
        as_of: str | None = None,
        known_at: str | None = None,
    ) -> ClausePage:
        """The document's clauses in document order (pre-order), ``limit`` from ``offset``.

        With ``path`` (``a/1/ii``; ``""`` is the document itself), the window starts at that
        clause instead: its first item is the clause, and ``offset`` is the clause's ``order``.
        """
        if as_of is not None or known_at is not None:
            raise ApiError(
                400,
                "AS_OF_NOT_AVAILABLE",
                "as_of and known_at need clause validity, which this route serves from Shift 07 "
                "on; it does not ignore a time filter",
            )
        if store.get(DOCUMENTS, doc_id) is None:
            raise ApiError(404, "DOCUMENT_NOT_FOUND", f"no document {doc_id!r}")
        if path is not None:
            if offset != 0:
                raise ApiError(422, "VALIDATION_ERROR", "give offset or path, not both")
            found = store.find(CLAUSE_VERSIONS, {"doc_id": doc_id, "path": path})
            if not found:
                raise ApiError(404, "CLAUSE_NOT_FOUND", f"no clause {path!r} in {doc_id!r}")
            offset = int(found[0]["order"])
        total = store.count_clauses(doc_id)
        rows = store.clause_page(doc_id, offset=offset, limit=limit)
        end = offset + len(rows)
        return ClausePage(
            doc_id=doc_id,
            items=[Clause.from_row(row) for row in rows],
            total=total,
            offset=offset,
            next_offset=end if end < total else None,
        )

    @app.get("/api/documents/{doc_id:path}", response_model=Document, responses=_ERRORS)
    def get_document(doc_id: str) -> Document:
        row = store.get(DOCUMENTS, doc_id)
        if row is None:
            raise ApiError(404, "DOCUMENT_NOT_FOUND", f"no document {doc_id!r}")
        return Document.from_row(row)

    @app.get("/api/clauses/{clause_id}", response_model=Clause, responses=_ERRORS)
    def get_clause(clause_id: str) -> Clause:
        row = store.get(CLAUSE_VERSIONS, clause_id)
        if row is None:
            raise ApiError(404, "CLAUSE_NOT_FOUND", f"no clause version {clause_id!r}")
        return Clause.from_row(row)

    if static_dir is not None:
        mount_workbench(app, static_dir)  # last: its catch-all route must not shadow the API
    return app
