"""The read tools (DESIGN §11): pure, safe to retry, and they never return text outside its window.

Each tool takes a ``ReadContext`` (the derived corpus, the retriever, the Federal Register
documents and edges, and the run's ``known_at``) and a typed input, and returns a typed output or
raises ``ToolFailure`` with a ``ToolError`` the model can act on (§11.3). ``call`` validates a raw
payload and wraps the result in the ``{"tool", "data" | "error"}`` envelope.

Time is checked at every exit: a clause's text is returned only when its interval, as known at
``known_at``, contains ``as_of``; anything known only after ``known_at`` does not exist.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from pydantic import BaseModel, ValidationError
from rapidfuzz import fuzz

from inforce.diff.align import Item, align
from inforce.domain.timeline import Revision, ValidityStatus
from inforce.graph import citations as cit
from inforce.graph.designations import labels
from inforce.ingest.ecfr import CHAPTER_X_PARTS
from inforce.retrieval.corpus import Clause, Corpus, SectionVersion
from inforce.retrieval.embed import designation
from inforce.retrieval.search import NO_MATCH, Retriever
from inforce.tools.models import (
    HINTS,
    Candidate,
    CandidateKind,
    ClauseView,
    DiffInput,
    DiffOp,
    DiffOutput,
    EdgeEntry,
    ErrorCode,
    Excerpt,
    FetchClauseInput,
    HistoryInput,
    HistoryOutput,
    Interval,
    OutlineEntry,
    OutlineInput,
    OutlineOutput,
    OutsideMatch,
    ResolveInput,
    ResolveOutput,
    Scores,
    SearchHit,
    SearchInput,
    SearchOutput,
    ToolError,
    VersionEntry,
    WordChange,
)

SNIPPET = 300
SUBPARAGRAPHS = 3000  # characters of subparagraph text one fetch_clause returns
LEAD_IN = 400  # characters of each enclosing paragraph's text
# Civil penalty amounts in this chapter are adjusted for inflation each year, in § 1010.821's
# table, not in the paragraphs that state them ("a civil penalty of $5,000"). A fetch of such a
# paragraph also returns the table in force on as_of: a model stops at the statutory amount.
ADJUSTMENTS = "1010.821"
_PENALTY = re.compile(r"\ba civil penalty\b[^.;]*?\$\s?\d", re.IGNORECASE)
OUTLINE_PAGE = 200
DIFF_PAGE = 100
TITLE_MATCH = 0.6  # a title matches a description at this fuzzy score or above
AMBIGUITY = 0.05


class ToolFailure(Exception):
    def __init__(self, error: ToolError) -> None:
        super().__init__(error.reason)
        self.error = error


def fail(code: ErrorCode, reason: str, *, hint: str | None = None, **details: Any) -> ToolFailure:
    return ToolFailure(ToolError(code=code, reason=reason, hint=hint or HINTS[code], **details))


@dataclass(frozen=True, slots=True)
class FrDocument:
    doc_id: str
    title: str
    citation: str | None
    kind: str
    published_on: date
    first_page: int | None
    last_page: int | None


@dataclass(frozen=True, slots=True)
class ReadContext:
    corpus: Corpus
    retriever: Retriever
    documents: Sequence[FrDocument]
    edges: Sequence[Mapping[str, Any]]
    known_at: date

    def at(self, known_at: date) -> ReadContext:
        """The same corpus, with knowledge as of another day (replay)."""
        return replace(self, known_at=known_at)


# -- helpers --------------------------------------------------------------------------------------


def citation(section: str, path: str) -> str:
    return f"31 CFR {section}{designation(path)}"


def _interval(revision: Revision | None) -> Interval | None:
    if revision is None or revision.valid is None:
        return None
    return Interval(valid_from=revision.valid.start, valid_until=revision.valid.end)


_SECTION = re.compile(r"(\d{3,4}\.\d{1,4}[a-z]?)((?:\(\s*[0-9a-zA-Z]{1,6}\s*\))*)")


def parse_ref(doc_ref: str) -> tuple[str, str | None]:
    """``"31 CFR 1010.380(a)(1)"`` → ``("1010.380", "a/1")``; ids of section versions and
    lineages (``derived:31/1010.380@...``, ``ecfr:31/1010.380``) name their section."""
    match = _SECTION.search(doc_ref)
    if match is None:
        raise fail(ErrorCode.UNKNOWN_REFERENCE, f"no CFR section in {doc_ref!r}")
    path = "/".join(labels(match.group(2))) if match.group(2) else None
    return match.group(1), path


def parse_path(path: str | None) -> str:
    if not path:
        return ""
    path = path.strip()
    if path.startswith("("):
        return "/".join(labels(path))
    if not re.fullmatch(r"[0-9A-Za-z~-]{1,24}(?:/[0-9A-Za-z~-]{1,24})*", path):
        raise fail(ErrorCode.INVALID_ARGUMENT, f"not a paragraph path: {path!r}", field="path")
    return path


def _known_section(ctx: ReadContext, section: str) -> None:
    if section not in ctx.corpus.known_sections(ctx.known_at):
        candidates = resolve_reference(ctx, ResolveInput(text=f"§ {section}")).candidates
        raise fail(
            ErrorCode.UNKNOWN_REFERENCE, f"§ {section} is not in the corpus", candidates=candidates
        )


def _version(ctx: ReadContext, section: str, as_of: date) -> SectionVersion:
    """The section version in force on ``as_of``, or the error that says why there is none."""
    _known_section(ctx, section)
    version = ctx.corpus.version_at(section, as_of, ctx.known_at)
    if version is not None:
        return version
    known = [
        (v, v.timeline.revision_at(ctx.known_at)) for v in ctx.corpus.by_section.get(section, [])
    ]
    starts = [r.valid.start for _, r in known if r is not None and r.valid is not None]
    if starts and all(start > as_of for start in starts):
        raise fail(
            ErrorCode.NOT_YET_EFFECTIVE,
            f"§ {section} is not in force before {min(starts)}",
            effective_from=min(starts),
        )
    ended = [
        (r.valid.end, r.recorded_at, v)
        for v, r in known
        if r is not None
        and r.valid is not None
        and r.valid.end is not None
        and r.valid.end <= as_of
    ]
    edges: list[str] = []
    if ended:
        _, recorded, last = max(ended, key=lambda item: (item[0], item[2].id))
        edges = list(last.witnesses.get(recorded, ()))
    raise fail(ErrorCode.WITHDRAWN_AS_OF, f"§ {section} is not in force on {as_of}", edges=edges)


def _recorded(ctx: ReadContext, version: SectionVersion) -> date:
    revision = version.timeline.revision_at(ctx.known_at)
    assert revision is not None
    return revision.recorded_at


def _clauses_of(ctx: ReadContext, version: SectionVersion) -> list[Clause]:
    return [ctx.corpus.clauses[ctx.corpus.position[c]] for c in version.clause_ids]


def _view(ctx: ReadContext, clause: Clause, version: SectionVersion, as_of: date) -> ClauseView:
    if clause.status(as_of, ctx.known_at) is not ValidityStatus.IN_FORCE:
        raise AssertionError("fetch would return a clause outside its window")
    paths = [c.path for c in _clauses_of(ctx, version)]
    parent = "/".join(clause.path.split("/")[:-1]) if clause.path else None
    depth = clause.path.count("/") + 1 if clause.path else 0
    children = [
        p
        for p in paths
        if p
        and (p.startswith(clause.path + "/") if clause.path else True)
        and p.count("/") + 1 == depth + 1
    ]
    interval = _interval(clause.revision(ctx.known_at))
    assert interval is not None
    in_version = _clauses_of(ctx, version)  # document order; a path can occur twice (eCFR)
    first = _first_by_path(in_version)
    context = []
    for depth_up in range(1, clause.path.count("/") + 1 if clause.path else 0):
        above = first.get("/".join(clause.path.split("/")[:depth_up]))
        if above is not None and above.text:
            context.append(_excerpt(ctx, above, LEAD_IN))
    subparagraphs: list[Excerpt] = []
    more: list[str] = []
    room = SUBPARAGRAPHS
    for below in in_version:
        inside = below.path.startswith(clause.path + "/") if clause.path else bool(below.path)
        if not inside:
            continue
        if more or len(below.text) > room:
            more.append(below.path)  # in document order: the reader fetches these next
            continue
        subparagraphs.append(_excerpt(ctx, below, None))
        room -= len(below.text)
    return ClauseView(
        clause_id=clause.id,
        citation=citation(clause.section, clause.path),
        section=clause.section,
        section_version_id=version.id,
        path=clause.path,
        kind=clause.kind,
        marker=clause.marker,
        heading=clause.heading,
        text=clause.text,
        parent_path=parent,
        child_paths=children,
        interval=interval,
        witness=list(clause.witness(ctx.known_at)),
        context=context,
        subparagraphs=subparagraphs,
        more=more,
        adjusted_in=_adjustments(ctx, clause, subparagraphs, as_of),
    )


def _adjustments(
    ctx: ReadContext, clause: Clause, subparagraphs: list[Excerpt], as_of: date
) -> list[Excerpt]:
    """§ 1010.821's tables in force on as_of, when the text read states a civil penalty amount."""
    texts = [clause.text, *(s.text for s in subparagraphs)]
    if clause.section == ADJUSTMENTS or not any(_PENALTY.search(t) for t in texts):
        return []
    version = ctx.corpus.version_at(ADJUSTMENTS, as_of, ctx.known_at)
    if version is None:
        return []
    return [_excerpt(ctx, c, None) for c in _clauses_of(ctx, version) if c.kind == "table"]


def _first_by_path(clauses: list[Clause]) -> dict[str, Clause]:
    first: dict[str, Clause] = {}
    for clause in clauses:
        first.setdefault(clause.path, clause)
    return first


def _excerpt(ctx: ReadContext, clause: Clause, limit: int | None) -> Excerpt:
    text = clause.text if limit is None or len(clause.text) <= limit else clause.text[:limit] + "…"
    interval = _interval(clause.revision(ctx.known_at))
    assert interval is not None
    return Excerpt(clause_id=clause.id, citation=citation(clause.section, clause.path), text=text,
                   interval=interval)  # fmt: skip


def _not_in_force(ctx: ReadContext, clause: Clause, as_of: date) -> ToolFailure:
    status = clause.status(as_of, ctx.known_at)
    revision = clause.revision(ctx.known_at)
    assert revision is not None
    if status is ValidityStatus.NOT_YET_EFFECTIVE and revision.valid is not None:
        return fail(
            ErrorCode.NOT_YET_EFFECTIVE,
            f"{citation(clause.section, clause.path)} takes effect {revision.valid.start}",
            effective_from=revision.valid.start,
        )
    why = (
        "was known never to be in force"
        if status is ValidityStatus.NEVER_IN_FORCE
        else (f"is not in force on {as_of}")
    )
    return fail(
        ErrorCode.WITHDRAWN_AS_OF,
        f"{citation(clause.section, clause.path)} {why}",
        successors=ctx.corpus.successors(clause, as_of, ctx.known_at),
        edges=list(clause.witness(ctx.known_at)),
    )


# -- tools ----------------------------------------------------------------------------------------


def search(ctx: ReadContext, request: SearchInput) -> SearchOutput:
    results = ctx.retriever.search(
        request.query,
        as_of=request.as_of,
        known_at=ctx.known_at,
        k=request.k,
        sections=request.sections,
    )
    outside = [
        OutsideMatch(clause_id=o.clause_id, status=o.status, successors=list(o.successors))
        for o in results.outside
    ]
    if results.code is not None:
        successors = list(dict.fromkeys(s for o in results.outside for s in o.successors))
        if results.code == NO_MATCH:
            raise fail(ErrorCode.NO_MATCH, "nothing matches at any time in the corpus")
        raise fail(
            ErrorCode.NO_MATCH_IN_FORCE,
            f"{results.matches_outside} clause versions match, none in force on {request.as_of}",
            successors=successors,
        )
    hits = []
    for hit in results.hits:
        clause = ctx.corpus.clauses[hit.row]
        interval = _interval(clause.revision(ctx.known_at))
        assert interval is not None
        hits.append(
            SearchHit(
                clause_id=clause.id,
                citation=citation(clause.section, clause.path),
                section=clause.section,
                path=clause.path,
                heading=clause.heading,
                snippet=clause.text[:SNIPPET],
                truncated=len(clause.text) > SNIPPET,
                interval=interval,
                scores=Scores(
                    fused=round(hit.score, 6),
                    bm25=hit.bm25,
                    vector=hit.similarity,
                    ranks=dict(hit.ranks),
                ),
            )
        )
    return SearchOutput(
        hits=hits,
        in_force=results.in_force,
        matches_outside_window=results.matches_outside,
        outside=outside,
    )


def fetch_clause(ctx: ReadContext, request: FetchClauseInput) -> ClauseView:
    as_of = request.as_of
    relative: str | None = None  # with clause_id and path: the path read under that clause
    if request.clause_id is not None:
        position = ctx.corpus.position.get(request.clause_id)
        clause = ctx.corpus.clauses[position] if position is not None else None
        if clause is None or clause.revision(ctx.known_at) is None:
            raise fail(ErrorCode.UNKNOWN_REFERENCE, f"no clause {request.clause_id!r}")
        if request.path is None:
            if clause.status(as_of, ctx.known_at) is not ValidityStatus.IN_FORCE:
                raise _not_in_force(ctx, clause, as_of)
            version = ctx.corpus.version_at(clause.section, as_of, ctx.known_at)
            if version is None or clause.id not in version.clause_ids:
                raise AssertionError("a clause in force must be in the section version in force")
            return _view(ctx, clause, version, as_of)
        section, path = clause.section, parse_path(request.path)
        if clause.path and path and not path.startswith(clause.path):
            relative = f"{clause.path}/{path}"
    else:
        assert request.doc_ref is not None
        section, ref_path = parse_ref(request.doc_ref)
        path = parse_path(request.path) if request.path is not None else (ref_path or "")
    version = _version(ctx, section, as_of)
    by_path = _first_by_path(_clauses_of(ctx, version))
    if path not in by_path and relative in by_path:
        path = relative
    if path in by_path:
        return _view(ctx, by_path[path], version, as_of)
    others = [
        c
        for c in ctx.corpus.clauses
        if c.section == section and c.path == path and c.revision(ctx.known_at) is not None
    ]
    if not others:
        raise fail(
            ErrorCode.UNKNOWN_REFERENCE,
            f"§ {section} has no paragraph {designation(path)} at any time known",
        )
    later = [c for c in others if c.status(as_of, ctx.known_at) is ValidityStatus.NOT_YET_EFFECTIVE]
    if later and len(later) == len(others):
        raise _not_in_force(ctx, min(later, key=lambda c: _start(ctx, c)), as_of)
    latest = max(others, key=lambda c: _start(ctx, c))
    raise _not_in_force(ctx, latest, as_of)


def _start(ctx: ReadContext, clause: Clause) -> date:
    revision = clause.revision(ctx.known_at)
    return revision.valid.start if revision is not None and revision.valid else date.min


def outline(ctx: ReadContext, request: OutlineInput) -> OutlineOutput:
    section, _ = parse_ref(request.doc_ref)
    version = _version(ctx, section, request.as_of)
    entries = [
        OutlineEntry(path=c.path, marker=c.marker, heading=c.heading, kind=c.kind, clause_id=c.id)
        for c in _clauses_of(ctx, version)
        if c.path and c.path.count("/") + 1 <= request.depth
    ]
    for entry in entries:  # the window is checked before anything is returned
        clause = ctx.corpus.clauses[ctx.corpus.position[entry.clause_id]]
        if clause.status(request.as_of, ctx.known_at) is not ValidityStatus.IN_FORCE:
            raise AssertionError("outline would list a clause outside its window")
    page = entries[request.cursor : request.cursor + OUTLINE_PAGE]
    more = request.cursor + OUTLINE_PAGE < len(entries)
    interval = _interval(version.timeline.revision_at(ctx.known_at))
    assert interval is not None
    return OutlineOutput(
        section=section,
        section_version_id=version.id,
        heading=version.heading,
        interval=interval,
        entries=page,
        truncated=more,
        next_cursor=request.cursor + OUTLINE_PAGE if more else None,
    )


def _kind(candidate: cit.Candidate) -> CandidateKind:
    if candidate.target.startswith("fr:"):
        return "fr_document"
    if candidate.path:
        return "paragraph"
    if candidate.section:
        return "section"
    for kind in ("subpart", "chapter"):
        if kind in candidate.target:
            return "subpart" if kind == "subpart" else "chapter"
    return "part"


BARE_SECTION = re.compile(r"10[0-9]{2}\.[0-9]+[a-z]?(?:\([0-9A-Za-z]+\))*")


def resolve_reference(ctx: ReadContext, request: ResolveInput) -> ResolveOutput:
    documents = [d for d in ctx.documents if d.published_on <= ctx.known_at]
    sections = ctx.corpus.known_sections(ctx.known_at)
    corpus = cit.Corpus(
        sections=sections,
        parts=set(CHAPTER_X_PARTS),
        documents={d.doc_id for d in documents},
        pages=[
            cit.Pages(
                d.doc_id, int(d.citation.split()[0]), d.first_page, d.last_page or d.first_page
            )
            for d in documents
            if d.citation and d.first_page and d.citation.split()[0].isdigit()
        ],
    )
    titles = {d.doc_id: d.title for d in documents}
    found: dict[str, Candidate] = {}
    text = request.text
    if BARE_SECTION.fullmatch(text.strip()):
        text = f"§ {text.strip()}"  # "1010.380(b)": a Chapter X section number on its own
    for reference in cit.find_citations(text):
        candidates, _ = cit.resolve(reference, corpus)
        for c in candidates:
            candidate = Candidate(
                kind=_kind(c),
                ref=c.target,
                title=titles.get(c.target),
                score=c.score,
                reason=c.reason,
            )
            if c.target not in found or found[c.target].score < c.score:
                found[c.target] = candidate
    for document in documents:
        described = (
            f"{document.title} {document.kind.replace('_', ' ')} {document.published_on.year}"
        )
        score = fuzz.token_set_ratio(request.text.lower(), described.lower()) / 100
        if score >= TITLE_MATCH and document.doc_id not in found:
            found[document.doc_id] = Candidate(
                kind="fr_document",
                ref=document.doc_id,
                title=document.title,
                score=round(0.9 * score, 3),
                reason="title, kind and year match the description",
            )
    ranked = sorted(found.values(), key=lambda c: (-c.score, c.ref))[:8]
    if not ranked:
        raise fail(
            ErrorCode.UNKNOWN_REFERENCE,
            f"nothing in the corpus fits {request.text!r}",
            hint="search the text instead, or hand_off(OUT_OF_COVERAGE)",
        )
    ambiguous = len(ranked) > 1 and ranked[0].score - ranked[1].score < AMBIGUITY
    return ResolveOutput(candidates=ranked, ambiguous=ambiguous)


def history(ctx: ReadContext, request: HistoryInput) -> HistoryOutput:
    known = ctx.known_at
    if request.doc_ref is not None:
        section, _ = parse_ref(request.doc_ref)
        _known_section(ctx, section)
        versions = []
        for version in ctx.corpus.by_section.get(section, []):
            revision = version.timeline.revision_at(known)
            if revision is None:
                continue
            versions.append(
                VersionEntry(
                    id=version.id,
                    path=None,
                    interval=_interval(revision),
                    first_recorded_at=version.timeline.revisions[0].recorded_at,
                    witness=list(version.witnesses.get(revision.recorded_at, ())),
                )
            )
        lineage = f"ecfr:31/{section}"
        edges = [e for e in ctx.edges if e["dst"]["doc_id"] == lineage]
        subject = f"31 CFR {section}"
    else:
        rows = [
            ctx.corpus.clauses[i] for i in ctx.corpus.by_lineage.get(request.lineage_id or "", [])
        ]
        versions = []
        witnessed: set[str] = set()
        for clause in rows:
            revision = clause.revision(known)
            if revision is None:
                continue
            witness = list(clause.witnesses.get(revision.recorded_at, ()))
            witnessed.update(witness)
            versions.append(
                VersionEntry(
                    id=clause.id,
                    path=clause.path,
                    interval=_interval(revision),
                    first_recorded_at=clause.timeline.revisions[0].recorded_at,
                    witness=witness,
                )
            )
        if not versions:
            raise fail(ErrorCode.UNKNOWN_REFERENCE, f"no clause lineage {request.lineage_id!r}")
        edges = [e for e in ctx.edges if e["_id"] in witnessed]
        subject = str(request.lineage_id)
    entries = [
        EdgeEntry(
            id=e["_id"],
            type=e["type"],
            src=e["src"]["doc_id"] + (f"#{e['src']['path']}" if e["src"].get("path") else ""),
            dst=e["dst"]["doc_id"] + (f"#{e['dst']['path']}" if e["dst"].get("path") else ""),
            action=e["action"],
            effective_on=date.fromisoformat(e["effective_on"]) if e.get("effective_on") else None,
            recorded_at=date.fromisoformat(e["recorded_at"]),
        )
        for e in edges
        if date.fromisoformat(e["recorded_at"]) <= known
    ]
    versions.sort(key=lambda v: (v.interval.valid_from if v.interval else date.max, v.id))
    entries.sort(key=lambda e: (e.recorded_at, e.id))
    return HistoryOutput(subject=subject, versions=versions, edges=entries)


def diff(ctx: ReadContext, request: DiffInput) -> DiffOutput:
    pair = []
    for field_name in ("old_version", "new_version"):
        version = ctx.corpus.version_by_id.get(getattr(request, field_name))
        if version is None or version.timeline.revision_at(ctx.known_at) is None:
            raise fail(
                ErrorCode.UNKNOWN_REFERENCE,
                f"no section version {getattr(request, field_name)!r}",
                field=field_name,
            )
        pair.append(_clauses_of(ctx, version))
    old, new = pair

    def items(clauses: list[Clause]) -> list[Item]:
        return [
            Item(c.path, c.text, ("/".join(c.path.split("/")[:-1]) if c.path else None), c.id)
            for c in clauses
        ]

    ops = align(items(old), items(new))
    counts: dict[str, int] = {}
    rows = []
    for op in ops:
        counts[op.kind] = counts.get(op.kind, 0) + 1
        o = old[op.old] if op.old is not None else None
        n = new[op.new] if op.new is not None else None
        rows.append(
            DiffOp(
                kind=op.kind,
                old_path=o.path if o else None,
                new_path=n.path if n else None,
                old_clause_id=o.id if o else None,
                new_clause_id=n.id if n else None,
                moved=op.moved,
                split_from=old[op.split_from].path if op.split_from is not None else None,
                merged_into=new[op.merged_into].path if op.merged_into is not None else None,
                similarity=op.score,
                old_text=o.text if o and op.kind != "unchanged" else None,
                new_text=n.text if n and op.kind != "unchanged" else None,
                words=[WordChange(op=w.op, old=w.old, new=w.new) for w in op.words],
            )
        )
    page = rows[request.cursor : request.cursor + DIFF_PAGE]
    more = request.cursor + DIFF_PAGE < len(rows)
    return DiffOutput(
        old_version=request.old_version,
        new_version=request.new_version,
        ops=page,
        counts=dict(sorted(counts.items())),
        truncated=more,
        next_cursor=request.cursor + DIFF_PAGE if more else None,
    )


# -- the envelope ---------------------------------------------------------------------------------

TOOLS: dict[str, tuple[type[BaseModel], Callable[[ReadContext, Any], BaseModel]]] = {
    "search": (SearchInput, search),
    "fetch_clause": (FetchClauseInput, fetch_clause),
    "outline": (OutlineInput, outline),
    "resolve_reference": (ResolveInput, resolve_reference),
    "history": (HistoryInput, history),
    "diff": (DiffInput, diff),
}


def call(ctx: ReadContext, tool: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Run one tool on a raw payload: ``{"tool", "data"}`` or ``{"tool", "error"}``."""
    if tool not in TOOLS:
        error = ToolError(
            code=ErrorCode.INVALID_ARGUMENT,
            reason=f"no read tool {tool!r}",
            hint=HINTS[ErrorCode.INVALID_ARGUMENT],
            field="tool",
        )
        return {"tool": tool, "error": error.model_dump(mode="json")}
    model, function = TOOLS[tool]
    try:
        request = model.model_validate(dict(payload))
    except ValidationError as invalid:
        first = invalid.errors()[0]
        field = ".".join(str(p) for p in first["loc"]) or None
        error = ToolError(
            code=ErrorCode.INVALID_ARGUMENT,
            reason=first["msg"],
            hint=HINTS[ErrorCode.INVALID_ARGUMENT],
            field=field,
        )
        return {"tool": tool, "error": error.model_dump(mode="json")}
    try:
        result = function(ctx, request)
    except ToolFailure as failure:
        return {"tool": tool, "error": failure.error.model_dump(mode="json")}
    return {"tool": tool, "data": result.model_dump(mode="json")}
