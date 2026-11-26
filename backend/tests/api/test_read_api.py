"""The read API on the offline corpus, against both stores."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from inforce.ingest.store import Catalog
from inforce.store.base import Store
from inforce.store.schema import CLAUSE_VERSIONS

MANIFEST = 507
BOI_IFR = "fr:2025-05199"
BOI_2024 = "ecfr:31/1010.380@2024-01-01"


def doc_url(doc_id: str, suffix: str = "") -> str:
    return f"/api/documents/{quote(doc_id, safe='')}{suffix}"


def error_code(response: Any) -> str:
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message"}
    return str(body["error"]["code"])


def all_documents(client: TestClient, **params: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    after = None
    while True:
        query = {**params, "limit": 37, **({"after": after} if after else {})}
        page = client.get("/api/documents", params=query).json()
        items += page["items"]
        after = page["next_after"]
        if after is None:
            return items


def test_health(client: TestClient, loaded_store: Store) -> None:
    body = client.get("/api/health").json()
    assert body == {
        "status": "ok", "documents": MANIFEST, "clauses": loaded_store.count(CLAUSE_VERSIONS),
    }  # fmt: skip


def test_paging_through_documents_returns_each_once_in_id_order(
    client: TestClient, fixture_corpus: Path
) -> None:
    items = all_documents(client)
    ids = [item["id"] for item in items]
    assert ids == sorted(r["_id"] for r in Catalog(fixture_corpus).documents)
    first = client.get("/api/documents", params={"limit": 37}).json()
    assert first["total"] == MANIFEST
    assert len(first["items"]) == 37


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"source_kind": "fr_document"}, lambda r: r["source_kind"] == "fr_document"),
        ({"kind": "proposed_rule"}, lambda r: r["kind"] == "proposed_rule"),
        ({"part": "1020"}, lambda r: r.get("part") == "1020"
         or any(c.get("part") == "1020" for c in r.get("cfr_references") or [])),
        ({"q": "1010.380"}, lambda r: "1010.380" in r["_id"]),
        ({"q": "BENEFICIAL"}, lambda r: "beneficial" in (r.get("title") or "").lower()
         or "beneficial" in r["_id"].lower()),
        ({"lineage_id": "ecfr:31/1010.230"}, lambda r: r["_id"].startswith("ecfr:31/1010.230@")),
    ],
)  # fmt: skip
def test_filters_match_an_independent_reading_of_the_catalog(
    client: TestClient, fixture_corpus: Path, params: dict[str, str], expected: Any
) -> None:
    want = sorted(r["_id"] for r in Catalog(fixture_corpus).documents if expected(r))
    assert want  # each filter selects something
    got = all_documents(client, **params)
    assert [item["id"] for item in got] == want
    assert client.get("/api/documents", params=params).json()["total"] == len(want)


def test_document_summary_fields(client: TestClient) -> None:
    page = client.get("/api/documents", params={"q": "2025-05199"}).json()
    assert page["items"] == [{
        "id": BOI_IFR, "source_kind": "fr_document", "kind": "interim_final_rule",
        "citation": "90 FR 13688", "title": page["items"][0]["title"],
        "published_on": "2025-03-26", "effective_from": "2025-03-26",
        "effective_basis": "fr_effective_on", "version_label": "90 FR 13688",
        "lineage_id": BOI_IFR, "parse_status": "parsed", "placeholder": False,
        "clause_count": page["items"][0]["clause_count"], "anomaly_count": 0,
    }]  # fmt: skip
    golden = Path(__file__).parent.parent / "fixtures" / "golden" / "fr" / "2025-05199.tsv"
    lines = golden.read_text(encoding="utf-8").splitlines()  # one line per node of the tree
    assert page["items"][0]["clause_count"] == len(lines)


def test_one_document(client: TestClient) -> None:
    body = client.get(doc_url(BOI_2024)).json()
    assert (body["id"], body["kind"], body["citation"]) == (BOI_2024, "section", "31 CFR 1010.380")
    assert body["ecfr"]["version_date"] == "2024-01-01"
    assert body["fr"] is None
    assert body["parse"]["quality"]["coverage"] == 1.0
    assert [a["path"] for a in body["parse"]["anomalies"]] == [
        "a/1/ii~2",
        "d/1/i/C/2",
        "d/2/ii/C/3",
    ]
    assert body["anomaly_count"] == 3
    fr = client.get(doc_url(BOI_IFR)).json()
    assert fr["fr"]["quoted_sections"] == ["1010.380"]
    assert "cfr_references" not in fr["fr"]
    # The id's "/" may also arrive unencoded.
    assert client.get(f"/api/documents/{BOI_2024}").json()["id"] == BOI_2024


def test_document_without_text(client: TestClient) -> None:
    body = client.get(doc_url("ecfr:31/1010.655@2020-08-10")).json()
    assert (body["parse_status"], body["clause_count"]) == ("no_text", 0)
    clauses = client.get(doc_url("ecfr:31/1010.655@2020-08-10", "/clauses")).json()
    assert (clauses["items"], clauses["total"], clauses["next_offset"]) == ([], 0, None)


def test_unknown_ids_are_404_with_a_code(client: TestClient) -> None:
    assert error_code(client.get(doc_url("fr:nope"))) == "DOCUMENT_NOT_FOUND"
    assert client.get(doc_url("fr:nope")).status_code == 404
    assert error_code(client.get(doc_url("fr:nope", "/clauses"))) == "DOCUMENT_NOT_FOUND"
    assert error_code(client.get("/api/clauses/cv_nope")) == "CLAUSE_NOT_FOUND"
    assert error_code(client.get("/api/nothing-here")) == "NOT_FOUND"


def test_clause_pages_cover_the_tree_in_order(client: TestClient, loaded_store: Store) -> None:
    total = client.get(doc_url(BOI_IFR, "/clauses"), params={"limit": 1}).json()["total"]
    rows: list[dict[str, Any]] = []
    offset: int | None = 0
    while offset is not None:
        page = client.get(doc_url(BOI_IFR, "/clauses"), params={"offset": offset, "limit": 97})
        body = page.json()
        assert body["offset"] == offset
        rows += body["items"]
        offset = body["next_offset"]
    assert len(rows) == total == loaded_store.count_clauses(BOI_IFR)
    assert [r["order"] for r in rows] == list(range(total))
    assert (rows[0]["path"], rows[0]["parent_id"]) == ("", None)
    by_id = {r["id"]: r for r in rows}
    assert all(by_id[r["parent_id"]]["depth"] == r["depth"] - 1 for r in rows[1:])
    clause = next(r for r in rows if r["path"].endswith("sec-1010.380/a/1/i"))
    assert clause["marker"] == "(i)"
    assert "validity" not in clause  # source rows carry none (ADR-017)


def test_a_window_anywhere_in_the_document(client: TestClient) -> None:
    body = client.get(doc_url(BOI_IFR, "/clauses"), params={"offset": 100, "limit": 5}).json()
    assert [r["order"] for r in body["items"]] == [100, 101, 102, 103, 104]
    assert body["next_offset"] == 105
    beyond = client.get(doc_url(BOI_IFR, "/clauses"), params={"offset": 10**6}).json()
    assert (beyond["items"], beyond["next_offset"]) == ([], None)


def test_a_window_that_starts_at_a_path(client: TestClient) -> None:
    body = client.get(doc_url(BOI_2024, "/clauses"), params={"path": "a/1/ii~2", "limit": 3}).json()
    first = body["items"][0]
    assert first["path"] == "a/1/ii~2"
    assert body["offset"] == first["order"]
    assert [r["order"] for r in body["items"]] == [first["order"] + i for i in range(3)]
    root = client.get(doc_url(BOI_2024, "/clauses"), params={"path": ""}).json()
    assert (root["offset"], root["items"][0]["path"]) == (0, "")
    missing = client.get(doc_url(BOI_2024, "/clauses"), params={"path": "zz/9"})
    assert (missing.status_code, error_code(missing)) == (404, "CLAUSE_NOT_FOUND")
    both = client.get(doc_url(BOI_2024, "/clauses"), params={"path": "a", "offset": 3})
    assert (both.status_code, error_code(both)) == (422, "VALIDATION_ERROR")


def test_one_clause(client: TestClient) -> None:
    first = client.get(doc_url(BOI_2024, "/clauses"), params={"limit": 3}).json()["items"][2]
    body = client.get(f"/api/clauses/{first['id']}").json()
    assert body == first


def test_time_filters_are_refused_until_validity_exists(client: TestClient) -> None:
    for params in ({"as_of": "2024-01-01"}, {"known_at": "2024-01-01"}):
        response = client.get(doc_url(BOI_2024, "/clauses"), params=params)
        assert response.status_code == 400
        assert error_code(response) == "AS_OF_NOT_AVAILABLE"


@pytest.mark.parametrize(
    ("url", "params"),
    [
        ("/api/documents", {"limit": 0}),
        ("/api/documents", {"limit": 201}),
        ("/api/documents", {"q": "x" * 201}),
        (doc_url(BOI_2024, "/clauses"), {"offset": -1}),
        (doc_url(BOI_2024, "/clauses"), {"limit": 501}),
        (doc_url(BOI_2024, "/clauses"), {"limit": "many"}),
    ],
)
def test_bad_parameters_are_422_with_a_code(
    client: TestClient, url: str, params: dict[str, Any]
) -> None:
    response = client.get(url, params=params)
    assert response.status_code == 422
    assert error_code(response) == "VALIDATION_ERROR"


def test_stats_add_up(client: TestClient, fixture_corpus: Path) -> None:
    body = client.get("/api/stats").json()
    assert body["documents"] == MANIFEST
    assert sum(body["by_source_kind"].values()) == MANIFEST
    assert sum(body["by_kind"].values()) == MANIFEST
    assert body["by_source_kind"] == {"ecfr_section_version": 357, "fr_document": 150}
    assert body["by_part"]["1010"] > 100


def test_every_document_loads_through_the_api(client: TestClient, loaded_store: Store) -> None:
    for summary in all_documents(client):
        page = client.get(doc_url(summary["id"], "/clauses"), params={"limit": 500}).json()
        assert page["total"] == summary["clause_count"]
        assert page["total"] == 0 or page["items"][0]["path"] == ""


def test_openapi_schema_is_served(client: TestClient) -> None:
    schema = client.get("/api/openapi.json").json()
    assert "/api/documents/{doc_id}/clauses" in schema["paths"]
    assert "Clause" in schema["components"]["schemas"]
