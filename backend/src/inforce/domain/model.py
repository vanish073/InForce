"""Vocabulary of the validity graph: document kinds, edge types, edge statuses, references."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class DocKind(StrEnum):
    """What a document in the corpus is (``documents.kind``, DESIGN §5)."""

    SECTION = "section"  # one eCFR section as it stood from a version date
    RULE = "rule"  # Federal Register final rule
    INTERIM_FINAL_RULE = "interim_final_rule"
    PROPOSED_RULE = "proposed_rule"  # never in force: a decoy for a plain retriever
    ORDER = "order"  # special measures, geographic targeting orders
    CORRECTION = "correction"
    NOTICE = "notice"


class EffectiveBasis(StrEnum):
    """How a document's effective date was established."""

    STATED = "stated"  # the document's DATES statement: "This rule is effective March 26, 2025."
    IMMEDIATE = "immediate_effect"  # "effective immediately": the publication date, stated
    DEFAULTED = "defaulted_to_issue_date"  # nothing stated; lower confidence, flagged for review
    ECFR_VERSION_DATE = "ecfr_version_date"  # an eCFR section version: the version's own date
    FR_EFFECTIVE_ON = "fr_effective_on"  # the Federal Register API's ``effective_on`` field


class EdgeType(StrEnum):
    """Relations between documents and clauses. See docs/DESIGN.md section 8.1."""

    SUPERSEDES = "supersedes"
    WITHDRAWS = "withdraws"
    AMENDS_SUBSTITUTE = "amends_substitute"
    AMENDS_INSERT = "amends_insert"
    AMENDS_DELETE = "amends_delete"
    CONSOLIDATES_INTO = "consolidates_into"
    DELAYS = "delays"  # src moves the effective date of dst's changes ("is delayed until ...")
    REFERENCES = "references"

    @property
    def changes_validity(self) -> bool:
        """False only for plain cross-references, which never open or close an interval."""
        return self is not EdgeType.REFERENCES

    @property
    def requires_clause_target(self) -> bool:
        """Amendments act on a specific clause, so their target must name a path."""
        return self in {
            EdgeType.AMENDS_SUBSTITUTE,
            EdgeType.AMENDS_INSERT,
            EdgeType.AMENDS_DELETE,
        }


class EdgeStatus(StrEnum):
    """Lifecycle of an edge. Only asserted and approved edges feed the interval derivation."""

    ASSERTED = "asserted"  # high-precision deterministic rule, with a source quote
    PROPOSED = "proposed"  # staged by the agent; waits for a person
    APPROVED = "approved"  # a person approved it
    REJECTED = "rejected"  # a person rejected it

    @property
    def counts_for_derivation(self) -> bool:
        return self in {EdgeStatus.ASSERTED, EdgeStatus.APPROVED}


_PATH_MARK = "#"


@dataclass(frozen=True, slots=True)
class ClauseRef:
    """A whole document (``path is None``) or one clause in it.

    Example: ``ecfr:31/1010.380@2024-01-01#a/1/i``.
    """

    doc_id: str
    path: str | None = None

    def __post_init__(self) -> None:
        if not self.doc_id or _PATH_MARK in self.doc_id:
            raise ValueError(f"invalid doc_id: {self.doc_id!r}")
        if self.path is not None and not self.path.strip():
            raise ValueError("path must be None (whole document) or non-blank")

    @property
    def is_document(self) -> bool:
        return self.path is None

    def __str__(self) -> str:
        return self.doc_id if self.path is None else f"{self.doc_id}{_PATH_MARK}{self.path}"

    @classmethod
    def parse(cls, text: str) -> ClauseRef:
        doc_id, mark, path = text.partition(_PATH_MARK)
        return cls(doc_id, path if mark else None)
