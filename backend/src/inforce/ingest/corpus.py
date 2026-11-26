"""Build the corpus: listings → manifest → raw texts (DESIGN §6).

The work list is derived from API listings only (ADR-012):

1. ``titles.json``: freshness of title 31 (``up_to_date_as_of``).
2. One ``versions`` request per Chapter X part: every version of every section.
3. Federal Register rules and proposed rules, page by page: FinCEN's, and every one the API
   files under a Chapter X part (the agency tag alone misses some; SOURCES.md §3).
4. One point-in-time XML request per distinct (section, date), and one full-text XML request per
   Federal Register document.

Everything goes through the cache-first fetcher, so a second run makes no requests and leaves every
collection byte-identical.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from inforce.domain.model import DocKind
from inforce.ingest import ecfr, federal_register
from inforce.ingest.ecfr import SectionVersion, TitleStatus
from inforce.ingest.federal_register import FrDocument
from inforce.ingest.fetcher import FetchError, PoliteFetcher

KIND_BY_ACTION_PREFIX: tuple[tuple[str, DocKind], ...] = (
    ("interim final rule", DocKind.INTERIM_FINAL_RULE),
    ("final rule; correction", DocKind.CORRECTION),
    ("correction", DocKind.CORRECTION),
    ("correcting amendment", DocKind.CORRECTION),  # "Correcting amendment(s)."
    ("final rule", DocKind.RULE),
    ("order", DocKind.ORDER),
)


@dataclass(frozen=True, slots=True)
class CorpusListing:
    """Everything the listings say, before any text is fetched."""

    title_status: TitleStatus
    versions: tuple[SectionVersion, ...]
    fr_documents: tuple[FrDocument, ...]


@dataclass(frozen=True, slots=True)
class IngestReport:
    listing: CorpusListing
    manifest_size: int
    texts_fetched: int
    texts_from_cache: int
    without_text: int
    requests_made: int
    failed: tuple[
        tuple[str, str], ...
    ] = ()  # (record id, error) for texts that could not be fetched


def section_version_doc_id(identifier: str, day: date) -> str:
    return f"ecfr:{ecfr.TITLE}/{identifier}@{day.isoformat()}"


def fr_doc_id(document_number: str) -> str:
    return f"fr:{document_number}"


def fr_kind(document: FrDocument) -> DocKind:
    """The document's kind. A proposed rule stays a proposed rule even when it corrects another
    one ("Proposed rule; correction."): what matters most is that it is never in force. Otherwise
    a document the API links to the one it corrects (``correction_of``, the ``C1-`` documents,
    which have no ``action``) is a correction, and the rest are classified by ``action``.
    """
    if document.type == "Proposed Rule":
        return DocKind.PROPOSED_RULE
    if document.correction_of:
        return DocKind.CORRECTION
    action = (document.action or "").strip().lower()
    for prefix, kind in KIND_BY_ACTION_PREFIX:
        if action.startswith(prefix):
            return kind
    return DocKind.RULE


def read_listing(
    fetcher: PoliteFetcher,
    *,
    parts: Sequence[str] = ecfr.CHAPTER_X_PARTS,
    doc_types: Sequence[str] = tuple(federal_register.DOC_TYPES),
    refresh: bool = False,
) -> CorpusListing:
    status = ecfr.parse_title_status(fetcher.read(ecfr.titles_url(), refresh=refresh))
    versions: list[SectionVersion] = []
    for part in parts:
        versions += ecfr.parse_versions(
            fetcher.read(ecfr.versions_url(part), refresh=refresh), part
        )

    documents: dict[str, FrDocument] = {}
    for doc_type in doc_types:
        listings = [federal_register.documents_url(doc_type)]
        listings += [federal_register.part_documents_url(doc_type, part) for part in parts]
        for first_url in listings:
            for document in _read_documents(fetcher, first_url, doc_type, refresh=refresh):
                known = documents.get(document.document_number)
                if known is not None and known != document:
                    raise ValueError(
                        f"document {document.document_number} differs between two listings"
                    )
                documents[document.document_number] = document

    ordered_docs = sorted(documents.values(), key=lambda d: (d.publication_date, d.document_number))
    return CorpusListing(
        status, tuple(sorted(versions, key=lambda v: v.sort_key)), tuple(ordered_docs)
    )


def _read_documents(
    fetcher: PoliteFetcher, url: str, doc_type: str, *, refresh: bool
) -> list[FrDocument]:
    """Every document of one listing, following its pages; a document listed twice in one
    listing, or a page count that disagrees with the listing's total, is an error."""
    found: dict[str, FrDocument] = {}
    expected: int | None = None
    next_url: str | None = url
    while next_url is not None:
        page = federal_register.parse_documents_page(
            fetcher.read(next_url, refresh=refresh), doc_type
        )
        expected = page.count if expected is None else expected
        for document in page.documents:
            if document.document_number in found:
                raise ValueError(f"document {document.document_number} listed twice")
            found[document.document_number] = document
        next_url = page.next_page_url
    if len(found) != expected:
        raise ValueError(f"{url}: listing reported {expected} documents, pages held {len(found)}")
    return list(found.values())


def manifest_records(listing: CorpusListing) -> list[dict[str, Any]]:
    """One record per distinct section version (by date) and per Federal Register document."""
    by_section_date: dict[tuple[str, date], list[SectionVersion]] = defaultdict(list)
    for version in listing.versions:
        by_section_date[(version.identifier, version.date)].append(version)

    records: list[dict[str, Any]] = []
    for (identifier, day), group in by_section_date.items():
        group.sort(key=lambda v: v.issue_date)
        latest = group[-1]
        removed = latest.removed
        reserved_range = ecfr.is_section_range(identifier)
        records.append(
            {
                "_id": section_version_doc_id(identifier, day),
                "source_kind": "ecfr_section_version",
                "kind": DocKind.SECTION.value,
                "citation": f"{ecfr.TITLE} CFR {identifier}",
                "title": latest.name,
                "part": latest.part,
                "subpart": latest.subpart,
                "version_date": day.isoformat(),
                "issue_dates": [v.issue_date.isoformat() for v in group],
                "substantive": any(v.substantive for v in group),
                "removed": removed,
                "reserved_range": reserved_range,
                "url": None
                if removed or reserved_range
                else ecfr.full_section_url(day, latest.part, identifier),
            }
        )
    for document in listing.fr_documents:
        records.append(
            {
                "_id": fr_doc_id(document.document_number),
                "source_kind": "fr_document",
                "kind": fr_kind(document).value,
                **document.to_record(),
                "url": document.full_text_xml_url,
            }
        )
    return sorted(records, key=lambda r: str(r["_id"]))


def ingest(
    fetcher: PoliteFetcher,
    *,
    parts: Sequence[str] = ecfr.CHAPTER_X_PARTS,
    doc_types: Sequence[str] = tuple(federal_register.DOC_TYPES),
    fetch_texts: bool = True,
    refresh_listings: bool = False,
    progress: Callable[[int, int], None] | None = None,
    checkpoint_every: int = 25,
    max_consecutive_failures: int = 3,
) -> IngestReport:
    """Run the whole ingest and save the catalog. Safe to run repeatedly.

    The catalog is saved every ``checkpoint_every`` records, so a run killed from outside (for
    example under memory pressure, where ``finally`` never runs) loses at most that much progress.

    A text that cannot be fetched (after the fetcher's own retries) is recorded in
    ``IngestReport.failed`` and skipped; a later run retries it. ``max_consecutive_failures`` in a
    row means the network or the API is down, so the run stops instead of grinding through the
    rest of the list.
    """
    if checkpoint_every < 1:
        raise ValueError("checkpoint_every must be at least 1")
    start_requests = fetcher.requests_made
    listing = read_listing(fetcher, parts=parts, doc_types=doc_types, refresh=refresh_listings)
    records = manifest_records(listing)
    fetched = cached = without_text = 0
    failed: list[tuple[str, str]] = []
    consecutive_failures = 0
    try:
        for index, record in enumerate(records, 1):
            url = record["url"]
            if url is None:
                without_text += 1
            elif fetch_texts:
                try:
                    result = fetcher.fetch(url)
                except FetchError as error:
                    # The record is still written, without a sha256; a later run retries it.
                    failed.append((str(record["_id"]), str(error)))
                    consecutive_failures += 1
                    if consecutive_failures >= max_consecutive_failures:
                        raise FetchError(
                            f"{consecutive_failures} fetches failed in a row; stopping. "
                            f"Last: {error}"
                        ) from error
                else:
                    consecutive_failures = 0
                    record["sha256"] = result.sha256
                    record["content_type"] = result.content_type
                    cached += result.from_cache
                    fetched += not result.from_cache
            else:
                existing = fetcher.catalog.documents.get(record["_id"])
                if existing is not None and "sha256" in existing:
                    record["sha256"] = existing["sha256"]
                    record["content_type"] = existing.get("content_type")
            fetcher.catalog.documents.upsert(record)
            if index % checkpoint_every == 0:
                fetcher.catalog.save()
            if progress is not None:
                progress(index, len(records))
    finally:
        fetcher.catalog.save()  # keep progress (fetch_log, cache) even if a fetch fails midway
    return IngestReport(
        listing=listing,
        manifest_size=len(records),
        texts_fetched=fetched,
        texts_from_cache=cached,
        without_text=without_text,
        requests_made=fetcher.requests_made - start_requests,
        failed=tuple(failed),
    )


def summarise(versions: Iterable[SectionVersion]) -> dict[str, int]:
    rows = list(versions)
    return {
        "versions": len(rows),
        "sections": len({v.identifier for v in rows}),
        "amendment_dates": len({v.date for v in rows}),
        "distinct_section_dates": len({(v.identifier, v.date) for v in rows}),
        "removed": sum(v.removed for v in rows),
    }
