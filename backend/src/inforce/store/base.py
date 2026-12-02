"""The store interface the loader writes through, and an in-memory implementation.

``MongoStore`` (``store.mongo``) is the real one. ``MemoryStore`` has the same semantics (upsert
with insert-only fields, replace-a-document's-clauses, unique indexes enforced) and backs the fast
tests. The idempotency tests run against both whenever a MongoDB is available (CI always has one).

Write semantics, shared by both:

* ``upsert``: a row is matched by ``_id``. A new row is inserted with its fields plus the
  insert-only fields; an existing row gets its fields set (other fields are left alone). A row
  whose fields already hold those values is *unchanged*, and nothing is written.
* ``replace_clauses``: after the call, the document's clause rows are exactly the given ids.
  Stale rows are deleted first, so a path whose text changed (same path, new id) never collides
  with its old row on the unique ``(doc_id, path)`` index.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from inforce.ingest.store import canonical_json, sha256_hex
from inforce.store.schema import CLAUSE_VERSIONS, COLLECTIONS, DOCUMENTS, FETCH_LOG, INDEXES

type Record = dict[str, Any]


@dataclass(slots=True)
class WriteStats:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    deleted: int = 0

    def __iadd__(self, other: WriteStats) -> WriteStats:
        self.inserted += other.inserted
        self.updated += other.updated
        self.unchanged += other.unchanged
        self.deleted += other.deleted
        return self

    @property
    def changed(self) -> int:
        return self.inserted + self.updated + self.deleted

    def __str__(self) -> str:
        return (
            f"{self.inserted} inserted, {self.updated} updated, {self.unchanged} unchanged, "
            f"{self.deleted} deleted"
        )


@dataclass(frozen=True, slots=True)
class DocumentFilter:
    """Which documents to list. Every given field must match; ``q`` is a case-insensitive
    substring of the id, the citation or the title."""

    source_kind: str | None = None
    kind: str | None = None
    part: str | None = None  # any of the document's cfr_refs
    lineage_id: str | None = None
    q: str | None = None

    def matches(self, row: Mapping[str, Any]) -> bool:
        for field in ("source_kind", "kind", "lineage_id"):
            wanted = getattr(self, field)
            if wanted is not None and row.get(field) != wanted:
                return False
        if self.part is not None and not any(
            ref.get("part") == self.part for ref in row.get("cfr_refs") or []
        ):
            return False
        if self.q:
            needle = self.q.lower()
            haystacks = (row.get("_id"), row.get("citation"), row.get("title"))
            if not any(needle in str(h or "").lower() for h in haystacks):
                return False
        return True


class Store(Protocol):
    def ensure_indexes(self) -> None: ...

    def upsert(
        self,
        collection: str,
        rows: Sequence[Mapping[str, Any]],
        on_insert: Mapping[str, Any] | None = None,
    ) -> WriteStats: ...

    def replace_clauses(
        self, doc_id: str, rows: Sequence[Mapping[str, Any]], on_insert: Mapping[str, Any]
    ) -> WriteStats: ...

    def delete_documents(self, doc_ids: Iterable[str]) -> WriteStats: ...

    def append(self, collection: str, rows: Sequence[Mapping[str, Any]]) -> WriteStats:
        """Insert rows whose ``_id`` is new; leave existing rows untouched (``unchanged``)."""
        ...

    def delete_ids(self, collection: str, ids: Iterable[str]) -> WriteStats: ...

    def ids(self, collection: str) -> set[str]: ...

    def get(self, collection: str, row_id: str) -> Record | None: ...

    def find(self, collection: str, query: Mapping[str, Any]) -> list[Record]: ...

    def count(self, collection: str) -> int: ...

    def snapshot(self) -> dict[str, str]: ...

    # -- reads for the API -------------------------------------------------------------------

    def search_documents(
        self, where: DocumentFilter, *, after: str | None, limit: int
    ) -> list[Record]: ...

    def count_documents(self, where: DocumentFilter) -> int: ...

    def clause_page(self, doc_id: str, *, offset: int, limit: int) -> list[Record]: ...

    def count_clauses(self, doc_id: str) -> int: ...


def snapshot_hash(rows: Iterable[Mapping[str, Any]]) -> str:
    """sha256 of the rows in canonical JSON, sorted by ``_id``: equal contents, equal hash."""
    ordered = sorted(rows, key=lambda row: str(row["_id"]))
    return sha256_hex("\n".join(canonical_json(dict(row)) for row in ordered).encode("utf-8"))


def _require_id(row: Mapping[str, Any]) -> str:
    row_id = row.get("_id")
    if not isinstance(row_id, str) or not row_id:
        raise ValueError("every row needs a non-empty string _id")
    return row_id


def _lookup(row: Mapping[str, Any], dotted: str) -> Any:
    value: Any = row
    for part in dotted.split("."):
        if not isinstance(value, Mapping):
            return None
        value = value.get(part)
    return value


class DuplicateKeyError(ValueError):
    """A write would break a unique index (the in-memory twin of pymongo's DuplicateKeyError)."""


class MemoryStore:
    """Collections as dictionaries. Values are deep-copied in and out, as a database would."""

    def __init__(self) -> None:
        self.data: dict[str, dict[str, Record]] = {name: {} for name in COLLECTIONS}
        # Unique index contents: (collection, index name) → key → row id.
        self._keys: dict[tuple[str, str], dict[tuple[Any, ...], str]] = {
            (name, index.name): {}
            for name in COLLECTIONS
            for index in INDEXES[name]
            if index.unique
        }

    def ensure_indexes(self) -> None:
        return None  # unique indexes are checked on every write

    def _unique_keys(
        self, collection: str, row: Mapping[str, Any]
    ) -> list[tuple[str, tuple[Any, ...]]]:
        return [
            (index.name, tuple(canonical_json(_lookup(row, f)) for f in index.fields))
            for index in INDEXES[collection]
            if index.unique
        ]

    def _put(self, collection: str, row: Record) -> None:
        """Store ``row``, keeping the unique indexes exact; raise before changing anything."""
        old = self.data[collection].get(row["_id"])
        new_keys = self._unique_keys(collection, row)
        for name, key in new_keys:
            holder = self._keys[(collection, name)].get(key)
            if holder is not None and holder != row["_id"]:
                raise DuplicateKeyError(f"{collection}.{name}: duplicate key {key!r}")
        if old is not None:
            self._drop_keys(collection, old)
        for name, key in new_keys:
            self._keys[(collection, name)][key] = row["_id"]
        self.data[collection][row["_id"]] = row

    def _drop_keys(self, collection: str, row: Mapping[str, Any]) -> None:
        for name, key in self._unique_keys(collection, row):
            if self._keys[(collection, name)].get(key) == row["_id"]:
                del self._keys[(collection, name)][key]

    def _delete(self, collection: str, row_id: str) -> bool:
        row = self.data[collection].pop(row_id, None)
        if row is None:
            return False
        self._drop_keys(collection, row)
        return True

    def upsert(
        self,
        collection: str,
        rows: Sequence[Mapping[str, Any]],
        on_insert: Mapping[str, Any] | None = None,
    ) -> WriteStats:
        table = self.data[collection]
        stats = WriteStats()
        for row in rows:
            row_id = _require_id(row)
            existing = table.get(row_id)
            if existing is None:
                self._put(
                    collection, {**copy.deepcopy(dict(on_insert or {})), **copy.deepcopy(dict(row))}
                )
                stats.inserted += 1
                continue
            merged = {**existing, **copy.deepcopy(dict(row))}
            if merged == existing:
                stats.unchanged += 1
                continue
            self._put(collection, merged)
            stats.updated += 1
        return stats

    def append(self, collection: str, rows: Sequence[Mapping[str, Any]]) -> WriteStats:
        stats = WriteStats()
        for row in rows:
            row_id = _require_id(row)
            if row_id in self.data[collection]:
                stats.unchanged += 1
                continue
            self._put(collection, copy.deepcopy(dict(row)))
            stats.inserted += 1
        return stats

    def replace_clauses(
        self, doc_id: str, rows: Sequence[Mapping[str, Any]], on_insert: Mapping[str, Any]
    ) -> WriteStats:
        keep = {_require_id(row) for row in rows}
        if any(row.get("doc_id") != doc_id for row in rows):
            raise ValueError(f"every clause row must belong to {doc_id}")
        table = self.data[CLAUSE_VERSIONS]
        stale = [k for k, v in table.items() if v.get("doc_id") == doc_id and k not in keep]
        for row_id in stale:
            self._delete(CLAUSE_VERSIONS, row_id)
        stats = self.upsert(CLAUSE_VERSIONS, rows, on_insert)
        stats.deleted += len(stale)
        return stats

    def delete_documents(self, doc_ids: Iterable[str]) -> WriteStats:
        stats = WriteStats()
        for doc_id in sorted(set(doc_ids)):
            stats += self.replace_clauses(doc_id, [], {})
            stats.deleted += self._delete(DOCUMENTS, doc_id)
        return stats

    def delete_ids(self, collection: str, ids: Iterable[str]) -> WriteStats:
        stats = WriteStats()
        for row_id in sorted(set(ids)):
            stats.deleted += self._delete(collection, row_id)
        return stats

    def ids(self, collection: str) -> set[str]:
        return set(self.data[collection])

    def get(self, collection: str, row_id: str) -> Record | None:
        row = self.data[collection].get(row_id)
        return copy.deepcopy(row) if row is not None else None

    def find(self, collection: str, query: Mapping[str, Any]) -> list[Record]:
        """Rows whose fields equal ``query``'s values (dotted paths allowed), sorted by ``_id``."""
        found = [
            copy.deepcopy(row)
            for row in self.data[collection].values()
            if all(_lookup(row, field) == value for field, value in query.items())
        ]
        return sorted(found, key=lambda row: str(row["_id"]))

    def count(self, collection: str) -> int:
        return len(self.data[collection])

    def search_documents(
        self, where: DocumentFilter, *, after: str | None, limit: int
    ) -> list[Record]:
        """Matching documents with ``_id`` after ``after``, in ``_id`` order, at most ``limit``."""
        found = sorted(
            (row for key, row in self.data[DOCUMENTS].items()
             if (after is None or key > after) and where.matches(row)),
            key=lambda row: str(row["_id"]),
        )  # fmt: skip
        return [copy.deepcopy(row) for row in found[:limit]]

    def count_documents(self, where: DocumentFilter) -> int:
        return sum(where.matches(row) for row in self.data[DOCUMENTS].values())

    def clause_page(self, doc_id: str, *, offset: int, limit: int) -> list[Record]:
        """A document's clauses with ``order >= offset``, in order, at most ``limit``."""
        rows = sorted(
            (row for row in self.data[CLAUSE_VERSIONS].values()
             if row.get("doc_id") == doc_id and row["order"] >= offset),
            key=lambda row: int(row["order"]),
        )  # fmt: skip
        return [copy.deepcopy(row) for row in rows[:limit]]

    def count_clauses(self, doc_id: str) -> int:
        return sum(row.get("doc_id") == doc_id for row in self.data[CLAUSE_VERSIONS].values())

    def snapshot(self) -> dict[str, str]:
        return {name: snapshot_hash(self.data[name].values()) for name in COLLECTIONS}


__all__ = [
    "CLAUSE_VERSIONS",
    "DOCUMENTS",
    "FETCH_LOG",
    "DocumentFilter",
    "DuplicateKeyError",
    "MemoryStore",
    "Record",
    "Store",
    "WriteStats",
    "snapshot_hash",
]
