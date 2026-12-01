"""The read tools over HTTP: typed routes, envelopes, and knowledge time as a query parameter."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from inforce.api.app import create_app
from inforce.graph.materialize import write_rows
from inforce.retrieval.embed import HashEmbedder, embedding_rows
from inforce.retrieval.search import Retriever
from inforce.store.base import MemoryStore
from inforce.store.schema import DOCUMENTS, EMBEDDINGS
from tests import real_corpus


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    store = MemoryStore()
    write_rows(store, real_corpus.materialized())
    embedder = HashEmbedder()
    inputs = Retriever(real_corpus.corpus()).inputs()
    store.upsert(EMBEDDINGS, embedding_rows(embedder, inputs, set()))
    documents, _ = real_corpus.rules()
    store.upsert(DOCUMENTS, [
        {
            "_id": d.doc_id, "source_kind": "fr_document", "kind": d.kind,
            "title": real_corpus.TITLES[d.doc_id.removeprefix("fr:")], "citation": d.citation,
            "published_on": d.published.isoformat(),
            "fr": {"first_page": d.first_page, "last_page": d.last_page},
        }
        for d in documents
    ])  # fmt: skip
    with TestClient(create_app(store, embedder=embedder)) as test_client:
        yield test_client


def post(client: TestClient, tool: str, body: dict[str, Any], **params: str) -> Any:
    response = client.post(f"/api/tools/{tool}", json=body, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_fetch_clause_over_http(client: TestClient) -> None:
    out = post(client, "fetch_clause", {"doc_ref": "31 CFR 1010.380(a)(1)(iii)",
                                        "as_of": "2024-06-01"})  # fmt: skip
    assert out["tool"] == "fetch_clause"
    assert out["data"]["interval"] == {"valid_from": "2024-01-01", "valid_until": "2025-03-26"}
    assert out["error"] is None


def test_known_at_is_a_query_parameter(client: TestClient) -> None:
    """Asked on 2024-12-01, the rule of 2025-03-26 is not known: the old text has no end yet."""
    body = {"doc_ref": "1010.380(a)(1)(iii)", "as_of": "2025-06-01"}
    then = post(client, "fetch_clause", body, known_at="2024-12-01")
    assert then["data"]["text"].startswith("Any domestic reporting company created before")
    assert then["data"]["interval"]["valid_until"] is None
    now = post(client, "fetch_clause", body)
    assert now["data"]["text"].startswith("Any entity that no longer meets")


def test_tool_errors_travel_in_the_envelope(client: TestClient) -> None:
    out = post(client, "search", {"query": "zebra violin", "as_of": "2025-06-01"})
    assert out["data"] is None
    assert out["error"]["code"] == "NO_MATCH"
    later = post(client, "outline", {"doc_ref": "1010.380", "as_of": "2023-01-01"})
    assert later["error"]["code"] == "NOT_YET_EFFECTIVE"


def test_every_tool_answers(client: TestClient) -> None:
    assert post(client, "search", {"query": "beneficial owner", "as_of": "2025-06-01"})["data"]
    assert post(client, "outline", {"doc_ref": "1010.380", "as_of": "2025-06-01"})["data"]
    assert post(client, "resolve_reference", {"text": "90 FR 13688"})["data"]
    history = post(client, "history", {"doc_ref": "1010.380"})["data"]
    old, new = history["versions"][1]["id"], history["versions"][2]["id"]
    assert post(client, "diff", {"old_version": old, "new_version": new})["data"]["ops"]


def test_a_request_the_schema_rejects_is_a_422(client: TestClient) -> None:
    response = client.post("/api/tools/search", json={"query": "beneficial owner"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "as_of" in response.json()["error"]["message"]
    bad_day = client.post("/api/tools/search", params={"known_at": "yesterday"},
                          json={"query": "owner", "as_of": "2025-06-01"})  # fmt: skip
    assert bad_day.status_code == 422
