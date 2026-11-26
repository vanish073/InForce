"""End-to-end ingest against the recorded API (offline), including the idempotency criterion."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from inforce.ingest import corpus
from inforce.ingest import federal_register as fr
from inforce.ingest.fetcher import FetchError, PoliteFetcher
from inforce.ingest.store import Catalog, RawStore
from tests.ingest.api_fixtures import FixtureAPI, fixture_bytes
from tests.ingest.fakes import FakeClock, Handler, Recorder


def fetcher_for(root: Path, handler: Handler) -> tuple[PoliteFetcher, Recorder]:
    recorder = Recorder(handler)
    fetcher = PoliteFetcher(
        store=RawStore(root, durable=False),
        catalog=Catalog(root, durable=False),
        transport=recorder.transport(),
        clock=FakeClock(),
    )
    return fetcher, recorder


def snapshot(root: Path) -> dict[str, str]:
    return {**Catalog(root).hashes(), "raw": RawStore(root).content_hash()}


def test_ingest_twice_is_byte_identical_and_offline_the_second_time(tmp_path: Path) -> None:
    first, _ = fetcher_for(tmp_path, FixtureAPI())
    report = corpus.ingest(first)
    assert report.manifest_size == 357 + 150
    assert report.without_text == 1 + 14 + 6  # removed, reserved ranges, pre-2000 FR documents
    assert report.texts_fetched == report.manifest_size - report.without_text
    after_first = snapshot(tmp_path)

    second, recorder = fetcher_for(tmp_path, FixtureAPI())
    again = corpus.ingest(second)
    assert recorder.requests == []  # everything came from the cache
    assert again.requests_made == 0
    assert again.texts_from_cache == report.texts_fetched
    assert snapshot(tmp_path) == after_first


def test_ingest_is_deterministic_across_fresh_runs(tmp_path: Path) -> None:
    for name in ("a", "b"):
        fetcher, _ = fetcher_for(tmp_path / name, FixtureAPI())
        corpus.ingest(fetcher)
    assert snapshot(tmp_path / "a") == snapshot(tmp_path / "b")


def test_manifest_records_point_at_their_sources(tmp_path: Path) -> None:
    fetcher, _ = fetcher_for(tmp_path, FixtureAPI())
    corpus.ingest(fetcher)
    documents = {r["_id"]: r for r in fetcher.catalog.documents}
    placeholder = documents["ecfr:31/1010.380@2022-09-30"]
    assert placeholder["citation"] == "31 CFR 1010.380"
    assert placeholder["url"].endswith("/full/2022-09-30/title-31.xml?part=1010&section=1010.380")
    assert fetcher.store.get(placeholder["sha256"]).startswith(b"<?xml")  # a real fixture
    assert documents["ecfr:31/1010.100@2016-12-23"]["issue_dates"] == ["2016-12-30", "2023-04-10"]
    assert documents["ecfr:31/1010.655@2020-08-10"]["url"] is None
    assert documents["ecfr:31/1022.610-1022.670@2016-12-23"]["reserved_range"] is True
    interim = documents["fr:2025-05199"]
    assert (interim["kind"], interim["citation"]) == ("interim_final_rule", "90 FR 13688")


def test_rules_filed_only_under_treasury_come_from_the_part_listings(tmp_path: Path) -> None:
    """The FinCEN agency listing misses rules the API tags only "Treasury Department"."""
    fetcher, _ = fetcher_for(tmp_path, FixtureAPI())
    report = corpus.ingest(fetcher, fetch_texts=False)
    agency = {
        d.document_number
        for doc_type in ("RULE", "PRORULE")
        for d in fr.parse_documents_page(
            fixture_bytes(f"fr/documents_{doc_type}.json"), doc_type
        ).documents
    }
    listed = {d.document_number for d in report.listing.fr_documents}
    assert listed - agency == {"2018-05550", "2020-20325", "2025-06353", "2026-23614"}
    assert agency <= listed
    documents = {r["_id"]: r for r in fetcher.catalog.documents}
    assert documents["fr:2020-20325"]["effective_on"] == "2020-11-16"


def test_a_document_that_differs_between_listings_is_rejected(tmp_path: Path) -> None:
    api = FixtureAPI()

    def retitling(request: httpx.Request) -> httpx.Response:
        response = api(request)
        if "conditions%5Bcfr%5D%5Bpart%5D=1010" in str(request.url):
            payload = json.loads(response.content)
            for row in payload["results"]:
                if row["document_number"] == "2025-05199":
                    row["title"] = "changed"
            return httpx.Response(200, content=json.dumps(payload).encode())
        return response

    fetcher, _ = fetcher_for(tmp_path, retitling)
    with pytest.raises(ValueError, match="2025-05199 differs between two listings"):
        corpus.ingest(fetcher, fetch_texts=False)


def test_listing_that_loses_a_document_is_rejected(tmp_path: Path) -> None:
    api = FixtureAPI()

    def truncating(request: httpx.Request) -> httpx.Response:
        response = api(request)
        if "documents.json" in str(request.url):
            payload = json.loads(response.content)
            payload["results"] = payload["results"][:-1]
            return httpx.Response(200, content=json.dumps(payload).encode())
        return response

    fetcher, _ = fetcher_for(tmp_path, truncating)
    with pytest.raises(ValueError, match="listing reported 78 documents, pages held 77"):
        corpus.ingest(fetcher, fetch_texts=False)


def test_progress_is_checkpointed_to_disk_during_the_run(tmp_path: Path) -> None:
    """A run killed from outside keeps everything up to its last checkpoint."""
    fetcher, _ = fetcher_for(tmp_path, FixtureAPI())
    on_disk: dict[int, int] = {}

    def progress(done: int, total: int) -> None:
        if done in (30, 60):
            on_disk[done] = len(Catalog(tmp_path).http_cache)  # what a fresh process would see

    corpus.ingest(fetcher, progress=progress, checkpoint_every=25)
    listings = 48  # titles, 15 parts, 2 FinCEN listings, 30 listings by part (2 types x 15)
    assert on_disk[30] >= listings + 25 - 1  # checkpoint at record 25 (one record has no text)
    assert on_disk[60] > on_disk[30]


def test_checkpoint_interval_must_be_positive(tmp_path: Path) -> None:
    fetcher, _ = fetcher_for(tmp_path, FixtureAPI())
    with pytest.raises(ValueError, match="checkpoint_every"):
        corpus.ingest(fetcher, checkpoint_every=0)


def _failing_for(api: FixtureAPI, bad: set[str]) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if any(token in url for token in bad):
            raise httpx.ConnectError("unreachable", request=request)
        return api(request)

    return handler


def test_a_failed_text_is_reported_skipped_and_retried_later(tmp_path: Path) -> None:
    bad = {"section=1010.230"}
    fetcher, _ = fetcher_for(tmp_path, _failing_for(FixtureAPI(), bad))
    report = corpus.ingest(fetcher)
    failed_ids = {record_id for record_id, _ in report.failed}
    assert failed_ids == {"ecfr:31/1010.230@2016-12-23", "ecfr:31/1010.230@2017-09-28"}
    record = fetcher.catalog.documents.get("ecfr:31/1010.230@2016-12-23")
    assert record is not None
    assert "sha256" not in record  # in the manifest, but without text

    retry, recorder = fetcher_for(tmp_path, FixtureAPI())
    again = corpus.ingest(retry)
    assert again.failed == ()
    assert again.texts_fetched == 2  # only the two failures were fetched
    assert len(recorder.requests) == 2


def test_consecutive_failures_stop_the_run(tmp_path: Path) -> None:
    fetcher, _ = fetcher_for(tmp_path, _failing_for(FixtureAPI(), {"/full/"}))
    with pytest.raises(FetchError, match="3 fetches failed in a row"):
        corpus.ingest(fetcher, max_consecutive_failures=3)
