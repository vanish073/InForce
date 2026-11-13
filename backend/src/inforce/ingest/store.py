"""Content-addressed raw store and a canonical, hashable metadata store.

Raw bytes live at ``<root>/raw/ab/abcdef...`` keyed by their sha256, so storing the same bytes twice
is a no-op. Metadata lives in JSON Lines collections that are always written in canonical form
(sorted by ``_id``, sorted keys, no insignificant whitespace). Two stores holding the same records
therefore have byte-identical files, which is what the idempotency test compares. MongoDB replaces
the metadata store in Shift 04, keeping the same record shapes.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

type Record = dict[str, Any]

_SHA256_HEX = 64


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write(path: Path, data: bytes, *, durable: bool = True) -> None:
    """Write ``data`` to ``path`` so readers never see a partial file.

    ``durable`` also forces the bytes to disk before the rename (``fsync``), so the file survives a
    crash. Tests turn it off for speed; the write stays atomic either way.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            if durable:
                os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class RawStore:
    """Immutable blobs addressed by the sha256 of their bytes."""

    def __init__(self, root: Path, *, durable: bool = True) -> None:
        self.root = root / "raw"
        self.durable = durable

    def path_for(self, sha256: str) -> Path:
        if len(sha256) != _SHA256_HEX or any(c not in "0123456789abcdef" for c in sha256):
            raise ValueError(f"not a lowercase sha256 hex digest: {sha256!r}")
        return self.root / sha256[:2] / sha256

    def put(self, data: bytes) -> str:
        """Store ``data`` and return its sha256. Storing existing content writes nothing."""
        digest = sha256_hex(data)
        path = self.path_for(digest)
        if not path.exists():
            _atomic_write(path, data, durable=self.durable)
        return digest

    def get(self, sha256: str) -> bytes:
        """Return the bytes for ``sha256``, verifying them (a corrupted blob raises)."""
        data = self.path_for(sha256).read_bytes()
        if sha256_hex(data) != sha256:
            raise ValueError(f"raw store corruption: content of {sha256} does not match its name")
        return data

    def __contains__(self, sha256: object) -> bool:
        return isinstance(sha256, str) and self.path_for(sha256).exists()

    def digests(self) -> list[str]:
        """Every stored digest, sorted."""
        if not self.root.exists():
            return []
        return sorted(p.name for p in self.root.glob("??/*") if not p.name.startswith("."))

    def content_hash(self) -> str:
        """A hash of the store's contents: the sorted list of digests."""
        return sha256_hex("\n".join(self.digests()).encode("ascii"))


def canonical_json(value: Any) -> str:
    """One canonical JSON text for ``value``: sorted keys, compact, UTF-8 characters kept."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class Collection:
    """A dictionary of records keyed by ``_id``, persisted as canonical JSON Lines."""

    def __init__(self, path: Path, *, durable: bool = True) -> None:
        self.path = path
        self.durable = durable
        self._records: dict[str, Record] = {}
        if path.exists():
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if not line:
                    continue
                record = json.loads(line)
                if not isinstance(record, dict) or not isinstance(record.get("_id"), str):
                    raise ValueError(f"{path}:{number}: every record needs a string _id")
                self._records[record["_id"]] = record
        self._dirty = False

    def get(self, record_id: str) -> Record | None:
        record = self._records.get(record_id)
        return dict(record) if record is not None else None

    def upsert(self, record: Mapping[str, Any]) -> bool:
        """Insert or replace a record. Returns True if anything changed."""
        record_id = record.get("_id")
        if not isinstance(record_id, str) or not record_id:
            raise ValueError("record needs a non-empty string _id")
        new = json.loads(canonical_json(dict(record)))  # deep copy, JSON types only
        if self._records.get(record_id) == new:
            return False
        self._records[record_id] = new
        self._dirty = True
        return True

    def __len__(self) -> int:
        return len(self._records)

    def __iter__(self) -> Iterator[Record]:
        for record_id in sorted(self._records):
            yield dict(self._records[record_id])

    def dumps(self) -> bytes:
        lines = [canonical_json(self._records[key]) for key in sorted(self._records)]
        return ("\n".join(lines) + "\n").encode("utf-8") if lines else b""

    def save(self) -> None:
        if self._dirty or not self.path.exists():
            _atomic_write(self.path, self.dumps(), durable=self.durable)
            self._dirty = False

    def content_hash(self) -> str:
        return sha256_hex(self.dumps())


class Catalog:
    """The named metadata collections under ``<root>/catalog/``."""

    NAMES = ("documents", "fetch_log", "http_cache")

    def __init__(self, root: Path, *, durable: bool = True) -> None:
        self.root = root / "catalog"
        self.documents = Collection(self.root / "documents.jsonl", durable=durable)
        self.fetch_log = Collection(self.root / "fetch_log.jsonl", durable=durable)
        self.http_cache = Collection(self.root / "http_cache.jsonl", durable=durable)

    def collections(self) -> dict[str, Collection]:
        return {name: getattr(self, name) for name in self.NAMES}

    def save(self) -> None:
        for collection in self.collections().values():
            collection.save()

    def hashes(self) -> dict[str, str]:
        return {name: c.content_hash() for name, c in self.collections().items()}
