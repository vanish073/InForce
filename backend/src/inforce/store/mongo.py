"""The MongoDB store (DESIGN §5, ADR-009), with the write semantics of ``store.base``.

Rows are written with ``UpdateOne(..., upsert=True)``: ``$set`` for the fields the loader owns,
``$setOnInsert`` for fields later stages own. MongoDB skips a ``$set`` that changes nothing, so
``modified_count`` counts real changes and a reload reports every row unchanged.

A document's clauses are replaced stale-rows-first (see ``store.base``). This is not one
transaction: a load killed midway can leave one document's clauses half replaced, and the next
load converges, because every write is idempotent and the clause set is recomputed from the text.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pymongo import ASCENDING, DESCENDING, MongoClient, UpdateOne
from pymongo.database import Database
from pymongo.errors import BulkWriteError, PyMongoError

from inforce.store.base import (
    DocumentFilter,
    DuplicateKeyError,
    Record,
    WriteStats,
    snapshot_hash,
)
from inforce.store.schema import CLAUSE_VERSIONS, COLLECTIONS, DOCUMENTS, INDEXES

DEFAULT_URI = "mongodb://localhost:27017/inforce?replicaSet=rs0&directConnection=true"
DEFAULT_DATABASE = "inforce"
_BATCH = 1000


class StoreUnavailableError(RuntimeError):
    """MongoDB could not be reached (not running, wrong URI)."""


_CREDENTIALS = re.compile(r"(?<=://)([^/@:]*)(:[^/@]*)?@")


def redact(uri: str) -> str:
    """The URI with its password replaced, safe to print or log."""
    return _CREDENTIALS.sub(lambda m: f"{m.group(1)}:***@" if m.group(2) else m.group(0), uri)


def connect(uri: str, *, database: str | None = None, timeout_ms: int = 5000) -> MongoStore:
    """Connect and check the server answers; the database comes from the URI unless given."""
    client: MongoClient[Record] = MongoClient(
        uri, serverSelectionTimeoutMS=timeout_ms, tz_aware=True
    )
    try:
        client.admin.command("ping")
    except PyMongoError as error:
        client.close()
        message = f"cannot reach MongoDB at {redact(uri)}: {redact(str(error))}"
        raise StoreUnavailableError(message) from error
    db = client[database] if database else client.get_default_database(DEFAULT_DATABASE)
    return MongoStore(client, db)


def _update(row: Mapping[str, Any], on_insert: Mapping[str, Any] | None) -> UpdateOne:
    fields = {k: v for k, v in row.items() if k != "_id"}
    update: dict[str, Any] = {"$set": fields}
    insert_only = {k: v for k, v in (on_insert or {}).items() if k not in fields}
    if insert_only:
        update["$setOnInsert"] = insert_only
    return UpdateOne({"_id": row["_id"]}, update, upsert=True)


def _document_query(where: DocumentFilter) -> dict[str, Any]:
    """The MongoDB query for ``where``; same meaning as ``DocumentFilter.matches``."""
    query: dict[str, Any] = {}
    for field in ("source_kind", "kind", "lineage_id"):
        value = getattr(where, field)
        if value is not None:
            query[field] = value
    if where.part is not None:
        query["cfr_refs.part"] = where.part
    if where.q:
        pattern = {"$regex": re.escape(where.q), "$options": "i"}
        query["$or"] = [{"_id": pattern}, {"citation": pattern}, {"title": pattern}]
    return query


class MongoStore:
    def __init__(self, client: MongoClient[Record], db: Database[Record]) -> None:
        self.client = client
        self.db = db

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> MongoStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def ensure_indexes(self) -> None:
        for name in COLLECTIONS:
            for index in INDEXES[name]:
                keys = [(f, ASCENDING if d == 1 else DESCENDING) for f, d in index.keys]
                self.db[name].create_index(keys, name=index.name, unique=index.unique)

    def upsert(
        self,
        collection: str,
        rows: Sequence[Mapping[str, Any]],
        on_insert: Mapping[str, Any] | None = None,
    ) -> WriteStats:
        stats = WriteStats()
        for start in range(0, len(rows), _BATCH):
            batch = rows[start : start + _BATCH]
            for row in batch:
                if not isinstance(row.get("_id"), str) or not row["_id"]:
                    raise ValueError("every row needs a non-empty string _id")
            try:
                result = self.db[collection].bulk_write([_update(r, on_insert) for r in batch])
            except BulkWriteError as error:
                codes = {e.get("code") for e in error.details.get("writeErrors", [])}
                if 11000 in codes:  # duplicate key: the same error the in-memory store raises
                    raise DuplicateKeyError(f"{collection}: {error.details}") from error
                raise
            stats.inserted += result.upserted_count
            stats.updated += result.modified_count
            stats.unchanged += result.matched_count - result.modified_count
        return stats

    def append(self, collection: str, rows: Sequence[Mapping[str, Any]]) -> WriteStats:
        stats = WriteStats()
        for start in range(0, len(rows), _BATCH):
            batch = rows[start : start + _BATCH]
            for row in batch:
                if not isinstance(row.get("_id"), str) or not row["_id"]:
                    raise ValueError("every row needs a non-empty string _id")
            updates = [
                UpdateOne({"_id": r["_id"]},
                          {"$setOnInsert": {k: v for k, v in r.items() if k != "_id"}},
                          upsert=True)
                for r in batch
            ]  # fmt: skip
            try:
                result = self.db[collection].bulk_write(updates, ordered=True)
            except BulkWriteError as error:
                codes = {e.get("code") for e in error.details.get("writeErrors", [])}
                if 11000 in codes:
                    raise DuplicateKeyError(f"{collection}: {error.details}") from error
                raise
            stats.inserted += result.upserted_count
            stats.unchanged += len(batch) - result.upserted_count
        return stats

    def replace_clauses(
        self, doc_id: str, rows: Sequence[Mapping[str, Any]], on_insert: Mapping[str, Any]
    ) -> WriteStats:
        if any(row.get("doc_id") != doc_id for row in rows):
            raise ValueError(f"every clause row must belong to {doc_id}")
        keep = [row["_id"] for row in rows]
        deleted = self.db[CLAUSE_VERSIONS].delete_many({"doc_id": doc_id, "_id": {"$nin": keep}})
        stats = self.upsert(CLAUSE_VERSIONS, rows, on_insert)
        stats.deleted += deleted.deleted_count
        return stats

    def delete_documents(self, doc_ids: Iterable[str]) -> WriteStats:
        ids = sorted(set(doc_ids))
        stats = WriteStats()
        if ids:
            clauses = self.db[CLAUSE_VERSIONS].delete_many({"doc_id": {"$in": ids}})
            documents = self.db[DOCUMENTS].delete_many({"_id": {"$in": ids}})
            stats.deleted = clauses.deleted_count + documents.deleted_count
        return stats

    def delete_ids(self, collection: str, ids: Iterable[str]) -> WriteStats:
        stats = WriteStats()
        chosen = sorted(set(ids))
        for start in range(0, len(chosen), _BATCH):
            result = self.db[collection].delete_many(
                {"_id": {"$in": chosen[start : start + _BATCH]}}
            )
            stats.deleted += result.deleted_count
        return stats

    def ids(self, collection: str) -> set[str]:
        return {str(row["_id"]) for row in self.db[collection].find({}, {"_id": 1})}

    def get(self, collection: str, row_id: str) -> Record | None:
        return self.db[collection].find_one({"_id": row_id})

    def find(self, collection: str, query: Mapping[str, Any]) -> list[Record]:
        return list(self.db[collection].find(dict(query)).sort("_id", ASCENDING))

    def count(self, collection: str) -> int:
        return self.db[collection].count_documents({})

    def snapshot(self) -> dict[str, str]:
        return {
            name: snapshot_hash(self.db[name].find({}).sort("_id", ASCENDING))
            for name in COLLECTIONS
        }

    def search_documents(
        self, where: DocumentFilter, *, after: str | None, limit: int
    ) -> list[Record]:
        query = _document_query(where)
        if after is not None:
            query = {"$and": [query, {"_id": {"$gt": after}}]}
        cursor = self.db[DOCUMENTS].find(query).sort("_id", ASCENDING).limit(limit)
        return list(cursor)

    def count_documents(self, where: DocumentFilter) -> int:
        return self.db[DOCUMENTS].count_documents(_document_query(where))

    def clause_page(self, doc_id: str, *, offset: int, limit: int) -> list[Record]:
        query = {"doc_id": doc_id, "order": {"$gte": offset}}
        cursor = self.db[CLAUSE_VERSIONS].find(query).sort("order", ASCENDING).limit(limit)
        return list(cursor)  # served by the (doc_id, order) index: no skip

    def count_clauses(self, doc_id: str) -> int:
        return self.db[CLAUSE_VERSIONS].count_documents({"doc_id": doc_id})

    def index_names(self, collection: str) -> set[str]:
        return set(self.db[collection].index_information())
