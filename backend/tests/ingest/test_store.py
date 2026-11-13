from __future__ import annotations

from pathlib import Path

import pytest

from inforce.ingest.store import Catalog, Collection, RawStore, canonical_json, sha256_hex


def test_raw_store_is_content_addressed_and_idempotent(tmp_path: Path) -> None:
    store = RawStore(tmp_path)
    digest = store.put(b"31 CFR 1010.230")
    assert digest == sha256_hex(b"31 CFR 1010.230")
    assert store.path_for(digest) == tmp_path / "raw" / digest[:2] / digest
    before = store.path_for(digest).stat().st_mtime_ns
    assert store.put(b"31 CFR 1010.230") == digest  # same bytes: nothing rewritten
    assert store.path_for(digest).stat().st_mtime_ns == before
    assert store.get(digest) == b"31 CFR 1010.230"
    assert digest in store
    assert store.digests() == [digest]


def test_raw_store_detects_corruption(tmp_path: Path) -> None:
    store = RawStore(tmp_path)
    digest = store.put(b"original")
    store.path_for(digest).write_bytes(b"tampered")
    with pytest.raises(ValueError, match="corruption"):
        store.get(digest)


@pytest.mark.parametrize("bad", ["", "abc", "G" * 64, "A" * 64, "../" + "a" * 61])
def test_raw_store_rejects_non_digests(tmp_path: Path, bad: str) -> None:
    with pytest.raises(ValueError, match="sha256"):
        RawStore(tmp_path).path_for(bad)


def test_canonical_json_is_order_independent() -> None:
    assert canonical_json({"b": 1, "a": "§"}) == canonical_json({"a": "§", "b": 1})
    assert canonical_json({"a": "§"}) == '{"a":"§"}'


def test_collection_is_canonical_regardless_of_insert_order(tmp_path: Path) -> None:
    one = Collection(tmp_path / "one.jsonl")
    two = Collection(tmp_path / "two.jsonl")
    records: list[dict[str, object]] = [
        {"_id": "b", "x": 2},
        {"_id": "a", "y": [1, 2]},
        {"_id": "c", "z": None},
    ]
    for record in records:
        one.upsert(record)
    for record in reversed(records):
        two.upsert(record)
    assert one.dumps() == two.dumps()
    assert one.content_hash() == two.content_hash()


def test_collection_upsert_reports_changes_and_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "c.jsonl"
    collection = Collection(path)
    assert collection.upsert({"_id": "x", "v": 1})
    assert not collection.upsert({"v": 1, "_id": "x"})  # same content, any key order
    assert collection.upsert({"_id": "x", "v": 2})
    collection.save()
    reloaded = Collection(path)
    assert reloaded.get("x") == {"_id": "x", "v": 2}
    assert reloaded.dumps() == path.read_bytes()


def test_collection_get_returns_a_copy(tmp_path: Path) -> None:
    collection = Collection(tmp_path / "c.jsonl")
    collection.upsert({"_id": "x", "v": 1})
    copy = collection.get("x")
    assert copy is not None
    copy["v"] = 99
    assert collection.get("x") == {"_id": "x", "v": 1}


@pytest.mark.parametrize("record", [{}, {"_id": ""}, {"_id": 3}])
def test_collection_requires_string_ids(tmp_path: Path, record: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="_id"):
        Collection(tmp_path / "c.jsonl").upsert(record)


def test_catalog_hashes_cover_every_collection(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    assert set(catalog.hashes()) == {"documents", "fetch_log", "http_cache"}
    empty = catalog.hashes()
    catalog.documents.upsert({"_id": "fr:2025-05199"})
    assert catalog.hashes()["documents"] != empty["documents"]
    assert catalog.hashes()["fetch_log"] == empty["fetch_log"]


def test_non_durable_writes_are_still_atomic_and_complete(tmp_path: Path) -> None:
    store = RawStore(tmp_path, durable=False)
    digest = store.put(b"x" * 10_000)
    assert store.get(digest) == b"x" * 10_000
    assert not list((tmp_path / "raw").glob("??/.*.tmp"))  # no temp files left behind
