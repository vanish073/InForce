"""Embeddings: the model, the text a clause is embedded as, and the cache (DESIGN §9).

Corpus vectors are computed offline (``inforce embed``) and stored in ``embeddings`` keyed by
``h(model, text_sha)`` (``vector``: little-endian float32 as base64), so no text is embedded twice
and the serving process only loads vectors and the small query encoder. ``HashEmbedder`` is a
deterministic stand-in for tests: a bag of hashed tokens, so it needs no model download and still
ranks overlapping texts higher.
"""

from __future__ import annotations

import base64
import hashlib
import os
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import numpy.typing as npt

from inforce.domain.ids import stable_id, text_sha
from inforce.retrieval.tokenize import tokens

MODEL = "BAAI/bge-small-en-v1.5"
DIMENSIONS = 384
BATCH = 8
CACHE_ENV = "INFORCE_MODEL_CACHE"  # where the model files live (baked into the image)

type Vector = npt.NDArray[np.float32]


class Embedder(Protocol):
    model: str
    dimensions: int
    min_similarity: float  # below this a vector neighbour is not a match (diagnostics)

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]: ...

    def embed_query(self, text: str) -> Vector: ...


def model_cache() -> Path:
    return Path(os.environ.get(CACHE_ENV) or Path.home() / ".cache" / "inforce" / "fastembed")


class FastEmbedder:
    """``BAAI/bge-small-en-v1.5`` through ONNX (``fastembed``): 384 dimensions, unit length."""

    model = MODEL
    dimensions = DIMENSIONS
    # Calibrated on the corpus (eval/retrieval): unrelated queries stay below it.
    min_similarity = 0.62

    def __init__(self, *, cache_dir: Path | None = None, threads: int | None = 1) -> None:
        """``threads=1`` for the serving process (one query at a time, least memory);
        ``None`` (every core) for embedding the corpus offline."""
        from fastembed import TextEmbedding  # imported here: loading it costs memory

        self._model: Any = TextEmbedding(
            MODEL, cache_dir=str(cache_dir or model_cache()), threads=threads
        )

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        # Small batches: a batch is padded to its longest text (up to 512 tokens), and ONNX
        # Runtime keeps the largest buffer it allocated, so big batches of long clauses cost
        # gigabytes on the machine that embeds the corpus.
        vectors = self._model.embed(list(texts), batch_size=BATCH)
        return [np.asarray(v, dtype=np.float32) for v in vectors]

    def embed_query(self, text: str) -> Vector:
        (vector,) = self._model.query_embed([text])
        return np.asarray(vector, dtype=np.float32)


class HashEmbedder:
    """Deterministic test double: hashed token counts, normalised."""

    model = "test/hash-384"
    dimensions = DIMENSIONS
    min_similarity = 0.3

    def _vector(self, text: str) -> Vector:
        vector = np.zeros(DIMENSIONS, dtype=np.float32)
        for token in tokens(text):
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            vector[int.from_bytes(digest[:4], "little") % DIMENSIONS] += 1.0
        norm = float(np.linalg.norm(vector))
        return vector / norm if norm else vector

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> Vector:
        return self._vector(text)


def designation(path: str) -> str:
    """The CFR designation of a path: ``a/1/ii`` → ``(a)(1)(ii)``. Blocks that are not
    paragraphs (``text-1``, ``table-1``, ``image-3``) are cited by their paragraph, and a repeated
    label's suffix (``ii~2``) is dropped."""
    return "".join(
        f"({segment.split('~')[0]})"
        for segment in path.split("/")
        if segment and "-" not in segment
    )


def clause_input(section: str, path: str, heading: str | None, text: str) -> str:
    """What a clause is embedded as: its citation, then its heading and text."""
    lead = f"§ {section}{designation(path)}"
    body = text if not heading or text.startswith(heading) else f"{heading}. {text}"
    return f"{lead} {body}".strip()


def embedding_id(model: str, text: str) -> str:
    return "em_" + stable_id("embedding", model, text_sha(text))


def encode(vector: Vector) -> str:
    """Little-endian float32, base64: compact, and plain JSON in both stores."""
    return base64.b64encode(np.asarray(vector, dtype="<f4").tobytes()).decode("ascii")


def decode(data: str, dimensions: int) -> Vector:
    vector = np.frombuffer(base64.b64decode(data), dtype="<f4")
    if vector.shape != (dimensions,):
        raise ValueError(f"a stored vector has {vector.shape[0]} dimensions, not {dimensions}")
    return vector.astype(np.float32)


def embedding_rows(
    embedder: Embedder, inputs: Iterable[str], known: set[str]
) -> list[dict[str, Any]]:
    """Rows for every input whose embedding is not cached yet (``known`` holds cached ids)."""
    missing: dict[str, str] = {}
    for text in inputs:
        row_id = embedding_id(embedder.model, text)
        if row_id not in known:
            missing.setdefault(row_id, text)
    ids, texts = list(missing), list(missing.values())
    rows = []
    for start in range(0, len(texts), 64):
        batch = embedder.embed_documents(texts[start : start + 64])
        for row_id, text, vector in zip(ids[start : start + 64], texts[start : start + 64], batch,
                                        strict=True):  # fmt: skip
            rows.append({
                "_id": row_id, "model": embedder.model, "text_sha": text_sha(text),
                "dimensions": embedder.dimensions, "vector": encode(vector),
            })  # fmt: skip
    return rows
