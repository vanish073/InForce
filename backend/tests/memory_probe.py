"""Peak memory of the serving process with its indexes loaded (run in a fresh interpreter).

Usage: python -m tests.memory_probe <clauses>

Builds the API exactly as ``inforce serve`` does (the real query encoder, one thread), over a
store holding ``<clauses>`` derived clause versions with stored vectors, runs a search through
the HTTP route (and a diff), and prints the peak resident set size in MB as JSON. The store is in
memory, so the number also counts the rows a MongoDB server would hold: it overestimates.
"""

from __future__ import annotations

import json
import resource
import sys
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from inforce.api.app import create_app
from inforce.domain.ids import text_sha
from inforce.retrieval.embed import DIMENSIONS, FastEmbedder, clause_input, embedding_id, encode
from inforce.store.base import MemoryStore
from inforce.store.schema import DERIVED_CLAUSES, EMBEDDINGS, SECTION_VERSIONS

PER_SECTION = 50
VALIDITY = [
    {
        "recorded_at": "2016-12-23",
        "valid": {"from": "2016-12-23", "until": None},
        "witness": [],
    }
]
WORDS = (
    "report", "bank", "transaction", "currency", "record", "customer", "beneficial", "owner",
    "FinCEN", "shall", "file", "within", "days", "information", "account",
)  # fmt: skip


def main(count: int) -> dict[str, float]:
    rng = np.random.default_rng(7)
    store = MemoryStore()
    embedder = FastEmbedder(threads=1)
    clauses, versions, vectors = [], [], []
    for start in range(0, count, PER_SECTION):
        section = f"1099.{start // PER_SECTION + 1}"
        ids = []
        for offset in range(min(PER_SECTION, count - start)):
            path = f"p{offset}"
            words = rng.choice(WORDS, size=int(rng.integers(20, 120)))
            text = " ".join(words) + "."
            clause_id = f"dc_{section}_{offset}"
            ids.append(clause_id)
            clauses.append({
                "_id": clause_id, "section": section, "section_lineage_id": f"ecfr:31/{section}",
                "lineage_id": f"cl_{section}_{offset}", "path": path, "kind": "paragraph",
                "marker": None, "heading": None, "level": 1, "text": text,
                "text_sha": text_sha(text), "source": "", "validity": VALIDITY,
                "first_recorded_at": "2016-12-23",
            })  # fmt: skip
            vector = rng.normal(size=DIMENSIONS).astype(np.float32)
            vector /= np.linalg.norm(vector)
            source = clause_input(section, path, None, text)
            vectors.append({"_id": embedding_id(embedder.model, source), "model": embedder.model,
                            "text_sha": text_sha(source), "dimensions": DIMENSIONS,
                            "vector": encode(vector)})  # fmt: skip
        versions.append({"_id": f"derived:31/{section}@2016-12-23~0", "section": section,
                         "lineage_id": f"ecfr:31/{section}", "start": "2016-12-23",
                         "heading": f"§ {section} Test.", "clause_ids": ids,
                         "validity": VALIDITY, "first_recorded_at": "2016-12-23"})  # fmt: skip
    store.upsert(DERIVED_CLAUSES, clauses)
    store.upsert(SECTION_VERSIONS, versions)
    store.upsert(EMBEDDINGS, vectors)
    del clauses, versions, vectors
    with TestClient(create_app(store, embedder=embedder)) as client:
        body = {"query": "beneficial owner report", "as_of": "2020-01-01"}
        response = client.post("/api/tools/search", json=body)
        hits = len(response.json()["data"]["hits"])
        version = "derived:31/1099.1@2016-12-23~0"  # the diff tool too (rapidfuzz, matching)
        diff = client.post("/api/tools/diff", json={"old_version": version, "new_version": version})
        assert diff.json()["data"]["counts"] == {"unchanged": PER_SECTION}
    return {"peak_mb": round(peak_mb(), 1), "hits": hits, "clauses": count}


def peak_mb() -> float:
    """This process's own peak resident set. Not ``ru_maxrss``: on Linux it survives the
    fork-and-exec that started this process, so under pytest it reported the test runner's peak
    whenever that was larger (Shift 09: 452 MB in CI for a 405 MB server). ``VmHWM`` belongs to
    this process's own address space, created at exec."""
    try:
        status = Path("/proc/self/status").read_text(encoding="ascii")
    except OSError:
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024  # KB on Linux
    kilobytes = int(status.split("VmHWM:")[1].split()[0])
    return kilobytes / 1024


if __name__ == "__main__":
    print(json.dumps(main(int(sys.argv[1]))))
