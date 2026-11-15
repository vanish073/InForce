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

import hashlib
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from inforce.domain.ids import text_sha
from inforce.parse.ecfr_xml import (
    BlockKind,
    SectionXml,
    collapse_whitespace,
    read_section_xml,
)
from inforce.parse.markers import (
    ITALIC_CLOSE,
    ITALIC_OPEN,
    MAX_HEADING,
    Level,
    MarkerToken,
    lex_leading_markers,
    readings_for,
    strip_sentinels,
)

BEAM_LIMIT = 64

# Anomaly weights. Text fallback is the most expensive: it gives up on structure.
W_AS_TEXT = 4
W_DUPLICATE = 3
W_GAP = 2
W_UNCLOSED = 1
W_INLINE = 1
W_STYLE_SLIP = 1  # a marker set in the wrong type: roman "(1)" for italic "(1)", or the reverse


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
    ELISION = "elision"
    HEADING = "heading"
    TRAILER = "trailer"  # page furniture: "[FR Doc. ...]", billing code
    # Federal Register documents (parse.fr_xml)
    DOCUMENT = "document"
    PREAMBLE = "preamble"
    PREAMBLE_PART = "preamble_part"  # agency, action, summary, dates, addresses, contact
    FRONT_MATTER = "front_matter"  # agency name, CFR parts, RIN, subject
    SUPPLEMENTARY = "supplementary"
    LIST_OF_SUBJECTS = "list_of_subjects"
    REGTEXT = "regtext"
    CHAPTER = "chapter"
    PART = "part"
    SUBPART = "subpart"
    AMENDATORY_INSTRUCTION = "amendatory_instruction"
    AUTHORITY = "authority"
    APPENDIX = "appendix"
    SIGNATURE = "signature"
    CONTENTS = "contents"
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
    BlockKind.ELISION: ClauseKind.ELISION,
    BlockKind.HEADING: ClauseKind.HEADING,
    BlockKind.TRAILER: ClauseKind.TRAILER,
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
    levels: tuple[tuple[int, int], ...]  # (level, ordinal) of each opened marker; () for text
    anomalies: tuple[str, ...]

    @property
    def opened(self) -> int:
        return len(self.levels)


def _readings(token: MarkerToken) -> list[tuple[int, int, str | None]]:
    """``(level, ordinal, slip)`` for every way to read ``token``.

    Besides the lexer's readings (``slip`` is None), a marker may have been set in the wrong type,
    a drafting slip seen in Federal Register documents: a roman ``(1)`` under ``(A)`` where only
    an italic ``(1)`` fits (``marker_not_italic``), or an italic ``(b)`` where a plain ``(b)`` is
    meant (``marker_unexpectedly_italic``). Such a reading is allowed only for a clean move (the
    next sibling of an open marker, or the first child exactly one level down), costs
    ``W_STYLE_SLIP``, and is reported, so it repairs the slip without inventing structure.
    """
    found: list[tuple[int, int, str | None]] = [
        (int(r.level), r.ordinal, None) for r in token.readings
    ]
    if token.italic:
        for reading in readings_for(token.value, italic=False):
            found.append((int(reading.level), reading.ordinal, "marker_unexpectedly_italic"))
    else:
        for reading in token.readings:
            if reading.level in (Level.ARABIC, Level.ROMAN):
                found.append((int(reading.level) + 3, reading.ordinal, "marker_not_italic"))
    return found


@dataclass(frozen=True, slots=True)
class _History:
    step: Step
    previous: _History | None


def _first_options(
    stack: Stack, token: MarkerToken, *, elided: bool = False
) -> list[tuple[Stack, Cost, Step]]:
    """Ways the paragraph's first marker can continue ``stack``.

    ``elided`` is set when paragraphs were left out just before this one (an amendment's
    ``<STARS/>`` or a "* * *" paragraph, DESIGN §7.2): skipping values or starting a child list
    past its first value is then expected, so it is free and not an anomaly.
    """
    gap_cost = ZERO if elided else _cost(W_GAP)
    options: list[tuple[Stack, Cost, Step]] = []
    top_level = stack[-1][0] if stack else 0
    for level, ordinal, slip in _readings(token):
        opened = ((level, ordinal),)
        open_at = next((j for j, (lv, _) in enumerate(stack) if lv == level), None)
        if open_at is not None:
            previous = stack[open_at][1]
            new = (*stack[:open_at], (level, ordinal))
            if previous == ordinal - 1:
                cost, step = ZERO, Step("sibling", opened, ())
            elif previous < ordinal - 1:
                note = () if elided else ("sequence_gap",)
                cost, step = gap_cost, Step("gap", opened, note)
            else:
                cost, step = (
                    _cost(W_DUPLICATE),
                    Step("duplicate", opened, ("duplicate_or_backwards",)),
                )
        elif level > top_level:
            skipped = level - top_level - 1
            new = (*stack, (level, ordinal))
            if ordinal == 1:
                note = ("skipped_level",) if skipped else ()
                cost, step = _cost(0, skipped), Step("child", opened, note)
            else:
                note = () if elided else ("child_does_not_start_at_first",)
                cost, step = _add(gap_cost, _cost(0, skipped)), Step("gap", opened, note)
        else:
            continue
        if slip is not None:
            if step.anomalies or step.move not in ("sibling", "child"):
                continue  # only a clean move may assume a slip in the type
            cost, step = _add(cost, _cost(W_STYLE_SLIP)), Step(step.move, opened, (slip,))
        options.append((new, cost, step))
    return options


def _open_inline(
    stack: Stack, tokens: list[MarkerToken], *, elided: bool = False
) -> tuple[Stack, Cost, tuple[tuple[int, int], ...], tuple[str, ...]]:
    """Open clauses for the 2nd..nth leading markers, each a first child of the one before.

    Each marker takes the reading that skips the fewest levels, preferring a reading without a
    type slip. After an elision (``elided``) an inline marker may also be a later child, as in an
    amendment's ``(t)(11) An investment adviser.`` with ``(t)(1)``-``(10)`` left out. Returns the
    new stack, the cost, the opened ``(level, ordinal)`` pairs and the anomalies.
    """
    cost = ZERO
    opened: list[tuple[int, int]] = []
    notes: list[str] = []
    for token in tokens:
        top_level = stack[-1][0]
        # (has slip, skipped levels, not first, level, ordinal, slip)
        choice: tuple[bool, int, bool, int, int, str | None] | None = None
        for level, ordinal, slip in _readings(token):
            if level <= top_level or (ordinal != 1 and not elided):
                continue
            if slip is not None and (level != top_level + 1 or ordinal != 1):
                continue  # a type slip only for the first child one level down
            candidate = (
                slip is not None,
                level - top_level - 1,
                ordinal != 1,
                level,
                ordinal,
                slip,
            )
            if choice is None or candidate[:5] < choice[:5]:
                choice = candidate
        if choice is None:
            notes.append("inline_marker_not_a_child")
            return stack, _add(cost, _cost(W_INLINE)), tuple(opened), tuple(notes)
        _, skipped, _, level, ordinal, slip = choice
        stack = (*stack, (level, ordinal))
        cost = _add(cost, _cost(W_STYLE_SLIP if slip else 0, skipped))
        if slip:
            notes.append(slip)
        opened.append((level, ordinal))
    return stack, cost, tuple(opened), tuple(notes)


def _search(
    paragraphs: list[list[MarkerToken]],
    *,
    prefer_deeper: bool = True,
    elided: list[bool] | None = None,
) -> list[Step]:
    """The cheapest sequence of steps for the marked paragraphs (exact DP over stacks).

    ``prefer_deeper=False`` reverses only the final tie-break. The corpus check uses it to show
    that no parse depends on the tie-break (every section parses identically both ways).
    ``elided[i]`` says that paragraphs were left out just before paragraph ``i``.
    """
    frontier: dict[Stack, tuple[Cost, _History | None]] = {(): (ZERO, None)}
    flags = elided if elided is not None else [False] * len(paragraphs)
    for tokens, after_elision in zip(paragraphs, flags, strict=True):
        unclosed = _cost(W_UNCLOSED * sum(t.unclosed for t in tokens))
        unclosed_note = ("unclosed_marker",) if unclosed[0] else ()
        reached: dict[Stack, tuple[Cost, _History | None]] = {}
        for stack, (cost, history) in frontier.items():
            options: list[tuple[Stack, Cost, Step]] = []
            for new, step_cost, step in _first_options(stack, tokens[0], elided=after_elision):
                new, inline_cost, opened, inline_note = _open_inline(
                    new, tokens[1:], elided=after_elision
                )
                full = Step(step.move, step.levels + opened, step.anomalies + inline_note)
                options.append((new, _add(step_cost, inline_cost), full))
            text_step = Step("text", (), ("marker_read_as_text",))
            options.append((stack, _cost(W_AS_TEXT), text_step))
            clean = [len(s) for s, c, _ in options if c[0] == 0]
            for new, step_cost, step in options:
                shallow = 0
                if step_cost[0] == 0:
                    shallow = max(clean) - len(new) if prefer_deeper else len(new) - min(clean)
                total = _add(_add(cost, step_cost), _add(unclosed, (0, 0, max(shallow, 0))))
                tagged = Step(step.move, step.levels, step.anomalies + unclosed_note)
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


_STARS = re.compile(r"\*(?:\s*\*){2,}")

# After an italic run: an em dash, a spaced hyphen, or a period or colon outside the run makes it a
# heading ("*Check casher*—", "*Recordkeeping requirements*. (i)").
_AFTER_HEADING = re.compile(r"\s*(?:[.:](?:\s|$)|[.:]?(?:\s*\u2014|\s+-(?:\s|$)))")


def _split_heading(segment: str) -> tuple[str | None, str]:
    """The clause's heading, if its text opens with one, and the clause text (heading included).

    A heading is an italic run at the very start that either ends in ".", ":" or an em dash
    ("*In general.* Covered ...", "*Reports required—*(1)", the Federal Register's style) or is
    followed by an em dash ("*Check casher*—"). The text keeps
    the heading, so no character is lost.
    """
    text = strip_sentinels(segment)
    stripped = segment.lstrip()
    if not stripped.startswith(ITALIC_OPEN):
        return None, text
    end = stripped.find(ITALIC_CLOSE)
    candidate = collapse_whitespace(stripped[1:end]) if end > 0 else ""
    if not candidate or len(candidate) > MAX_HEADING:
        return None, text
    if candidate.endswith((".", ":", "\u2014")) or _AFTER_HEADING.match(stripped, end + 1):
        return candidate.rstrip(".:\u2014").strip(), text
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


def has_elision(text: str) -> bool:
    """True when ``text`` contains "* * *" (three or more stars, any spacing).

    In an amendment the stars stand for text left out: a whole paragraph (``(a) * * *``), the
    rest of one after its heading (``(2) *Exempt person.* * * *``), or a part in the middle.
    """
    return _STARS.search(strip_sentinels(text)) is not None


def parse_section(
    section: SectionXml, *, prefer_deeper: bool = True, fragment: bool = False
) -> ParsedSection:
    """Parse a section's blocks into a clause tree.

    ``fragment`` is for a section quoted in a Federal Register amendment, which shows only the
    paragraphs it changes: the first paragraph may start anywhere, and ``<STARS/>`` or a
    "* * *" paragraph marks text left out (DESIGN §7.2 rule 9).
    """
    lexed: list[list[MarkerToken]] = []
    elided: list[bool] = []
    after_elision = fragment
    for block in section.blocks:
        tokens = lex_leading_markers(block.marked)[0] if block.kind is BlockKind.PARAGRAPH else []
        if tokens and not _readings(tokens[0]):
            tokens = []  # "(abc)" fits no marker style: the paragraph is plain text
        lexed.append(tokens)
        if block.kind is BlockKind.ELISION:
            after_elision = True
        elif tokens:
            elided.append(after_elision)
            after_elision = has_elision(block.marked[tokens[-1].marked_end :])
    marked = [tokens for tokens in lexed if tokens]
    steps = iter(_search(marked, prefer_deeper=prefer_deeper, elided=elided))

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
        levels = step.levels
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
            innermost.attrs.update(block.attrs)
            if has_elision(innermost.text):
                innermost.attrs["elided"] = True  # partial text: the stars stand for the rest
        assert innermost is not None
        for anomaly in step.anomalies:
            builder.note(anomaly, index, innermost.path, _describe(anomaly, tokens))
    root = builder.root
    text = layout(root)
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
        "marker_not_italic": f"{raws}: read as an italic marker printed in roman type",
        "marker_unexpectedly_italic": f"{raws}: read as a plain marker printed in italics",
    }.get(anomaly, raws)


def layout(root: Clause) -> str:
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


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def outline(root: Clause) -> str:
    """A compact, diff-friendly view of a tree, one line per clause in document order.

    Each line holds the path, kind, marker, heading, text length, and short hashes of the text and
    the attributes, separated by tabs. The golden files of large documents use it: any change to
    structure, text boundaries or attributes changes a line.
    """
    lines = []
    for clause in root.walk():
        attrs = canonical_json(clause.attrs) if clause.attrs else ""
        lines.append(
            "\t".join(
                (
                    clause.path or "(root)",
                    clause.kind.value,
                    clause.marker or "",
                    clause.heading or "",
                    str(len(clause.text)),
                    text_sha(clause.text)[:12],
                    hashlib.sha256(attrs.encode("utf-8")).hexdigest()[:8] if attrs else "",
                )
            )
        )
    return "\n".join(lines) + "\n"


def parse_section_xml(data: bytes) -> ParsedSection:
    return parse_section(read_section_xml(data))


def text_preserved(parsed: ParsedSection, section: SectionXml) -> bool:
    """True when the clauses hold exactly the section's characters, in order (whitespace aside)."""
    return "".join(parsed.text.split()) == "".join(strip_sentinels(section.source_text).split())
