"""Typed inputs and outputs of the read tools (DESIGN §11), as strict Pydantic models.

Every read tool requires ``as_of`` (no default date). ``known_at`` is not an input: it comes from
the run's context (replay sets it), so a model can never ask about knowledge it should not have.
Results travel in an envelope, ``{"tool": ..., "data": ...}`` or ``{"tool": ..., "error": ...}``.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ErrorCode(StrEnum):
    NO_MATCH = "NO_MATCH"
    NO_MATCH_IN_FORCE = "NO_MATCH_IN_FORCE"
    WITHDRAWN_AS_OF = "WITHDRAWN_AS_OF"
    NOT_YET_EFFECTIVE = "NOT_YET_EFFECTIVE"
    UNKNOWN_REFERENCE = "UNKNOWN_REFERENCE"
    AMBIGUOUS_REFERENCE = "AMBIGUOUS_REFERENCE"
    INVALID_ARGUMENT = "INVALID_ARGUMENT"


HINTS: dict[ErrorCode, str] = {
    ErrorCode.NO_MATCH: "rephrase, or hand_off(OUT_OF_COVERAGE)",
    ErrorCode.NO_MATCH_IN_FORCE: "follow the successors listed (ids only)",
    ErrorCode.WITHDRAWN_AS_OF: "follow the successors; the withdrawal edges are given",
    ErrorCode.NOT_YET_EFFECTIVE: "it takes effect on effective_from",
    ErrorCode.UNKNOWN_REFERENCE: "try resolve_reference, or hand off",
    ErrorCode.AMBIGUOUS_REFERENCE: "pick one of the candidates",
    ErrorCode.INVALID_ARGUMENT: "fix the field named and call again",
}


CandidateKind = Literal["section", "paragraph", "part", "subpart", "chapter", "fr_document"]
DiffKind = Literal["unchanged", "modified", "renumbered", "inserted", "deleted"]


class Candidate(_Model):
    kind: CandidateKind
    ref: str  # "31 CFR 1010.380(b)", "fr:2022-21020"
    title: str | None = None
    score: float
    reason: str


class ToolError(_Model):
    code: ErrorCode
    reason: str
    hint: str
    field: str | None = None  # INVALID_ARGUMENT: the input field at fault
    successors: list[str] = Field(default_factory=list)  # clause or section version ids
    edges: list[str] = Field(default_factory=list)  # the edges that withdrew it
    effective_from: date | None = None  # NOT_YET_EFFECTIVE
    candidates: list[Candidate] = Field(default_factory=list)


class Interval(_Model):
    valid_from: date
    valid_until: date | None  # exclusive; None: in force until further notice


# -- search ---------------------------------------------------------------------------------------


class SearchInput(_Model):
    query: str = Field(min_length=1, max_length=500)
    as_of: date
    k: int = Field(default=5, ge=1, le=10)
    sections: list[str] | None = Field(default=None, max_length=20)


class Scores(_Model):
    fused: float
    bm25: float | None
    vector: float | None
    ranks: dict[str, int]


class SearchHit(_Model):
    clause_id: str
    citation: str  # "31 CFR 1010.380(a)(1)(i)"
    section: str
    path: str
    heading: str | None
    snippet: str
    truncated: bool  # the snippet is shorter than the clause: fetch_clause for the whole
    interval: Interval
    scores: Scores


class OutsideMatch(_Model):
    clause_id: str
    status: str
    successors: list[str]


class SearchOutput(_Model):
    hits: list[SearchHit]
    in_force: int  # clause versions searched
    matches_outside_window: int
    outside: list[OutsideMatch]  # ids only, never text


# -- fetch_clause ---------------------------------------------------------------------------------


class FetchClauseInput(_Model):
    clause_id: str | None = None
    doc_ref: str | None = None  # "31 CFR 1010.380", "§ 1010.380"
    # "a/1/i" or "(a)(1)(i)"; empty: the section itself. With clause_id: a paragraph of that
    # clause's section (models pass a clause_id and the path of one of its subparagraphs).
    path: str | None = None
    as_of: date

    @model_validator(mode="after")
    def _one_way(self) -> FetchClauseInput:
        if self.clause_id is None and self.doc_ref is None:
            raise ValueError("give either clause_id, or doc_ref (and path)")
        if self.clause_id is not None and self.doc_ref is not None:
            raise ValueError("give either clause_id or doc_ref, not both")
        return self


class Excerpt(_Model):
    """A clause around the one fetched: an enclosing paragraph's lead-in, or a subparagraph."""

    clause_id: str
    citation: str
    text: str
    interval: Interval


class ClauseView(_Model):
    clause_id: str
    citation: str
    section: str
    section_version_id: str
    path: str
    kind: str
    marker: str | None
    heading: str | None
    text: str
    parent_path: str | None
    child_paths: list[str]
    interval: Interval
    witness: list[str]  # edges that set this interval
    # The enclosing paragraphs' lead-ins, outermost first ("(d) Beneficial owner means each of
    # the following:"), and the subparagraphs in document order, all in force on as_of, so one
    # call reads a whole list. Subparagraphs stop at a size limit: ``more`` names what is left.
    context: list[Excerpt] = Field(default_factory=list)
    subparagraphs: list[Excerpt] = Field(default_factory=list)
    more: list[str] = Field(default_factory=list)
    # With a paragraph stating a civil penalty amount: the inflation adjustment table in force on
    # as_of (§ 1010.821), which sets the amount that applies. Empty otherwise.
    adjusted_in: list[Excerpt] = Field(default_factory=list)


# -- outline --------------------------------------------------------------------------------------


class OutlineInput(_Model):
    doc_ref: str
    as_of: date
    depth: int = Field(default=2, ge=1, le=8)
    cursor: int = Field(default=0, ge=0)


class OutlineEntry(_Model):
    path: str
    marker: str | None
    heading: str | None
    kind: str
    clause_id: str


class OutlineOutput(_Model):
    section: str
    section_version_id: str
    heading: str
    interval: Interval
    entries: list[OutlineEntry]
    truncated: bool
    next_cursor: int | None


# -- resolve_reference ----------------------------------------------------------------------------


class ResolveInput(_Model):
    text: str = Field(min_length=1, max_length=300)


class ResolveOutput(_Model):
    candidates: list[Candidate]
    ambiguous: bool  # the best two are too close to choose between


# -- history --------------------------------------------------------------------------------------


class HistoryInput(_Model):
    doc_ref: str | None = None
    lineage_id: str | None = None

    @model_validator(mode="after")
    def _one(self) -> HistoryInput:
        if (self.doc_ref is None) == (self.lineage_id is None):
            raise ValueError("give either doc_ref or lineage_id")
        return self


class VersionEntry(_Model):
    id: str
    path: str | None  # a clause version's path; None for a section version
    interval: Interval | None  # None: known never to have been in force
    first_recorded_at: date
    witness: list[str]


class EdgeEntry(_Model):
    id: str
    type: str
    src: str  # "fr:2025-05199#supplementary/regtext-2/amdpar-4"
    dst: str  # "ecfr:31/1010.380#a/1/iv"
    action: str
    effective_on: date | None
    recorded_at: date


class HistoryOutput(_Model):
    subject: str  # the section or lineage
    versions: list[VersionEntry]
    edges: list[EdgeEntry]


# -- diff -----------------------------------------------------------------------------------------


class DiffInput(_Model):
    old_version: str  # section version ids ("derived:31/1010.380@2024-01-01~...")
    new_version: str
    cursor: int = Field(default=0, ge=0)


class WordChange(_Model):
    op: Literal["equal", "insert", "delete", "replace"]
    old: str
    new: str


class DiffOp(_Model):
    kind: DiffKind
    old_path: str | None
    new_path: str | None
    old_clause_id: str | None
    new_clause_id: str | None
    moved: bool
    split_from: str | None  # old path this inserted clause was split from
    merged_into: str | None  # new path this deleted clause was merged into
    similarity: float | None
    old_text: str | None  # historical: not in force on the new version's dates
    new_text: str | None
    words: list[WordChange]
    historical: bool = True  # old_text is history, never a citation


class DiffOutput(_Model):
    old_version: str
    new_version: str
    ops: list[DiffOp]
    counts: dict[str, int]
    truncated: bool
    next_cursor: int | None


# -- envelopes ------------------------------------------------------------------------------------


class _Envelope(_Model):
    error: ToolError | None = None


class SearchResult(_Envelope):
    tool: Literal["search"]
    data: SearchOutput | None = None


class FetchClauseResult(_Envelope):
    tool: Literal["fetch_clause"]
    data: ClauseView | None = None


class OutlineResult(_Envelope):
    tool: Literal["outline"]
    data: OutlineOutput | None = None


class ResolveResult(_Envelope):
    tool: Literal["resolve_reference"]
    data: ResolveOutput | None = None


class HistoryResult(_Envelope):
    tool: Literal["history"]
    data: HistoryOutput | None = None


class DiffResult(_Envelope):
    tool: Literal["diff"]
    data: DiffOutput | None = None
