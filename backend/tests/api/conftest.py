from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from inforce.api.app import create_app
from inforce.store import mongo
from inforce.store.base import MemoryStore, Store
from inforce.store.load import load_corpus
from tests.conftest import MONGO_ENV


@pytest.fixture(scope="module", params=["memory", "mongo"])
def loaded_store(request: pytest.FixtureRequest, fixture_corpus: Path) -> Iterator[Store]:
    """The offline corpus loaded once per module into each store."""
    if request.param == "memory":
        store: Store = MemoryStore()
        load_corpus(fixture_corpus, store)
        yield store
        return
    base = os.environ.get(MONGO_ENV)
    if not base:
        pytest.skip(f"set {MONGO_ENV} to run the MongoDB tests (CI does)")
    real = mongo.connect(base, database=f"inforce_test_{uuid.uuid4().hex[:12]}")
    try:
        load_corpus(fixture_corpus, real)
        yield real
    finally:
        real.client.drop_database(real.db.name)
        real.client.close()


@pytest.fixture(scope="module")
def client(loaded_store: Store) -> Iterator[TestClient]:
    with TestClient(create_app(loaded_store)) as test_client:
        yield test_client
