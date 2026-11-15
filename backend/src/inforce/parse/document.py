"""One entry point for every text in the corpus: a manifest record and its raw bytes → a tree.

eCFR section versions go through the section reader and the clause-tree parser (``tree``);
Federal Register documents go through ``fr_xml``. Both give a ``Clause`` tree whose pre-order
lines, joined, are the document's laid-out text, so storage, the quality report and later the
tools treat them alike.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from inforce.parse.ecfr_xml import read_section_xml
from inforce.parse.fr_xml import first_page_of, read_fr_document
from inforce.parse.markers import strip_sentinels
from inforce.parse.tree import Anomaly, Clause, parse_section

ECFR_SECTION_VERSION = "ecfr_section_version"
FR_DOCUMENT = "fr_document"
SOURCE_KINDS = (ECFR_SECTION_VERSION, FR_DOCUMENT)


@dataclass(slots=True)
class ParsedDocument:
    doc_id: str
    source_kind: str
    root: Clause
    anomalies: list[Anomaly]
    text: str  # every clause's line in document order, joined by newlines; spans index into it
    source_text: str  # every text node of the source XML, in order: the "no text lost" oracle
    placeholder: bool = False
    meta: dict[str, Any] = field(default_factory=dict)

    def clauses(self) -> Iterator[Clause]:
        return self.root.walk()

    @property
    def text_preserved(self) -> bool:
        """True when the tree holds exactly the source's characters, in order (whitespace aside)."""
        return "".join(self.text.split()) == "".join(strip_sentinels(self.source_text).split())


def _section_identifier(citation: str) -> str:
    """The section number of a citation: "31 CFR 1010.230" → "1010.230"."""
    return citation.rsplit(" ", 1)[-1]


def parse_record(record: Mapping[str, Any], data: bytes) -> ParsedDocument:
    """Parse the raw text of one manifest record.

    Raises ``ValueError`` when the bytes are not the text the record names (a different section,
    or an unexpected root element): that is a corrupted store, not something to parse around.
    """
    doc_id = str(record["_id"])
    source_kind = record.get("source_kind")
    if source_kind == ECFR_SECTION_VERSION:
        section = read_section_xml(data)
        expected = _section_identifier(str(record.get("citation", "")))
        if section.identifier != expected:
            raise ValueError(f"{doc_id}: text is § {section.identifier}, expected § {expected}")
        parsed = parse_section(section)
        return ParsedDocument(
            doc_id=doc_id,
            source_kind=source_kind,
            root=parsed.root,
            anomalies=parsed.anomalies,
            text=parsed.text,
            source_text=section.source_text,
            placeholder=parsed.placeholder,
            meta={"identifier": parsed.identifier, "heading": parsed.title},
        )
    if source_kind == FR_DOCUMENT:
        citation = record.get("citation")
        tree = read_fr_document(data, first_page=first_page_of(str(citation or "")))
        return ParsedDocument(
            doc_id=doc_id,
            source_kind=source_kind,
            root=tree.root,
            anomalies=tree.anomalies,
            text=tree.text,
            source_text=tree.source_text,
            meta=tree.meta,
        )
    raise ValueError(f"{doc_id}: unknown source_kind {source_kind!r}")
