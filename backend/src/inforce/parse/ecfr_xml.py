"""eCFR section XML → a flat, ordered list of typed blocks (SOURCES.md §2.2).

A section is ``<DIV8 N="1010.230" TYPE="SECTION">`` holding a ``<HEAD>`` and a flat run of
blocks: ``<P>`` paragraphs, plus notes, examples, extracts, footnotes, tables, images, source
citations (``CITA``), amendment links (``XREF``) and OMB approvals (``APPRO``). Nesting is not in
the markup; the clause-tree parser infers it from paragraph markers.

``source_text`` (all text nodes of the section, in order) is kept as the oracle for the parser's
"no text lost" property.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from enum import StrEnum

from inforce.parse.markers import ITALIC_CLOSE, ITALIC_OPEN

_WHITESPACE = re.compile(r"\s+")
_PLACEHOLDER_HEAD = re.compile(r"§?\s*\d{4}\.\d+[a-z]?\s+xxx", re.IGNORECASE)
_HEAD_NUMBER = re.compile(r"§{1,2}\s*[\d.\-\u2013a-z]+\s+")  # \u2013: en dash in ranges


class BlockKind(StrEnum):
    PARAGRAPH = "paragraph"
    NOTE = "note"
    EXAMPLE = "example"
    EXTRACT = "extract"
    FOOTNOTE = "footnote"
    TABLE = "table"
    IMAGE = "image"
    CITATION = "citation"
    AMENDMENT_LINK = "amendment_link"
    APPROVAL = "approval"
    ELISION = "elision"  # Federal Register <STARS/>: paragraphs left out of an amendment
    HEADING = "heading"  # a heading inside a section (Federal Register <HD>)
    TRAILER = "trailer"  # page furniture inside a quoted section (Federal Register <BILCOD>)
    OTHER = "other"


_KIND_BY_TAG = {
    "P": BlockKind.PARAGRAPH,
    "NOTE": BlockKind.NOTE,
    "EXAMPLE": BlockKind.EXAMPLE,
    "EXTRACT": BlockKind.EXTRACT,
    "FTNT": BlockKind.FOOTNOTE,
    "DIV": BlockKind.TABLE,
    "img": BlockKind.IMAGE,
    "CITA": BlockKind.CITATION,
    "XREF": BlockKind.AMENDMENT_LINK,
    "APPRO": BlockKind.APPROVAL,
}


def collapse_whitespace(text: str) -> str:
    """Whitespace runs to one space, trimmed. Characters are otherwise kept exactly."""
    return _WHITESPACE.sub(" ", text).strip()


@dataclass(frozen=True, slots=True)
class Block:
    kind: BlockKind
    tag: str
    text: str  # every text node of the block, in order (not collapsed)
    marked: str = ""  # paragraphs only: text with direct <I> runs wrapped in italic sentinels
    attrs: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SectionXml:
    identifier: str
    head: str  # collapsed <HEAD> text, e.g. "§ 1010.230 Beneficial ownership requirements ..."
    blocks: tuple[Block, ...]
    source_text: str  # all text nodes of the whole section, including the head

    @property
    def title(self) -> str:
        """The head without its section number: "Beneficial ownership requirements ..."."""
        return _HEAD_NUMBER.sub("", self.head, count=1).strip()

    @property
    def is_placeholder(self) -> bool:
        """eCFR's stand-in for a section that is known but not in force yet (SOURCES.md §2.3)."""
        has_paragraphs = any(b.kind is BlockKind.PARAGRAPH for b in self.blocks)
        return bool(_PLACEHOLDER_HEAD.fullmatch(self.head)) and not has_paragraphs


# Elements that start a new line of their own inside notes, examples, extracts and tables. Their
# text is separated by a space, so "<HED>Example.</HED><PSPACE>B, the ..." does not read as
# "Example.B". Only whitespace is added, so no character changes (the parser's text check).
_BLOCK_LEVEL = frozenset(
    {"HED", "HD1", "HD2", "HD3", "P", "PSPACE", "FP", "TR", "TH", "TD", "CAPTION", "DIV", "br"}
)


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
    """Paragraph text with each direct ``<I>`` child wrapped in italic sentinels."""
    parts = [paragraph.text or ""]
    for child in paragraph:
        if child.tag == "I":
            parts.append(ITALIC_OPEN + _all_text(child) + ITALIC_CLOSE)
        else:
            parts.append(_all_text(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _table_rows(element: ET.Element) -> list[list[str]]:
    rows = []
    for row in element.iter("TR"):
        cells = [collapse_whitespace(_all_text(cell)) for cell in row if cell.tag in ("TH", "TD")]
        rows.append(cells)
    return rows


def _block(element: ET.Element) -> Block:
    kind = _KIND_BY_TAG.get(element.tag, BlockKind.OTHER)
    if kind is BlockKind.PARAGRAPH:
        return Block(kind, element.tag, _all_text(element), marked=_marked_paragraph(element))
    text = _spaced_text(element)
    attrs: dict[str, object] = {}
    if kind is BlockKind.TABLE:
        title = element.find(".//P[@class='gpotbl_title']")
        if title is not None:
            attrs["title"] = collapse_whitespace(_all_text(title))
        attrs["rows"] = _table_rows(element)
    elif kind is BlockKind.IMAGE:
        attrs["src"] = element.get("src", "")
    elif kind is BlockKind.AMENDMENT_LINK:
        attrs["id"] = element.get("ID", "")
    return Block(kind, element.tag, text, attrs=attrs)


def read_section_xml(data: bytes) -> SectionXml:
    """Parse one section's XML from the eCFR ``full`` endpoint."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("section XML must not declare a DOCTYPE or entities")
    root = ET.fromstring(data)
    if root.tag != "DIV8" or root.get("TYPE") != "SECTION":
        raise ValueError(
            f"expected <DIV8 TYPE='SECTION'>, got <{root.tag} TYPE={root.get('TYPE')!r}>"
        )
    identifier = root.get("N")
    if not identifier:
        raise ValueError("section has no N attribute")
    head_element = root.find("HEAD")
    head = collapse_whitespace(_all_text(head_element)) if head_element is not None else ""
    blocks: list[Block] = []
    if root.text and root.text.strip():
        blocks.append(Block(BlockKind.OTHER, "#text", root.text))
    for child in root:
        if child.tag != "HEAD":
            blocks.append(_block(child))
        if child.tail and child.tail.strip():  # loose text between blocks is kept, never dropped
            blocks.append(Block(BlockKind.OTHER, "#text", child.tail))
    return SectionXml(identifier, head, tuple(blocks), _all_text(root))
