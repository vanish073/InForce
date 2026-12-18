"""The corpus → the derivation's inputs: baselines, edges and delays (DESIGN §8.2).

* **Baselines**: every section as eCFR shows it on the baseline date (2016-12-23, the first point
  in time the eCFR versioner serves), as section trees with lineages.
* **Edges**: every operation of every parsed amendatory instruction of every Federal Register
  document, with the section the document quotes for it (the first quotation of that section
  after the instruction, in document order), the document's effective date (``graph.dates``),
  publication date and ``recorded_at`` (the publication date: when the corpus could first know).
* **Delays**: "the effective date of <rule> is delayed until <date>" in a document's ``DATES``
  statement, with the delayed documents found by their Federal Register pages.
* **Instructions**: every instruction with its outcome, for the coverage report.

Reading is separate from deriving (``derive.derive`` is pure), so the tests run the same
derivation on fixtures that ``build`` runs on the corpus.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any

from inforce.domain.ids import stable_id
from inforce.graph.dates import EffectiveDate, delays, effective_date
from inforce.graph.derive import DelayEdge, Edge
from inforce.graph.instructions import Action, Instruction, Outcome, parse_document
from inforce.graph.sections import Node, from_clause, with_lineages
from inforce.ingest import ecfr
from inforce.ingest.store import Catalog, RawStore
from inforce.parse.document import ECFR_SECTION_VERSION, FR_DOCUMENT, ParsedDocument
from inforce.parse.run import parse_catalog
from inforce.parse.tree import Clause, ClauseKind
from inforce.store.records import clause_lineage_id

BASELINE_DATE = date(2016, 12, 23)
_FR_CITATION = re.compile(r"^(?P<volume>\d{1,3}) FR (?P<page>\d{1,6})$")


def section_lineage(section: str) -> str:
    """The document lineage of a section: the same id eCFR's versions of it share."""
    return f"ecfr:31/{section}"


def lineage_base(section: str) -> Callable[[str], str]:
    """Lineage ids of paths in a section (the provisional clause lineage of ``store.records``)."""
    document = section_lineage(section)
    return lambda path: clause_lineage_id(document, path)


@dataclass(slots=True)
class FrDocument:
    doc_id: str
    kind: str
    published: date
    effective: EffectiveDate
    citation: str | None
    first_page: int | None
    last_page: int | None
    parts: tuple[str, ...] = ()  # the CFR parts the API lists for it (title 31)
    instructions: list[Instruction] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class EcfrVersion:
    """A section as eCFR shows it from ``day`` (``tree is None``: removed, or no text)."""

    day: date
    tree: Node | None
    placeholder: bool = False  # eCFR's stand-in before the text takes effect ("§ 1010.660 xxx")


@dataclass(slots=True)
class Inputs:
    baselines: dict[str, Node] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    delays: list[DelayEdge] = field(default_factory=list)
    documents: dict[str, FrDocument] = field(default_factory=dict)
    ecfr: dict[str, list[EcfrVersion]] = field(default_factory=dict)  # the oracle
    unresolved_delays: list[tuple[str, str]] = field(default_factory=list)  # (doc, citation)
    ecfr_as_of: date | None = None  # eCFR's ``up_to_date_as_of``: its history ends here


def _date(text: str) -> date:
    return date.fromisoformat(text)


def _section_of(record: dict[str, Any]) -> str:
    return str(record["citation"]).rsplit(" ", 1)[-1]


def _source(doc_id: str) -> Callable[[Clause], str]:
    """Where a node's text came from: ``<document>#<path>``."""
    return lambda clause: f"{doc_id}#{clause.path}"


def quoted_sections(root: Clause) -> Iterator[tuple[int, str, Clause]]:
    """``(position, section, clause)`` of every section a document quotes, in document order."""
    for position, clause in enumerate(root.walk()):
        if clause.kind is ClauseKind.SECTION and clause.attrs.get("identifier"):
            yield position, str(clause.attrs["identifier"]), clause


# The drafter's placeholder for the publication date, which the rule should have printed as the
# date. 2021-01919 left one in § 1010.821's table; its correction (C1-2021-01919, whose instruction
# is not parsed) set "January 28, 2021", as eCFR prints it. A correction fixes the document as
# published, so the date is filled in from the start.
_PUBLICATION_DATE = re.compile(r"\[\s*insert date of publication in the federal register\s*\]",
                               re.IGNORECASE)  # fmt: skip


def filled(text: str, published: date) -> str:
    """``text`` with the publication-date placeholder filled in, as the CFR prints it."""
    return _PUBLICATION_DATE.sub(f"{published:%B} {published.day}, {published.year}", text)


# A correction (the ``C1-`` documents) fixes the printed text of the document it corrects. One
# form is applied: a table's far-right column heading "is corrected to read" the paragraph the
# correction quotes. C1-2023-00943 (published 2023-02-03) sets 2023-00943's "… on or after
# 1/19/2022" in § 1010.821's table to "1/19/2023". The fix is the corrected document's edges
# again, from the correction's publication: eCFR printed the error until then, and no reader of
# the corpus could know of the fix before it was published.
_FAR_RIGHT_HEADING = re.compile(
    r"\bthe far right heading in the table (?:named|titled) [“\"](?P<title>[^”\"]+)[”\"],?"
    r" is corrected to\b",
    re.IGNORECASE,
)


def heading_corrections(parsed: ParsedDocument) -> list[tuple[str, str]]:
    """``(table title, heading)`` for each far-right table heading a correction sets: the
    heading is the first paragraph after the instruction."""
    clauses = list(parsed.clauses())
    found: list[tuple[str, str]] = []
    for index, clause in enumerate(clauses):
        match = (
            _FAR_RIGHT_HEADING.search(clause.text)
            if clause.kind is ClauseKind.AMENDATORY_INSTRUCTION
            else None
        )
        heading = next(
            (c.text for c in clauses[index + 1 :]
             if c.kind in (ClauseKind.TEXT, ClauseKind.PARAGRAPH) and c.text),
            None,
        )  # fmt: skip
        if match and heading:
            found.append((match.group("title"), heading))
    return found


def corrected(clause: Clause, headings: list[tuple[str, str]]) -> Clause:
    """``clause``'s tree with the far-right heading of each named table set (titles compared
    without case: the correction prints the title in capitals)."""
    children = [corrected(child, headings) for child in clause.children]
    columns = clause.attrs.get("columns")
    title = str(clause.attrs.get("title", "")).casefold()
    for named, heading in headings:
        if clause.kind is ClauseKind.TABLE and columns and named.casefold() == title:
            old = columns[-1]
            attrs = {**clause.attrs, "columns": [*columns[:-1], heading]}
            return replace(clause, text=clause.text.replace(old, heading, 1), attrs=attrs,
                           children=children)  # fmt: skip
    return replace(clause, children=children)


def _relative(section: Clause, published: date) -> Clause:
    """A quoted section with paths relative to it (``.../sec-1010.380/a/1`` → ``a/1``)."""
    prefix = section.path + "/"
    return _copy(section, published, lambda path: path[len(prefix) :]
                 if path.startswith(prefix) else "")  # fmt: skip


def _copy(clause: Clause, published: date, path: Callable[[str], str]) -> Clause:
    """A clause tree with new paths and the publication date filled in."""
    return Clause(
        path=path(clause.path), kind=clause.kind, text=filled(clause.text, published),
        marker=clause.marker,
        heading=filled(clause.heading, published) if clause.heading else clause.heading,
        level=clause.level, ordinal=clause.ordinal, attrs=dict(clause.attrs),
        children=[_copy(c, published, path) for c in clause.children],
    )  # fmt: skip


def trailing_tables(root: Clause) -> dict[str, list[Clause]]:
    """Tables printed straight after a ``<REGTEXT>``, outside it, keyed by the path of the last
    section that REGTEXT quotes. The source does this (2025-01374 prints the penalty table it
    revises after ``</REGTEXT>``); the table belongs to that section's quotation."""
    found: dict[str, list[Clause]] = {}
    for parent in root.walk():
        for index, child in enumerate(parent.children):
            if child.kind is not ClauseKind.REGTEXT:
                continue
            tables: list[Clause] = []
            for following in parent.children[index + 1 :]:
                if following.kind is not ClauseKind.TABLE:
                    break
                tables.append(following)
            sections = [c for c in child.children if c.kind is ClauseKind.SECTION]
            if tables and sections:
                found[sections[-1].path] = tables
    return found


def _quotation(doc_id: str, section: Clause, tables: list[Clause], published: date) -> Node:
    """A quoted section as a tree; ``tables`` printed after its REGTEXT join it when it quotes
    no table of its own."""
    node = from_clause(_relative(section, published), source=_source(doc_id))
    if not tables or any(child.kind == ClauseKind.TABLE.value for _, child in node.walk()):
        return node
    extra = tuple(
        replace(
            from_clause(_copy(table, published, lambda p: p), source=_source(doc_id)),
            label=f"table-{number}",
        )
        for number, table in enumerate(tables, 1)
    )
    return replace(node, children=node.children + extra)


def document_edges(doc: FrDocument, parsed: ParsedDocument) -> list[Edge]:
    """The edges of one document's parsed instructions."""
    clauses = list(parsed.root.walk())
    position_of = {clause.path: index for index, clause in enumerate(clauses)}
    after_regtext = trailing_tables(parsed.root)
    quotations = [
        (
            position,
            section,
            _quotation(doc.doc_id, clause, after_regtext.get(clause.path, []), doc.published),
        )
        for position, section, clause in quoted_sections(parsed.root)
    ]
    edges: list[Edge] = []
    order = 0
    for instruction in doc.instructions:
        if instruction.outcome is not Outcome.PARSED:
            continue
        after = position_of[instruction.clause_path]
        for op_index, op in enumerate(instruction.ops):
            ops = [op]
            if op.action is Action.ADD_SECTIONS:
                prefix = f"{op.part}." if op.part else ""
                ops = [
                    type(op)(Action.ADD_SECTION, section)
                    for position, section, _ in quotations
                    if position > after and section.startswith(prefix)
                ]
            for expanded_index, expanded in enumerate(ops):
                content = next(
                    (node for position, section, node in quotations
                     if position > after and section == expanded.section),
                    None,
                )  # fmt: skip
                edge_id = "ed_" + stable_id(
                    "edge", doc.doc_id, instruction.clause_path, str(op_index), str(expanded_index)
                )
                edges.append(
                    Edge(
                        id=edge_id,
                        doc_id=doc.doc_id,
                        order=order,
                        op=expanded,
                        content=content,
                        effective_on=doc.effective.effective_on,
                        published=doc.published,
                        recorded_at=doc.published,
                        quote=instruction.text,
                        instruction=instruction.clause_path,
                    )
                )
                order += 1
    return edges


def _resolve_citation(citation: str, documents: Iterable[FrDocument]) -> str | None:
    """The document a Federal Register citation ("89 FR 72156") points into, by its pages."""
    match = _FR_CITATION.match(citation)
    if match is None:
        return None
    volume, page = match.group("volume"), int(match.group("page"))
    for doc in documents:
        if doc.citation is None or doc.first_page is None:
            continue
        if not doc.citation.startswith(f"{volume} FR "):
            continue
        last = doc.last_page if doc.last_page is not None else doc.first_page
        if doc.first_page <= page <= last:
            return doc.doc_id
    return None


def ecfr_as_of(data_dir: Path) -> date | None:
    """eCFR's ``up_to_date_as_of`` for title 31, from the cached ``titles.json``."""
    catalog, store = Catalog(data_dir), RawStore(data_dir)
    for entry in catalog.http_cache:
        if entry.get("url") == ecfr.titles_url() and entry.get("sha256") in store:
            return ecfr.parse_title_status(store.get(entry["sha256"])).up_to_date_as_of
    return None


def ecfr_version(record: dict[str, Any], parsed: ParsedDocument | None) -> EcfrVersion:
    """An eCFR section version as a tree with lineages (``tree is None``: removed, or no text)."""
    tree: Node | None = None
    if parsed is not None and not record.get("removed"):
        tree = with_lineages(
            from_clause(parsed.root, source=_source(str(record["_id"]))),
            lineage_base(_section_of(record)),
        )
    placeholder = parsed is not None and parsed.placeholder
    return EcfrVersion(_date(str(record["version_date"])), tree, placeholder)


def fr_document(record: dict[str, Any], parsed: ParsedDocument) -> FrDocument:
    """A Federal Register document: effective date, pages, parts and parsed instructions."""
    published = _date(str(record["publication_date"]))
    api = record.get("effective_on")
    doc = FrDocument(
        doc_id=str(record["_id"]),
        kind=str(record["kind"]),
        published=published,
        effective=effective_date(
            kind=str(record["kind"]),
            statement=parsed.meta.get("dates_statement"),
            api_effective_on=_date(str(api)) if api else None,
            published=published,
        ),
        citation=record.get("citation"),
        first_page=parsed.meta.get("first_page"),
        last_page=parsed.meta.get("last_page"),
        parts=tuple(
            sorted(
                {
                    str(ref.get("part"))
                    for ref in record.get("cfr_references") or []
                    if str(ref.get("title")) == "31" and ref.get("part")
                }
            )
        ),
    )
    amdpars = [
        (c.path, c.attrs.get("number"), c.text)
        for c in parsed.clauses()
        if c.kind is ClauseKind.AMENDATORY_INSTRUCTION
    ]
    doc.instructions = parse_document(doc.doc_id, amdpars)
    return doc


def read_inputs(data_dir: Path) -> Inputs:
    """Read the corpus into the derivation's inputs (one pass over the parsed catalog)."""
    inputs = Inputs(ecfr_as_of=ecfr_as_of(data_dir))
    parsed_fr: list[tuple[FrDocument, ParsedDocument, str | None]] = []
    corrections: list[tuple[FrDocument, str, list[tuple[str, str]]]] = []  # (doc, corrects, …)
    for outcome in parse_catalog(data_dir):
        record = outcome.record
        kind = record.get("source_kind")
        if kind == ECFR_SECTION_VERSION:
            version = ecfr_version(record, outcome.parsed)
            section = _section_of(record)
            inputs.ecfr.setdefault(section, []).append(version)
            if version.day == BASELINE_DATE and version.tree is not None:
                inputs.baselines[section] = version.tree
        elif kind == FR_DOCUMENT and outcome.parsed is not None:
            doc = fr_document(record, outcome.parsed)
            inputs.documents[doc.doc_id] = doc
            parsed_fr.append((doc, outcome.parsed, outcome.parsed.meta.get("dates_statement")))
            target = record.get("correction_of")  # ".../api/v1/documents/2023-00943"
            headings = heading_corrections(outcome.parsed) if target else []
            if headings:
                corrects = "fr:" + str(target).rstrip("/").rsplit("/", 1)[-1]
                corrections.append((doc, corrects, headings))
    for section_versions in inputs.ecfr.values():
        section_versions.sort(key=lambda version: version.day)
    for doc, parsed, statement in parsed_fr:
        inputs.edges.extend(document_edges(doc, parsed))
        if doc.kind == "proposed_rule":
            continue
        for index, delay in enumerate(delays(statement)):
            targets = []
            for citation in delay.targets:
                target = _resolve_citation(citation, inputs.documents.values())
                if target is None:
                    inputs.unresolved_delays.append((doc.doc_id, citation))
                elif target not in targets:  # two citations into one document
                    targets.append(target)
            if targets:
                inputs.delays.append(
                    DelayEdge(
                        id="dl_" + stable_id("delay", doc.doc_id, str(index)),
                        doc_id=doc.doc_id,
                        targets=tuple(targets),
                        until=delay.until,
                        recorded_at=doc.published,
                        quote=delay.quote,
                    )
                )
    parsed_by_id = {doc.doc_id: parsed for doc, parsed, _ in parsed_fr}
    for correction, corrects, headings in corrections:
        if corrects in inputs.documents:
            inputs.edges.extend(
                correction_edges(correction, inputs.documents[corrects], parsed_by_id[corrects],
                                 headings)
            )  # fmt: skip
    return inputs


def correction_edges(
    correction: FrDocument, doc: FrDocument, parsed: ParsedDocument, headings: list[tuple[str, str]]
) -> list[Edge]:
    """The edges of ``doc`` whose quoted text ``correction`` changes, with the corrected text, as
    the correction's own: in force and recorded from its publication."""
    instruction = correction.instructions[0] if correction.instructions else None
    fixed = document_edges(doc, replace(parsed, root=corrected(parsed.root, headings)))
    changed = [
        edge
        for edge, original in zip(fixed, document_edges(doc, parsed), strict=True)
        if edge.content != original.content
    ]
    return [
        replace(
            edge,
            id="ed_" + stable_id("correction", correction.doc_id, edge.id),
            doc_id=correction.doc_id,
            order=order,
            effective_on=correction.effective.effective_on,
            published=correction.published,
            recorded_at=correction.published,
            quote=instruction.text if instruction else edge.quote,
            instruction=instruction.clause_path if instruction else edge.instruction,
        )
        for order, edge in enumerate(changed)
    ]
