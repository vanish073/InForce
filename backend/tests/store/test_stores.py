"""The store contract (``store.base``), checked on both stores."""

from __future__ import annotations

from typing import Any

import pytest

from inforce.store.base import DuplicateKeyError, MemoryStore, Store, WriteStats
from inforce.store.mongo import MongoStore
from inforce.store.schema import CLAUSE_VERSIONS, COLLECTIONS, DOCUMENTS, INDEXES, RUN_EVENTS


def clause(doc_id: str, path: str, text: str, order: int) -> dict[str, Any]:
    return {"_id": f"{doc_id}|{path}|{text}", "doc_id": doc_id, "path": path, "text": text,
            "order": order}  # fmt: skip


def stats(store: Store, collection: str, rows: list[dict[str, Any]], **kw: Any) -> tuple[int, ...]:
    result = store.upsert(collection, rows, **kw)
    return (result.inserted, result.updated, result.unchanged, result.deleted)


def test_upsert_inserts_updates_and_skips_unchanged_rows(store: Store) -> None:
    store.ensure_indexes()
    rows: list[dict[str, Any]] = [{"_id": "a", "x": 1}, {"_id": "b", "x": [1, {"y": "§"}]}]
    assert stats(store, DOCUMENTS, rows) == (2, 0, 0, 0)
    assert stats(store, DOCUMENTS, rows) == (0, 0, 2, 0)
    assert stats(store, DOCUMENTS, [{"_id": "a", "x": 2}]) == (0, 1, 0, 0)
    assert store.get(DOCUMENTS, "a") == {"_id": "a", "x": 2}
    assert store.get(DOCUMENTS, "missing") is None
    assert store.count(DOCUMENTS) == 2
    assert store.ids(DOCUMENTS) == {"a", "b"}


def test_insert_only_fields_survive_later_upserts(store: Store) -> None:
    insert_only: dict[str, Any] = {"validity": [], "first_recorded_at": None}
    assert stats(store, DOCUMENTS, [{"_id": "a", "x": 1}], on_insert=insert_only) == (1, 0, 0, 0)
    # A later stage fills a field the loader does not own ...
    store.upsert(DOCUMENTS, [{"_id": "a", "validity": [{"recorded_at": "2026-11-15"}]}])
    # ... and a reload of the loader's fields leaves it alone.
    assert stats(store, DOCUMENTS, [{"_id": "a", "x": 1}], on_insert=insert_only) == (0, 0, 1, 0)
    assert store.get(DOCUMENTS, "a") == {
        "_id": "a", "x": 1, "validity": [{"recorded_at": "2026-11-15"}], "first_recorded_at": None,
    }  # fmt: skip


def test_append_inserts_new_rows_and_never_changes_existing_ones(store: Store) -> None:
    store.ensure_indexes()
    first = {"_id": "run-1/00000000", "run_id": "run-1", "seq": 0, "type": "run_started"}
    result = store.append(RUN_EVENTS, [first])
    assert (result.inserted, result.unchanged) == (1, 0)
    replay = {**first, "type": "something else"}  # a replayed write of the same event
    result = store.append(RUN_EVENTS, [replay, {**first, "_id": "run-1/00000001", "seq": 1}])
    assert (result.inserted, result.unchanged) == (1, 1)
    assert store.get(RUN_EVENTS, "run-1/00000000") == first  # untouched
    with pytest.raises(DuplicateKeyError):  # the (run_id, seq) index: one event per step
        store.append(RUN_EVENTS, [{**first, "_id": "another-id"}])
    with pytest.raises(ValueError, match="_id"):
        store.append(RUN_EVENTS, [{"run_id": "x", "seq": 9}])


def test_rows_need_a_string_id(store: Store) -> None:
    with pytest.raises(ValueError, match="_id"):
        store.upsert(DOCUMENTS, [{"x": 1}])


def test_replace_clauses_leaves_exactly_the_given_rows(store: Store) -> None:
    store.ensure_indexes()
    first = [clause("d1", "a", "old", 0), clause("d1", "b", "same", 1)]
    other = [clause("d2", "a", "other", 0)]
    store.replace_clauses("d1", first, {})
    store.replace_clauses("d2", other, {})
    # (a)'s text changes: a new row id for the same path. The stale row goes first, so the unique
    # (doc_id, path) index never sees two rows for "a".
    second = [clause("d1", "a", "new", 0), clause("d1", "b", "same", 1), clause("d1", "c", "x", 2)]
    result = store.replace_clauses("d1", second, {})
    assert (result.inserted, result.updated, result.unchanged, result.deleted) == (2, 0, 1, 1)
    assert {r["_id"] for r in store.find(CLAUSE_VERSIONS, {"doc_id": "d1"})} == {
        r["_id"] for r in second
    }
    assert store.find(CLAUSE_VERSIONS, {"doc_id": "d2"}) == other  # other documents untouched
    emptied = store.replace_clauses("d1", [], {})
    assert emptied.deleted == 3
    assert store.find(CLAUSE_VERSIONS, {"doc_id": "d1"}) == []


def test_replace_clauses_rejects_rows_of_another_document(store: Store) -> None:
    with pytest.raises(ValueError, match="belong"):
        store.replace_clauses("d1", [clause("d2", "a", "x", 0)], {})


def test_unique_clause_path_is_enforced(store: Store) -> None:
    store.ensure_indexes()
    store.upsert(CLAUSE_VERSIONS, [clause("d1", "a", "one", 0)])
    with pytest.raises(DuplicateKeyError):
        store.upsert(CLAUSE_VERSIONS, [clause("d1", "a", "two", 1)])
    store.upsert(CLAUSE_VERSIONS, [clause("d2", "a", "two", 0)])  # same path, other document


def test_delete_documents_removes_their_clauses(store: Store) -> None:
    store.ensure_indexes()
    store.upsert(DOCUMENTS, [{"_id": "d1"}, {"_id": "d2"}])
    store.replace_clauses("d1", [clause("d1", "a", "x", 0), clause("d1", "b", "y", 1)], {})
    store.replace_clauses("d2", [clause("d2", "a", "z", 0)], {})
    result = store.delete_documents(["d1", "missing"])
    assert result.deleted == 3  # one document and its two clauses
    assert store.ids(DOCUMENTS) == {"d2"}
    assert store.count(CLAUSE_VERSIONS) == 1
    assert store.delete_documents([]).deleted == 0


def test_find_matches_dotted_fields_and_sorts_by_id(store: Store) -> None:
    store.upsert(DOCUMENTS, [
        {"_id": "b", "parse": {"status": "parsed"}}, {"_id": "a", "parse": {"status": "parsed"}},
        {"_id": "c", "parse": {"status": "no_text"}},
    ])  # fmt: skip
    assert [r["_id"] for r in store.find(DOCUMENTS, {"parse.status": "parsed"})] == ["a", "b"]


def test_snapshot_changes_exactly_when_contents_change(store: Store) -> None:
    empty = store.snapshot()
    assert set(empty) == set(COLLECTIONS)
    store.upsert(DOCUMENTS, [{"_id": "a", "x": 1}])
    one = store.snapshot()
    assert one[DOCUMENTS] != empty[DOCUMENTS]
    assert one[CLAUSE_VERSIONS] == empty[CLAUSE_VERSIONS]
    store.upsert(DOCUMENTS, [{"_id": "a", "x": 1}])
    assert store.snapshot() == one


def test_ensure_indexes_is_idempotent(store: Store) -> None:
    store.ensure_indexes()
    store.ensure_indexes()
    if isinstance(store, MongoStore):
        for name in COLLECTIONS:
            assert {i.name for i in INDEXES[name]} <= store.index_names(name)


def test_memory_store_hands_out_copies() -> None:
    store = MemoryStore()
    row = {"_id": "a", "nested": {"x": [1]}}
    store.upsert(DOCUMENTS, [row])
    row["nested"]["x"].append(2)  # type: ignore[index]
    fetched = store.get(DOCUMENTS, "a")
    assert fetched == {"_id": "a", "nested": {"x": [1]}}
    assert fetched is not None
    fetched["nested"]["x"].append(3)
    assert store.get(DOCUMENTS, "a") == {"_id": "a", "nested": {"x": [1]}}


def test_memory_store_unique_check_happens_before_any_change() -> None:
    store = MemoryStore()
    store.upsert(CLAUSE_VERSIONS, [clause("d1", "a", "one", 0), clause("d1", "b", "two", 1)])
    moved = {**clause("d1", "b", "two", 1), "path": "a"}  # would collide with row "a"
    with pytest.raises(DuplicateKeyError):
        store.upsert(CLAUSE_VERSIONS, [moved])
    assert store.get(CLAUSE_VERSIONS, moved["_id"])["path"] == "b"  # type: ignore[index]
    # The key "b" is still held by its row, so another row cannot take it.
    with pytest.raises(DuplicateKeyError):
        store.upsert(CLAUSE_VERSIONS, [clause("d1", "b", "three", 2)])


def test_write_stats_add_up() -> None:
    total = WriteStats()
    total += WriteStats(inserted=1, updated=2, unchanged=3, deleted=4)
    total += WriteStats(inserted=1)
    assert (total.inserted, total.changed) == (2, 8)
    assert str(total) == "2 inserted, 2 updated, 3 unchanged, 4 deleted"
