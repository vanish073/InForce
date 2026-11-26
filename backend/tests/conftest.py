"""Shared test configuration and fixtures.

Hypothesis: property tests check correctness, not speed, so the per-example deadline is off (it
caused spurious failures on a memory-starved laptop). On CI (``CI`` is set by GitHub Actions) the
search is derandomized, so a CI run is reproducible; locally it stays random to keep exploring.

MongoDB: tests that need a real server read ``INFORCE_TEST_MONGODB_URI`` and are skipped without
it. CI starts MongoDB and sets it, so in CI they always run.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from hypothesis import settings

from inforce.ingest import corpus
from inforce.ingest.fetcher import PoliteFetcher
from inforce.ingest.store import Catalog, RawStore
from inforce.store import mongo
from tests.ingest.api_fixtures import FixtureAPI
from tests.ingest.fakes import FakeClock, Recorder

settings.register_profile("local", deadline=None)
settings.register_profile("ci", deadline=None, derandomize=True)
settings.load_profile("ci" if os.environ.get("CI") else "local")

MONGO_ENV = "INFORCE_TEST_MONGODB_URI"


@pytest.fixture(scope="session")
def fixture_corpus(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A data dir holding the whole manifest (507 records), ingested offline.

    The section and Federal Register texts with committed fixtures are real; the others are small
    synthetic texts derived from their URLs (``tests.ingest.api_fixtures``). Read-only: a test
    that changes a data dir must copy it first.
    """
    root = tmp_path_factory.mktemp("corpus")
    fetcher = PoliteFetcher(
        store=RawStore(root, durable=False),
        catalog=Catalog(root, durable=False),
        transport=Recorder(FixtureAPI()).transport(),
        clock=FakeClock(),
    )
    with fetcher:
        report = corpus.ingest(fetcher)
    assert not report.failed
    return root


@pytest.fixture
def mongo_store() -> Iterator[mongo.MongoStore]:
    """A MongoStore on a fresh database, dropped afterwards; skipped when no MongoDB is set."""
    base = os.environ.get(MONGO_ENV)
    if not base:
        pytest.skip(f"set {MONGO_ENV} to run the MongoDB tests (CI does)")
    store = mongo.connect(base, database=f"inforce_test_{uuid.uuid4().hex[:12]}")
    try:
        yield store
    finally:
        store.client.drop_database(store.db.name)
        store.client.close()  # directly: a test may stub out store.close
