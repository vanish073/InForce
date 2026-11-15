from __future__ import annotations

import pytest

from inforce.store.base import MemoryStore, Store


@pytest.fixture(params=["memory", "mongo"])
def store(request: pytest.FixtureRequest) -> Store:
    """Each store test runs against both stores (MongoDB only when one is configured)."""
    if request.param == "memory":
        return MemoryStore()
    mongo_store: Store = request.getfixturevalue("mongo_store")
    return mongo_store
