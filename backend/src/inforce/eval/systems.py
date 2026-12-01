"""Systems under test (EVALUATION §2), each answering a task with cited text.

Until the model layer exists (Shift 09) every system answers **extractively**: it retrieves its
top ``DEPTH`` results (what an answer model would read) and cites the best ``CITE`` of them; the
answer is their text. This measures exactly what retrieval puts in front of a model, at no cost;
the variants with an answer model run from Shift 09 on.

* **B0** plain vector RAG over chunks of every document (every eCFR section version, every Federal
  Register rule and proposed rule), no dates.
* **B1** B0, ignoring documents published after ``as_of``.
* **B2** B0 over today's eCFR only (the latest version of each section).
* **R** InForce, rules only: the read tools over the derived rows, with the task's ``known_at``.

Chunks are 350 words (about 470 tokens), not EVALUATION's 800 tokens: ``bge-small`` reads at most
512 tokens and would silently cut a longer chunk. A chunk never crosses a document, nor the border
between a Federal Register document's commentary and its regulatory text.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Protocol

import numpy as np
import numpy.typing as npt

from inforce.domain.ids import text_sha
from inforce.eval.labels import line
from inforce.parse.document import ECFR_SECTION_VERSION, FR_DOCUMENT
from inforce.parse.run import parse_catalog
from inforce.parse.tree import Clause, ClauseKind
from inforce.retrieval.embed import Embedder
from inforce.tools.read import ReadContext, call

DEPTH = 8
CITE = 3
CHUNK_WORDS = 350

REGULATION = "regulation"  # eCFR text, or InForce's derived text
FR_REGTEXT = "fr_regtext"  # a section as a Federal Register document quotes it
FR_COMMENTARY = "fr_commentary"  # preamble and supplementary information


@dataclass(frozen=True, slots=True)
class Cited:
    ref: str
    text: str
    doc_id: str
    doc_kind: str  # section | rule | proposed_rule | ...
    section: str | None
    region: str


@dataclass(slots=True)
class Output:
    citations: list[Cited]  # what the answer cites
    context: list[Cited]  # everything retrieved (what an answer model would read)
    hand_off: str | None = None
    note: str = ""
    text: str | None = None  # a model's answer; extractive systems answer with what they cite

    @property
    def answer(self) -> str:
        if self.text is not None:
            return self.text
        return " ".join(c.text for c in self.citations)


class System(Protocol):
    name: str

    def answer(self, question: str, as_of: date, known_at: date) -> Output: ...


# -- chunks ---------------------------------------------------------------------------------------

type Line = tuple[str, str | None, str]  # (region, section, text)


@dataclass(frozen=True, slots=True)
class Chunk:
    id: str
    doc_id: str
    doc_kind: str
    section: str | None
    region: str
    published: date
    latest: bool  # the latest eCFR version of its section (B2's index)
    text: str


def _regions(root: Clause) -> Iterable[Line]:
    """``(region, section, line)`` for every clause of a Federal Register document."""

    def visit(clause: Clause, section: str | None) -> Iterable[Line]:
        if clause.kind is ClauseKind.SECTION and clause.attrs.get("identifier"):
            section = str(clause.attrs["identifier"])
        text = line(clause)
        if text:
            yield (FR_REGTEXT if section else FR_COMMENTARY), section, text
        for child in clause.children:
            yield from visit(child, section)

    yield from visit(root, None)


def _chunk(lines: Iterable[Line], size: int) -> Iterable[Line]:
    region: str = ""
    section: str | None = None
    words: list[str] = []
    for line_region, line_section, text in lines:
        if words and (line_region, line_section) != (region, section):
            yield region, section, " ".join(words)
            words = []
        region, section = line_region, line_section
        for word in text.split():
            words.append(word)
            if len(words) >= size:
                yield region, section, " ".join(words)
                words = []
    if words:
        yield region, section, " ".join(words)


def build_chunks(data_dir: Path, *, size: int = CHUNK_WORDS) -> list[Chunk]:
    chunks: list[Chunk] = []
    latest: dict[str, str] = {}  # section → its latest version date
    for outcome in parse_catalog(data_dir):
        record, parsed = outcome.record, outcome.parsed
        if parsed is None:
            continue
        doc_id = str(record["_id"])
        lines: list[Line]
        if record["source_kind"] == ECFR_SECTION_VERSION:
            name = str(record["citation"]).rsplit(" ", 1)[-1]
            latest[name] = max(latest.get(name, ""), str(record["version_date"]))
            published = date.fromisoformat(min(record["issue_dates"]))
            lines = [(REGULATION, name, line(c)) for c in parsed.clauses() if line(c)]
        elif record["source_kind"] == FR_DOCUMENT:
            published = date.fromisoformat(str(record["publication_date"]))
            lines = list(_regions(parsed.root))
        else:
            continue
        for index, (region, section, text) in enumerate(_chunk(lines, size)):
            chunks.append(Chunk(
                id=f"{doc_id}#chunk-{index}", doc_id=doc_id, doc_kind=str(record["kind"]),
                section=section, region=region, published=published, latest=False, text=text,
            ))  # fmt: skip
    return [
        Chunk(c.id, c.doc_id, c.doc_kind, c.section, c.region, c.published,
              c.doc_kind == "section" and c.doc_id.endswith("@" + latest.get(c.section or "", "")),
              c.text)
        for c in chunks
    ]  # fmt: skip


class VectorCache:
    """Embeddings of evaluation texts, keyed by ``(model, text_sha)``, in one local ``.npz`` file
    (under the git-ignored data dir): no text is embedded twice across runs."""

    def __init__(self, path: Path, embedder: Embedder) -> None:
        self.path = path
        self.embedder = embedder
        self.vectors: dict[str, npt.NDArray[np.float32]] = {}
        if path.exists():
            with np.load(path) as stored:
                keys = [str(k) for k in stored["keys"]]
                for key, vector in zip(keys, stored["vectors"], strict=True):
                    self.vectors[key] = np.asarray(vector, dtype=np.float32)

    def matrix(self, texts: Sequence[str]) -> npt.NDArray[np.float32]:
        keys = [text_sha(t) for t in texts]
        missing = {k: t for k, t in zip(keys, texts, strict=True) if k not in self.vectors}
        if missing:
            order = list(missing)
            for start in range(0, len(order), 256):
                batch = order[start : start + 256]
                vectors = self.embedder.embed_documents([missing[k] for k in batch])
                for key, vector in zip(batch, vectors, strict=True):
                    self.vectors[key] = vector
                self.save()
        return np.stack([self.vectors[k] for k in keys]) if keys else np.zeros((0, 0), np.float32)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        keys = sorted(self.vectors)
        np.savez(self.path, keys=np.array(keys), vectors=np.stack([self.vectors[k] for k in keys]))


def _cited(chunk: Chunk) -> Cited:
    return Cited(chunk.id, chunk.text, chunk.doc_id, chunk.doc_kind, chunk.section, chunk.region)


@dataclass(slots=True)
class ChunkSystem:
    """B0, B1 or B2."""

    name: str
    chunks: list[Chunk]
    matrix: npt.NDArray[np.float32]
    embedder: Embedder
    publication_filter: bool = False
    latest_only: bool = False

    def answer(self, question: str, as_of: date, known_at: date) -> Output:
        mask = np.ones(len(self.chunks), dtype=np.bool_)
        if self.publication_filter:
            mask &= np.array([c.published <= as_of for c in self.chunks])
        if self.latest_only:
            mask &= np.array([c.latest for c in self.chunks])
        scores = np.where(mask, self.matrix @ self.embedder.embed_query(question), -np.inf)
        order = [
            int(i) for i in np.argsort(-scores, kind="stable")[:DEPTH] if np.isfinite(scores[i])
        ]
        context = [_cited(self.chunks[i]) for i in order]
        return Output(citations=context[:CITE], context=context)


@dataclass(slots=True)
class RulesSystem:
    """R: InForce's read tools, no model; hands off when the tools find nothing in force."""

    context: ReadContext
    name: str = "R"
    hand_offs: dict[str, str] = field(default_factory=lambda: {
        "NO_MATCH": "OUT_OF_COVERAGE", "NO_MATCH_IN_FORCE": "NOT_IN_FORCE",
    })  # fmt: skip

    def answer(self, question: str, as_of: date, known_at: date) -> Output:
        reader = self.context.at(known_at)
        out = call(
            reader, "search", {"query": question[:500], "as_of": as_of.isoformat(), "k": DEPTH}
        )
        if "error" in out:
            code = out["error"]["code"]
            return Output(
                [], [], hand_off=self.hand_offs.get(code, code), note=out["error"]["reason"]
            )
        context = []
        for hit in out["data"]["hits"]:
            clause = reader.corpus.clauses[reader.corpus.position[hit["clause_id"]]]
            context.append(Cited(clause.id, clause.text, f"derived:31/{clause.section}", "section",
                                 clause.section, REGULATION))  # fmt: skip
        return Output(citations=context[:CITE], context=context)
