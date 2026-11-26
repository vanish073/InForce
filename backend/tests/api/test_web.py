"""Serving the built workbench from the API (one-container deployment)."""

from __future__ import annotations

import gzip
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from inforce.api.app import create_app
from inforce.api.web import ASSET_CACHE, CONTENT_SECURITY_POLICY, HTML_CACHE
from inforce.store.base import MemoryStore
from inforce.store.mongo import redact

INDEX = "<!doctype html><title>InForce</title><div id=root></div>"


@pytest.fixture
def build(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(INDEX, encoding="utf-8")
    (dist / "assets" / "index-abc123.js").write_text("console.log('app');" * 100, encoding="utf-8")
    (dist / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("not for the web", encoding="utf-8")
    return dist


@pytest.fixture
def client(build: Path) -> Iterator[TestClient]:
    with TestClient(create_app(MemoryStore(), static_dir=build)) as test_client:
        yield test_client


@pytest.mark.parametrize("path", ["/", "/documents", "/documents/ecfr:31/1010.230@2016-12-23"])
def test_app_routes_get_the_app(client: TestClient, path: str) -> None:
    response = client.get(path)
    assert response.status_code == 200
    assert response.text == INDEX
    assert response.headers["cache-control"] == HTML_CACHE
    assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"


def test_assets_are_cached_for_good_and_compressed(client: TestClient) -> None:
    response = client.get("/assets/index-abc123.js", headers={"Accept-Encoding": "gzip"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == ASSET_CACHE
    assert response.headers["content-encoding"] == "gzip"
    assert response.text.startswith("console.log")  # the client decompresses
    assert client.get("/assets/missing.js").status_code == 404


def test_other_build_files_are_served(client: TestClient) -> None:
    assert client.get("/favicon.svg").text == "<svg/>"


@pytest.mark.parametrize("path", ["/api", "/api/nothing", "/api/documents-typo/x"])
def test_unknown_api_paths_stay_json_404(client: TestClient, path: str) -> None:
    response = client.get(path)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"
    assert "content-security-policy" not in response.headers


def test_api_keeps_working_beside_the_app(client: TestClient) -> None:
    body = client.get("/api/health").json()
    assert body == {"status": "ok", "documents": 0, "clauses": 0}
    docs = client.get("/api/docs")
    assert docs.status_code == 200
    assert "content-security-policy" not in docs.headers  # Swagger UI loads from a CDN


@pytest.mark.parametrize(
    "path", ["/..%2Fsecret.txt", "/%2e%2e/secret.txt", "/assets/..%2F..%2Fsecret.txt"]
)
def test_files_outside_the_build_are_never_served(client: TestClient, path: str) -> None:
    response = client.get(path)
    assert "not for the web" not in response.text


def test_large_json_is_compressed(client: TestClient) -> None:
    response = client.get("/api/openapi.json", headers={"Accept-Encoding": "gzip"})
    assert response.headers["content-encoding"] == "gzip"
    raw = client.get("/api/openapi.json", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in raw.headers
    assert len(gzip.compress(raw.content)) < len(raw.content)


def test_a_build_without_index_is_refused(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match=r"index\.html"):
        create_app(MemoryStore(), static_dir=tmp_path)


def test_without_a_build_only_the_api_is_served() -> None:
    with TestClient(create_app(MemoryStore())) as plain:
        assert plain.get("/").status_code == 404
        assert plain.get("/api/health").status_code == 200


@pytest.mark.parametrize(
    ("uri", "safe"),
    [
        ("mongodb+srv://reader:p%40ss@cluster0.x.mongodb.net/inforce", "mongodb+srv://reader:***@cluster0.x.mongodb.net/inforce"),
        ("mongodb://a:b:c@h1:1,h2:2/db?replicaSet=rs0", "mongodb://a:***@h1:1,h2:2/db?replicaSet=rs0"),
        ("mongodb://localhost:27017/inforce", "mongodb://localhost:27017/inforce"),
        ("mongodb://user@host/db", "mongodb://user@host/db"),
    ],
)  # fmt: skip
def test_mongodb_uris_are_redacted(uri: str, safe: str) -> None:
    assert redact(uri) == safe
