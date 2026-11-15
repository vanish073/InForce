"""Federal Register full-text XML → a document tree (DESIGN §7.2 rule 9).

A Federal Register rule or proposed rule (``<RULE>``, ``<PRORULE>``) has three regions:

* the **front matter and preamble**: agency, CFR parts, RIN, subject, action, summary, the
  ``DATES`` statement, addresses and contact (``<PREAMB>``), then the supplementary information
  (``<SUPLINF>``), a long commentary organised by ``<HD SOURCE="HD1|HD2|...">`` headings;
* the **regulatory text**: amendatory instructions (``<AMDPAR>``, "2. Section 1010.380 is amended
  by: a. Revising paragraph (a)(1)(i) ..."), and the sections they add or revise, quoted with the
  paragraphs left out marked by ``<STARS/>`` or "* * *". Newer documents wrap this in
  ``<REGTEXT TITLE="31" PART="1010">``. Older ones and most proposed rules put ``<PART>``,
  ``<AMDPAR>`` and ``<SECTION>`` straight into ``<SUPLINF>``, so the region is recognised by
  element, not by wrapper;
* the **trailer**: signature, ``[FR Doc. ...]`` line and billing code.

Commentary is never regulatory text. Sections inside the regulatory text are parsed with the
same paragraph grammar as eCFR sections (``tree.parse_section`` in fragment mode), so a revised
paragraph gets the same path (``a/1/i``) as the eCFR clause it replaces.

The API serves this XML pretty-printed: every element starts on a new line indented by its
depth, including inline elements, so ``(A)(<E T="03">1</E>)`` arrives as ``(A)(⏎ 1⏎ )``.
``depretty`` removes exactly that formatting whitespace and keeps the document's own spaces
(SOURCES.md §3.1). Every character of the source text ends up in exactly one node, in document
order, which the tests check on every document.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

from inforce.parse.ecfr_xml import Block, BlockKind, SectionXml, collapse_whitespace
from inforce.parse.markers import ITALIC_CLOSE, ITALIC_OPEN
from inforce.parse.tree import Anomaly, Clause, ClauseKind, layout, parse_section

ITALIC_TYPES = frozenset({"03"})  # <E T="03">: italic in Federal Register typesetting codes
_INDENT_RUN = re.compile(r"\n( *)")
_SECTION_NUMBER = re.compile(r"\d+\.\d+[a-z]?(?:-\d+)?")
_AMDPAR_NUMBER = re.compile(r"\s*(\d{1,3}|[a-z]{1,2})\.\s")
_PAGE = re.compile(r"\b(\d+)\s*$")

# Elements whose subtree is regulatory text (amendments and the sections they quote).
REGULATORY_TAGS = frozenset(
    {"REGTEXT", "AMDPAR", "TITLE", "PART", "SUBPART", "CHAPTER", "SECTION", "AUTH", "APPENDIX"}
)
# Front matter, named apart from the preamble parts (``<AGENCY>`` is the agency's name in the
# masthead, ``<AGY>`` the "AGENCY:" paragraph), so neither path needs a ``~2`` suffix.
_FRONT_MATTER = {
    "AGENCY": "agency_name",
    "SUBAGY": "subagency",
    "CFR": "cfr",
    "DEPDOC": "docket",
    "RIN": "rin",
    "SUBJECT": "subject",
}
_PREAMBLE_PARTS = {
    "AGY": "agency",
    "ACT": "action",
    "SUM": "summary",
    "DATES": "dates",
    "EFFDATE": "dates",
    "ADD": "addresses",
    "FURINF": "contact",
}
_HEADING_LEVELS = {"HED": 0, "HD1": 1, "HD2": 2, "HD3": 3, "HD4": 4, "HD5": 5, "HD6": 6}
_LEAF_KINDS = {
    "P": ClauseKind.TEXT,
    "FP": ClauseKind.TEXT,
    "FTNT": ClauseKind.FOOTNOTE,
    "GPOTABLE": ClauseKind.TABLE,
    "GPH": ClauseKind.IMAGE,
    "EXTRACT": ClauseKind.EXTRACT,
    "NOTE": ClauseKind.NOTE,
    "EXAMPLE": ClauseKind.EXAMPLE,
    "AMDPAR": ClauseKind.AMENDATORY_INSTRUCTION,
    "STARS": ClauseKind.ELISION,
    "SIG": ClauseKind.SIGNATURE,
    "CONTENTS": ClauseKind.CONTENTS,
    "FRDOC": ClauseKind.TRAILER,
    "BILCOD": ClauseKind.TRAILER,
}
_CONTAINERS = {
    "REGTEXT": ClauseKind.REGTEXT,
    "PART": ClauseKind.PART,
    "SUBPART": ClauseKind.SUBPART,
    "CHAPTER": ClauseKind.CHAPTER,
    "AUTH": ClauseKind.AUTHORITY,
    "APPENDIX": ClauseKind.APPENDIX,
    "LSTSUB": ClauseKind.LIST_OF_SUBJECTS,
}
# Leaves whose text runs across block-level children (table rows, extract paragraphs).
_SPACED = frozenset({"GPOTABLE", "EXTRACT", "NOTE", "EXAMPLE", "SIG", "CONTENTS", "FTNT"})
_BLOCK_LEVEL = frozenset(
    {
        "P", "FP", "HD", "ROW", "ENT", "CHED", "TTITLE", "TNOTE", "TDESC", "BOXHD", "NAME",
        "TITLE", "DATED", "LI", "SECTNO", "SUBJECT", "GID", "STARS", "FTREF",
    }
)  # fmt: skip
# Blocks of a quoted section, mapped onto the eCFR block kinds the clause parser knows.
_SECTION_BLOCKS = {
    "P": BlockKind.PARAGRAPH,
    "FP": BlockKind.PARAGRAPH,
    "STARS": BlockKind.ELISION,
    "HD": BlockKind.HEADING,
    "NOTE": BlockKind.NOTE,
    "EXAMPLE": BlockKind.EXAMPLE,
    "EXTRACT": BlockKind.EXTRACT,
    "FTNT": BlockKind.FOOTNOTE,
    "GPOTABLE": BlockKind.TABLE,
    "GPH": BlockKind.IMAGE,
    "BILCOD": BlockKind.TRAILER,
}


# -- whitespace ---------------------------------------------------------------------------------


def depretty(root: ET.Element) -> None:
    """Remove the API's pretty-printing whitespace in place, keeping the document's own spaces.

    The printer puts every child element on a new line, indented by ``base + step * depth``
    spaces, and the closing tag one level less. A text run ``"\\n" + indent`` is therefore
    formatting; any space beyond the indent (``"\\n" + indent + " If an entity"``) belonged to the
    text. ``base`` and ``step`` are read from the document itself: on the 2026-11-13 corpus the
    step is 4 in 139 of the 140 documents (base 12 in 120 of them, 16 in 19), and one document
    uses base 6, step 2. Only whitespace is removed.
    """
    base_match = _INDENT_RUN.match(root.text or "")
    if base_match is None:
        return  # not pretty-printed
    base = len(base_match.group(1))
    step = 4
    for child in root:
        child_match = _INDENT_RUN.match(child.text or "") if len(child) else None
        if child_match is not None:
            step = len(child_match.group(1)) - base
            break
    if step <= 0:
        return
    _depretty(root, 0, base, step)


def _depretty(element: ET.Element, depth: int, base: int, step: int) -> None:
    if not len(element):
        return
    indent = re.compile("\n" + " " * (base + step * depth))
    closing = re.compile("\n" + " " * max(base + step * (depth - 1), 0) + "$")
    if element.text:
        element.text = indent.sub("", element.text)
    for child in element:
        if child.tail:
            child.tail = indent.sub("", child.tail)
        _depretty(child, depth + 1, base, step)
    last = element[-1]
    if last.tail:
        last.tail = closing.sub("", last.tail)


def _all_text(element: ET.Element) -> str:
    return "".join(element.itertext())


def _spaced_text(element: ET.Element) -> str:
    """All text of ``element``, with a space around every block-level descendant."""
    parts = [element.text or ""]
    for child in element:
        block = child.tag in _BLOCK_LEVEL
        parts.append(" " if block else "")
        parts.append(_spaced_text(child))
        parts.append(" " if block else "")
        parts.append(child.tail or "")
    return "".join(parts)


def _marked_paragraph(paragraph: ET.Element) -> str:
    """Paragraph text with each direct italic run (``<E T="03">``) wrapped in sentinels."""
    parts = [paragraph.text or ""]
    for child in paragraph:
        text = _all_text(child)
        if child.tag == "E" and child.get("T") in ITALIC_TYPES:
            text = ITALIC_OPEN + text + ITALIC_CLOSE
        parts.append(text)
        parts.append(child.tail or "")
    return "".join(parts)


def _table_attrs(table: ET.Element) -> dict[str, Any]:
    attrs: dict[str, Any] = {}
    title = table.find("TTITLE")
    if title is not None and collapse_whitespace(_all_text(title)):
        attrs["title"] = collapse_whitespace(_all_text(title))
    columns = [collapse_whitespace(_all_text(c)) for c in table.iter("CHED")]
    if columns:
        attrs["columns"] = columns
    attrs["rows"] = [
        [collapse_whitespace(_all_text(cell)) for cell in row if cell.tag == "ENT"]
        for row in table.iter("ROW")
    ]
    return attrs


def _last_page(element: ET.Element) -> int | None:
    page = None
    for marker in element.iter("PRTPAGE"):
        value = marker.get("P", "")
        if value.isdigit():
            page = int(value)
    return page


def first_page_of(citation: str | None) -> int | None:
    """The first page of a Federal Register citation: "90 FR 13688" → 13688."""
    match = _PAGE.search(citation or "")
    return int(match.group(1)) if match else None


# -- the document tree ---------------------------------------------------------------------------


@dataclass(slots=True)
class FrDocumentTree:
    root: Clause
    anomalies: list[Anomaly]
    text: str  # every node's line in document order; spans index into it
    source_text: str  # every text node of the source XML, in order (the "no text lost" oracle)
    meta: dict[str, Any] = field(default_factory=dict)


class _Builder:
    def __init__(self, first_page: int | None) -> None:
        self.page = first_page
        self.anomalies: list[Anomaly] = []
        self.used_paths: set[str] = {""}
        self.counters: dict[tuple[str, str], int] = {}
        self.block = 0  # running element counter, for anomaly locations

    def _path(self, parent: Clause, name: str, *, numbered: bool = True) -> str:
        if numbered:
            key = (parent.path, name)
            self.counters[key] = self.counters.get(key, 0) + 1
            name = f"{name}-{self.counters[key]}"
        path = f"{parent.path}/{name}" if parent.path else name
        if path in self.used_paths:
            number = 2
            while f"{path}~{number}" in self.used_paths:
                number += 1
            path = f"{path}~{number}"
        self.used_paths.add(path)
        return path

    def node(
        self,
        parent: Clause,
        kind: ClauseKind,
        name: str,
        text: str,
        attrs: dict[str, Any] | None = None,
        *,
        numbered: bool = True,
    ) -> Clause:
        attrs = dict(attrs or {})
        if self.page is not None:
            attrs["page"] = self.page
        clause = Clause(self._path(parent, name, numbered=numbered), kind, text, attrs=attrs)
        parent.children.append(clause)
        return clause

    def note(self, kind: str, path: str, detail: str) -> None:
        self.anomalies.append(Anomaly(kind, self.block, path, detail))

    # -- elements --------------------------------------------------------------------------

    def children(self, element: ET.Element, parent: Clause, *, nest_headings: bool) -> None:
        """Emit ``element``'s children under ``parent``.

        With ``nest_headings`` (the supplementary information), each ``<HD>`` opens a heading
        node that holds what follows it until a heading of the same or a higher level, so the
        commentary keeps its outline. Regulatory text, the list of subjects and the signature
        close all open headings: they are not part of the last commentary heading.
        """
        open_headings: list[tuple[int, Clause]] = []
        children = list(element)
        start = 0
        if children and children[0].tag == "HD" and not parent.text:
            parent.text = collapse_whitespace(_all_text(children[0]))  # the container's heading
            start = 1
        self._loose_text(element.text, parent)
        for child in children[start:]:
            if child.tag == "PRTPAGE":
                self._turn_page(child)
            elif nest_headings and child.tag == "HD":
                level = _HEADING_LEVELS.get(child.get("SOURCE", ""), 6)
                while open_headings and open_headings[-1][0] >= level:
                    open_headings.pop()
                host = open_headings[-1][1] if open_headings else parent
                heading = self.node(
                    host,
                    ClauseKind.HEADING,
                    "heading",
                    collapse_whitespace(_all_text(child)),
                    {"level": child.get("SOURCE", "")},
                )
                open_headings.append((level, heading))
                self._turn_page(child)
            else:
                if child.tag in REGULATORY_TAGS or child.tag in {"LSTSUB", "SIG"}:
                    open_headings.clear()
                host = open_headings[-1][1] if open_headings else parent
                self.element(child, host)
            target = open_headings[-1][1] if open_headings else parent
            self._loose_text(child.tail, target)

    def _loose_text(self, text: str | None, parent: Clause) -> None:
        if text and text.strip():  # text between elements is kept, never dropped
            clause = self.node(parent, ClauseKind.OTHER, "text", collapse_whitespace(text))
            self.note("loose_text", clause.path, "text outside any element kept as is")

    def _turn_page(self, element: ET.Element) -> None:
        page = _last_page(element)
        if page is not None:
            self.page = page

    def element(self, element: ET.Element, parent: Clause) -> None:
        self.block += 1
        tag = element.tag
        if tag in _FRONT_MATTER:
            text = collapse_whitespace(_all_text(element))
            self.node(parent, ClauseKind.FRONT_MATTER, _FRONT_MATTER[tag], text, numbered=False)
        elif tag in _PREAMBLE_PARTS:
            name = _PREAMBLE_PARTS[tag]
            node = self.node(parent, ClauseKind.PREAMBLE_PART, name, "", numbered=False)
            self.children(element, node, nest_headings=False)
        elif tag == "SECTION":
            self.section(element, parent)
        elif tag in _CONTAINERS:
            attrs = {}
            if tag == "REGTEXT":
                attrs = {"title": element.get("TITLE", ""), "part": element.get("PART", "")}
            node = self.node(parent, _CONTAINERS[tag], tag.lower(), "", attrs)
            self.children(element, node, nest_headings=False)
        elif tag in _LEAF_KINDS:
            self.leaf(element, parent, _LEAF_KINDS[tag])
        elif tag in ("HD", "TITLE"):  # <TITLE>: "Title 31—Money and Finance: Treasury"
            text = collapse_whitespace(_all_text(element))
            level = element.get("SOURCE") or element.tag
            self.node(parent, ClauseKind.HEADING, "heading", text, {"level": level})
            self._turn_page(element)
        else:
            text = collapse_whitespace(_spaced_text(element))
            node = self.node(parent, ClauseKind.OTHER, tag.lower(), text)
            self.note("unknown_element", node.path, f"<{tag}> kept as text")
            self._turn_page(element)

    def leaf(self, element: ET.Element, parent: Clause, kind: ClauseKind) -> None:
        tag = element.tag
        text = _spaced_text(element) if tag in _SPACED else _all_text(element)
        attrs: dict[str, Any] = {}
        if tag == "GPOTABLE":
            attrs = _table_attrs(element)
        elif tag == "AMDPAR":
            number = _AMDPAR_NUMBER.match(text)
            if number:
                attrs["number"] = number.group(1)
        name = {"AMDPAR": "amdpar", "STARS": "stars", "P": "p", "FP": "p"}.get(tag, kind.value)
        self.node(parent, kind, name, collapse_whitespace(text), attrs)
        self._turn_page(element)

    def section(self, element: ET.Element, parent: Clause) -> None:
        """A section quoted in regulatory text, parsed with the eCFR paragraph grammar."""
        sectno = element.find("SECTNO")
        subject = element.find("SUBJECT")
        number_text = _all_text(sectno) if sectno is not None else ""
        number = _SECTION_NUMBER.search(number_text)
        identifier = number.group(0) if number else ""
        head_parts = [_all_text(e) for e in (sectno, subject) if e is not None]
        head = collapse_whitespace(" ".join(head_parts))
        start_page = self.page
        blocks: list[Block] = []
        for child in element:
            if child.tag in ("SECTNO", "SUBJECT") or child.tag == "PRTPAGE":
                self._turn_page(child)
            else:
                blocks.append(self._section_block(child))
                self._turn_page(child)
            if child.tail and child.tail.strip():
                blocks.append(Block(BlockKind.OTHER, "#text", child.tail))
        if element.text and element.text.strip():
            blocks.insert(0, Block(BlockKind.OTHER, "#text", element.text))
        parsed = parse_section(SectionXml(identifier, head, tuple(blocks), ""), fragment=True)
        node = parsed.root
        name = f"sec-{identifier}" if identifier else "section"
        node.path = self._path(parent, name, numbered=not identifier)
        node.attrs = {"identifier": identifier} if identifier else {}
        if start_page is not None:
            node.attrs["page"] = start_page
        for clause in node.walk():
            if clause is not node:
                clause.path = f"{node.path}/{clause.path}"
                self.used_paths.add(clause.path)
        parent.children.append(node)
        for anomaly in parsed.anomalies:
            path = f"{node.path}/{anomaly.path}" if anomaly.path else node.path
            self.anomalies.append(Anomaly(anomaly.kind, self.block, path, anomaly.detail))

    def _section_block(self, child: ET.Element) -> Block:
        kind = _SECTION_BLOCKS.get(child.tag, BlockKind.OTHER)
        attrs: dict[str, object] = {}
        if self.page is not None:
            attrs["page"] = self.page
        if kind is BlockKind.PARAGRAPH:
            return Block(kind, child.tag, _all_text(child), _marked_paragraph(child), attrs)
        if kind is BlockKind.TABLE:
            attrs.update(_table_attrs(child))
        if kind is BlockKind.HEADING:
            attrs["level"] = child.get("SOURCE", "")
        text = _spaced_text(child) if child.tag in _SPACED else _all_text(child)
        return Block(kind, child.tag, text, attrs=attrs)


def _meta(root: Clause) -> dict[str, Any]:
    """Facts later stages read without walking the tree: the DATES statement, parts, counts."""
    meta: dict[str, Any] = {}
    regtext_parts: set[str] = set()
    sections: list[str] = []
    instructions = 0
    for clause in root.walk():
        if clause.kind is ClauseKind.FRONT_MATTER:
            field_name = clause.path.rsplit("/", 1)[-1].split("~")[0]
            meta.setdefault(field_name, clause.text)
        elif clause.kind is ClauseKind.PREAMBLE_PART:
            name = clause.path.rsplit("/", 1)[-1].split("~")[0]
            body = " ".join(c.text for c in clause.walk() if c is not clause and c.text)
            key = {"dates": "dates_statement", "action": "action_statement"}.get(name)
            if key and body:
                meta.setdefault(key, body)
        elif clause.kind is ClauseKind.REGTEXT and clause.attrs.get("part"):
            regtext_parts.add(str(clause.attrs["part"]))
        elif clause.kind is ClauseKind.AMENDATORY_INSTRUCTION:
            instructions += 1
        elif clause.kind is ClauseKind.SECTION and clause.attrs.get("identifier"):
            sections.append(str(clause.attrs["identifier"]))
    meta["regtext_parts"] = sorted(regtext_parts)
    meta["amendatory_instructions"] = instructions
    meta["quoted_sections"] = sorted(set(sections))
    return meta


def read_fr_document(data: bytes, *, first_page: int | None = None) -> FrDocumentTree:
    """Parse a Federal Register full-text XML document into a tree of nodes."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("Federal Register XML must not declare a DOCTYPE or entities")
    xml_root = ET.fromstring(data)
    source_text = _all_text(xml_root)
    if xml_root.tag not in ("RULE", "PRORULE"):
        raise ValueError(f"expected <RULE> or <PRORULE>, got <{xml_root.tag}>")
    depretty(xml_root)
    builder = _Builder(first_page)
    root = Clause("", ClauseKind.DOCUMENT, "", attrs={"element": xml_root.tag})
    if first_page is not None:
        root.attrs["page"] = first_page
    builder._loose_text(xml_root.text, root)
    for child in xml_root:
        if child.tag == "PREAMB":
            builder.block += 1
            node = builder.node(root, ClauseKind.PREAMBLE, "preamble", "", numbered=False)
            builder.children(child, node, nest_headings=True)
        elif child.tag == "SUPLINF":
            builder.block += 1
            node = builder.node(root, ClauseKind.SUPPLEMENTARY, "supplementary", "", numbered=False)
            builder.children(child, node, nest_headings=True)
        elif child.tag == "PRTPAGE":
            builder._turn_page(child)
        else:
            builder.element(child, root)
        builder._loose_text(child.tail, root)
    meta = _meta(root)
    meta["first_page"] = first_page
    meta["last_page"] = builder.page
    return FrDocumentTree(root, builder.anomalies, layout(root), source_text, meta)
