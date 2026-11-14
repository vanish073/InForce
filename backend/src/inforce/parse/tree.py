"""Clause-tree parser for eCFR sections (DESIGN §7).

The parser reads a section's blocks in order and rebuilds the paragraph hierarchy that the XML
leaves implicit. It works like a compiler front end with error recovery:

* The **state** is the stack of open paragraphs, as ``(level, ordinal)`` pairs.
* Each marked paragraph can **continue** the structure in a few ways: as the next sibling of an
  open paragraph (``(b)`` after ``(a)``), as the first child of the innermost one (``(1)`` under
  ``(a)``), or, at a cost, as a gap (``(d)`` after ``(b)``), a duplicate, a skipped level, or plain
  text when nothing fits.
* Ambiguous markers (``(i)``: letter or roman?) give several continuations. Instead of guessing
  locally, the parser keeps every distinct stack it can reach and its cheapest history, so later
  paragraphs settle earlier ambiguities. Because the future depends only on the stack, merging
  hypotheses with equal stacks loses nothing: this is an exact dynamic program (Viterbi), with a
  beam cap only as a safety limit.
* Costs are compared as ``(anomaly weight, skipped levels, shallowness)``. Shallowness breaks exact
  ties by preferring the deeper reading at each step, so the result is deterministic.

Anomalies are recorded, never hidden, and parsing never fails a section: in the worst case a
paragraph becomes text attached to the current clause. Every character of the section's text ends
up in exactly one clause, in document order (the "no text lost" property, tested).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from inforce.parse.ecfr_xml import (
    BlockKind,
    SectionXml,
    collapse_whitespace,
    read_section_xml,
)
from inforce.parse.markers import (
    ITALIC_CLOSE,
    ITALIC_OPEN,
    MarkerToken,
    lex_leading_markers,
    strip_sentinels,
)

BEAM_LIMIT = 64

# Anomaly weights. Text fallback is the most expensive: it gives up on structure.
W_AS_TEXT = 4
W_DUPLICATE = 3
W_GAP = 2
W_UNCLOSED = 1
W_INLINE = 1


class ClauseKind(StrEnum):
    SECTION = "section"
    PARAGRAPH = "paragraph"
    TEXT = "text"  # an unmarked paragraph: continuation or introductory text
    NOTE = "note"
    EXAMPLE = "example"
    EXTRACT = "extract"
    FOOTNOTE = "footnote"
    TABLE = "table"
    IMAGE = "image"
    CITATION = "citation"
    AMENDMENT_LINK = "amendment_link"
    APPROVAL = "approval"
    OTHER = "other"


_KIND_FOR_BLOCK = {
    BlockKind.NOTE: ClauseKind.NOTE,
    BlockKind.EXAMPLE: ClauseKind.EXAMPLE,
    BlockKind.EXTRACT: ClauseKind.EXTRACT,
    BlockKind.FOOTNOTE: ClauseKind.FOOTNOTE,
    BlockKind.TABLE: ClauseKind.TABLE,
    BlockKind.IMAGE: ClauseKind.IMAGE,
    BlockKind.CITATION: ClauseKind.CITATION,
    BlockKind.AMENDMENT_LINK: ClauseKind.AMENDMENT_LINK,
    BlockKind.APPROVAL: ClauseKind.APPROVAL,
    BlockKind.OTHER: ClauseKind.OTHER,
}


@dataclass(slots=True)
class Clause:
    path: str
    kind: ClauseKind
    text: str
    marker: str | None = None
    heading: str | None = None
    level: int | None = None
    ordinal: int | None = None
    attrs: dict[str, Any] = field(default_factory=dict)
    children: list[Clause] = field(default_factory=list)
    span: tuple[int, int] = (0, 0)

    def walk(self) -> Iterator[Clause]:
        """This clause and every descendant, in document (pre-) order."""
        yield self
        for child in self.children:
            yield from child.walk()

    def line(self) -> str:
        """How the clause reads on its own: marker and text."""
        if self.marker and self.text:
            return f"{self.marker} {self.text}"
        return self.marker or self.text

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {"path": self.path, "kind": self.kind.value}
        for key in ("marker", "heading", "level", "ordinal"):
            value = getattr(self, key)
            if value is not None:
                data[key] = value
        data["text"] = self.text
        if self.attrs:
            data["attrs"] = self.attrs
        data["span"] = list(self.span)
        if self.children:
            data["children"] = [child.to_json() for child in self.children]
        return data


@dataclass(frozen=True, slots=True)
class Anomaly:
    kind: str
    block: int  # index of the block in the section
    path: str
    detail: str

    def to_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "block": self.block, "path": self.path, "detail": self.detail}


@dataclass(slots=True)
class ParsedSection:
    identifier: str
    title: str
    placeholder: bool
    root: Clause
    anomalies: list[Anomaly]
    text: str  # every clause's line in document order, joined by newlines; spans index into it

    def clauses(self) -> Iterator[Clause]:
        return self.root.walk()

    def find(self, path: str) -> Clause:
        for clause in self.clauses():
            if clause.path == path:
                return clause
        raise KeyError(path)

    def to_json(self) -> dict[str, Any]:
        return {
            "identifier": self.identifier,
            "title": self.title,
            "placeholder": self.placeholder,
            "anomalies": [a.to_json() for a in self.anomalies],
            "root": self.root.to_json(),
        }


# -- search over readings ------------------------------------------------------------------------

type Stack = tuple[tuple[int, int], ...]  # open paragraphs: (level, ordinal), levels increasing


# A cost is (anomaly weight, skipped levels, shallowness), compared lexicographically. Plain
# tuples keep the search loop free of allocations beyond the tuples themselves.
type Cost = tuple[int, int, int]
ZERO: Cost = (0, 0, 0)


def _cost(anomalies: int = 0, skips: int = 0, shallow: int = 0) -> Cost:
    return (anomalies, skips, shallow)


def _add(a: Cost, b: Cost) -> Cost:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


@dataclass(frozen=True, slots=True)
class Step:
    """What the parser decided for one marked paragraph."""

    move: str  # sibling | child | gap | duplicate | text
    reading: int  # index into the first token's readings (-1 for text)
    opened: int  # how many leading tokens became clauses (0 for text)
    anomalies: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _History:
    step: Step
    previous: _History | None


def _first_options(stack: Stack, token: MarkerToken) -> list[tuple[Stack, Cost, Step]]:
    options: list[tuple[Stack, Cost, Step]] = []
    top_level = stack[-1][0] if stack else 0
    for index, reading in enumerate(token.readings):
        level, ordinal = int(reading.level), reading.ordinal
        open_at = next((j for j, (lv, _) in enumerate(stack) if lv == level), None)
        if open_at is not None:
            previous = stack[open_at][1]
            new = (*stack[:open_at], (level, ordinal))
            if previous == ordinal - 1:
                options.append((new, ZERO, Step("sibling", index, 1, ())))
            elif previous < ordinal - 1:
                options.append((new, _cost(W_GAP), Step("gap", index, 1, ("sequence_gap",))))
            else:
                anomaly = Step("duplicate", index, 1, ("duplicate_or_backwards",))
                options.append((new, _cost(W_DUPLICATE), anomaly))
        elif level > top_level:
            skipped = level - top_level - 1
            new = (*stack, (level, ordinal))
            if ordinal == 1:
                note = ("skipped_level",) if skipped else ()
                options.append((new, _cost(0, skipped), Step("child", index, 1, note)))
            else:
                step = Step("gap", index, 1, ("child_does_not_start_at_first",))
                options.append((new, _cost(W_GAP, skipped), step))
    return options


def _open_inline(
    stack: Stack, tokens: list[MarkerToken]
) -> tuple[Stack, Cost, int, tuple[str, ...]]:
    """Open clauses for the 2nd..nth leading markers, each a first child of the one before."""
    opened = 0
    cost = ZERO
    for token in tokens:
        top_level = stack[-1][0]
        choice = None
        for reading in token.readings:
            if reading.ordinal == 1 and int(reading.level) > top_level:
                skipped = int(reading.level) - top_level - 1
                if choice is None or skipped < choice[1]:
                    choice = (int(reading.level), skipped)
        if choice is None:
            return stack, _add(cost, _cost(W_INLINE)), opened, ("inline_marker_not_a_child",)
        stack = (*stack, (choice[0], 1))
        cost = _add(cost, _cost(0, choice[1]))
        opened += 1
    return stack, cost, opened, ()


def _search(paragraphs: list[list[MarkerToken]], *, prefer_deeper: bool = True) -> list[Step]:
    """The cheapest sequence of steps for the marked paragraphs (exact DP over stacks).

    ``prefer_deeper=False`` reverses only the final tie-break. The corpus check uses it to show
    that no parse depends on the tie-break (every section parses identically both ways).
    """
    frontier: dict[Stack, tuple[Cost, _History | None]] = {(): (ZERO, None)}
    for tokens in paragraphs:
        unclosed = _cost(W_UNCLOSED * sum(t.unclosed for t in tokens))
        unclosed_note = ("unclosed_marker",) if unclosed[0] else ()
        reached: dict[Stack, tuple[Cost, _History | None]] = {}
        for stack, (cost, history) in frontier.items():
            options: list[tuple[Stack, Cost, Step]] = []
            for new, step_cost, step in _first_options(stack, tokens[0]):
                new, inline_cost, opened, inline_note = _open_inline(new, tokens[1:])
                full = Step(step.move, step.reading, 1 + opened, step.anomalies + inline_note)
                options.append((new, _add(step_cost, inline_cost), full))
            text_step = Step("text", -1, 0, ("marker_read_as_text",))
            options.append((stack, _cost(W_AS_TEXT), text_step))
            clean = [len(s) for s, c, _ in options if c[0] == 0]
            for new, step_cost, step in options:
                shallow = 0
                if step_cost[0] == 0:
                    shallow = max(clean) - len(new) if prefer_deeper else len(new) - min(clean)
                total = _add(_add(cost, step_cost), _add(unclosed, (0, 0, max(shallow, 0))))
                tagged = Step(step.move, step.reading, step.opened, step.anomalies + unclosed_note)
                best = reached.get(new)
                if best is None or total < best[0]:
                    reached[new] = (total, _History(tagged, history))
        ranked = sorted(reached.items(), key=lambda item: (item[1][0], item[0]))
        frontier = dict(ranked[:BEAM_LIMIT])
    _, (_, history) = min(frontier.items(), key=lambda item: (item[1][0], item[0]))
    steps: list[Step] = []
    while history is not None:
        steps.append(history.step)
        history = history.previous
    return steps[::-1]


# -- building the tree ----------------------------------------------------------------------------


# After an italic run: an em dash or a spaced hyphen makes it a heading ("*Check casher*—").
_AFTER_HEADING = re.compile(r"\s*[.:]?(?:\s*\u2014|\s+-(?:\s|$))")


def _split_heading(segment: str) -> tuple[str | None, str]:
    """The clause's heading, if its text opens with one, and the clause text (heading included).

    A heading is an italic run at the very start that either ends in "." or ":"
    ("*In general.* Covered ...") or is followed by an em dash ("*Check casher*—"). The text keeps
    the heading, so no character is lost.
    """
    text = strip_sentinels(segment)
    stripped = segment.lstrip()
    if not stripped.startswith(ITALIC_OPEN):
        return None, text
    end = stripped.find(ITALIC_CLOSE)
    candidate = collapse_whitespace(stripped[1:end]) if end > 0 else ""
    if not candidate or len(candidate) > 200:
        return None, text
    if candidate.endswith((".", ":")) or _AFTER_HEADING.match(stripped, end + 1):
        return candidate.rstrip(".:").strip(), text
    return None, text


class _Builder:
    def __init__(self, section: SectionXml) -> None:
        self.root = Clause("", ClauseKind.SECTION, section.head)
        self.stack: list[Clause] = []
        self.anomalies: list[Anomaly] = []
        self.used_paths: set[str] = {""}
        self.counters: dict[tuple[str, str], int] = {}

    @property
    def current(self) -> Clause:
        return self.stack[-1] if self.stack else self.root

    def _unique(self, path: str) -> str:
        if path not in self.used_paths:
            self.used_paths.add(path)
            return path
        number = 2
        while f"{path}~{number}" in self.used_paths:
            number += 1
        self.used_paths.add(f"{path}~{number}")
        return f"{path}~{number}"

    def attach(self, parent: Clause, kind: ClauseKind, text: str, **extra: Any) -> Clause:
        key = (parent.path, kind.value)
        self.counters[key] = self.counters.get(key, 0) + 1
        name = f"{kind.value}-{self.counters[key]}"
        path = self._unique(f"{parent.path}/{name}" if parent.path else name)
        clause = Clause(path, kind, collapse_whitespace(text), **extra)
        parent.children.append(clause)
        return clause

    def open_paragraph(self, token: MarkerToken, level: int, ordinal: int, text: str) -> Clause:
        while self.stack and (self.stack[-1].level or 0) >= level:
            self.stack.pop()
        parent = self.current
        path = self._unique(f"{parent.path}/{token.value}" if parent.path else token.value)
        clause = Clause(
            path, ClauseKind.PARAGRAPH, text, marker=token.raw, level=level, ordinal=ordinal
        )
        parent.children.append(clause)
        self.stack.append(clause)
        return clause

    def note(self, kind: str, block: int, path: str, detail: str) -> None:
        self.anomalies.append(Anomaly(kind, block, path, detail))


def parse_section(section: SectionXml, *, prefer_deeper: bool = True) -> ParsedSection:
    lexed: list[list[MarkerToken]] = []
    for block in section.blocks:
        tokens = lex_leading_markers(block.marked)[0] if block.kind is BlockKind.PARAGRAPH else []
        if tokens and not tokens[0].readings:
            tokens = []  # "(abc)" fits no marker style: the paragraph is plain text
        lexed.append(tokens)
    steps = iter(_search([tokens for tokens in lexed if tokens], prefer_deeper=prefer_deeper))

    builder = _Builder(section)
    # Blocks after the last paragraph (source citation, OMB approval, form images, trailing notes)
    # belong to the section. Earlier blocks (a footnote after the paragraph that cites it, a note
    # inside a paragraph) attach to the clause open at that point. Either way the clauses, read in
    # pre-order, follow document order exactly: nothing attaches to an ancestor while a deeper
    # clause can still receive children.
    last_paragraph = max(
        (i for i, b in enumerate(section.blocks) if b.kind is BlockKind.PARAGRAPH), default=-1
    )
    for index, block in enumerate(section.blocks):
        if index > last_paragraph:
            builder.stack.clear()
        if block.kind is not BlockKind.PARAGRAPH:
            kind = _KIND_FOR_BLOCK[block.kind]
            parent = builder.current
            builder.attach(parent, kind, block.text, attrs=dict(block.attrs))
            if kind is ClauseKind.OTHER:
                builder.note("unknown_element", index, parent.path, f"<{block.tag}> kept as text")
            continue
        tokens = lexed[index]
        if not tokens:
            builder.attach(builder.current, ClauseKind.TEXT, strip_sentinels(block.marked))
            continue
        step = next(steps)
        if step.move == "text":
            clause = builder.attach(builder.current, ClauseKind.TEXT, strip_sentinels(block.marked))
            for anomaly in step.anomalies:
                builder.note(
                    anomaly, index, clause.path, f"leading {tokens[0].raw!r} fits no sequence"
                )
            continue
        opened_tokens = tokens[: step.opened]
        first = opened_tokens[0].readings[step.reading]
        levels = [(int(first.level), first.ordinal)]
        for token in opened_tokens[1:]:
            child_level = min(
                int(r.level)
                for r in token.readings
                if r.ordinal == 1 and int(r.level) > levels[-1][0]
            )
            levels.append((child_level, 1))
        # Each opened clause owns the text up to the next opened marker: "(h) *Exemptions.* (1)
        # Covered ..." gives (h) the heading "Exemptions." and (1) the rest. Markers that could not
        # be opened stay inside the last clause's text, so no character is lost.
        innermost: Clause | None = None
        for position, (token, (level, ordinal)) in enumerate(
            zip(opened_tokens, levels, strict=True)
        ):
            following = opened_tokens[position + 1] if position + 1 < len(opened_tokens) else None
            end = following.marked_start if following is not None else len(block.marked)
            heading, text = _split_heading(block.marked[token.marked_end : end])
            innermost = builder.open_paragraph(token, level, ordinal, collapse_whitespace(text))
            innermost.heading = heading
        assert innermost is not None
        for anomaly in step.anomalies:
            builder.note(anomaly, index, innermost.path, _describe(anomaly, tokens))
    root = builder.root
    text = _layout(root)
    return ParsedSection(
        identifier=section.identifier,
        title=section.title,
        placeholder=section.is_placeholder,
        root=root,
        anomalies=builder.anomalies,
        text=text,
    )


def _describe(anomaly: str, tokens: list[MarkerToken]) -> str:
    raws = " ".join(t.raw for t in tokens)
    return {
        "sequence_gap": f"{raws}: skips one or more values in its sequence",
        "child_does_not_start_at_first": f"{raws}: first child does not start at the first value",
        "duplicate_or_backwards": f"{raws}: repeats or goes back in its sequence",
        "inline_marker_not_a_child": f"{raws}: a later marker is not a first child; kept as text",
        "unclosed_marker": f"{raws}: closing parenthesis missing in the source",
        "skipped_level": f"{raws}: opens a level deeper than the next one down",
    }.get(anomaly, raws)


def _layout(root: Clause) -> str:
    """Join every clause's line in document order and record each clause's span."""
    lines: list[str] = []
    position = 0
    for clause in root.walk():
        line = clause.line()
        if not line:
            clause.span = (position, position)
            continue
        if lines:
            position += 1  # the newline before this line
        clause.span = (position, position + len(line))
        lines.append(line)
        position += len(line)
    return "\n".join(lines)


def parse_section_xml(data: bytes) -> ParsedSection:
    return parse_section(read_section_xml(data))


def text_preserved(parsed: ParsedSection, section: SectionXml) -> bool:
    """True when the clauses hold exactly the section's characters, in order (whitespace aside)."""
    return "".join(parsed.text.split()) == "".join(strip_sentinels(section.source_text).split())
