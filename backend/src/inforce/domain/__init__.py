"""Pure domain core: standard library only, no I/O (ADR-005)."""

from inforce.domain.ids import clause_version_id, normalize_text, stable_id, text_sha
from inforce.domain.interval import Interval, require_date
from inforce.domain.model import ClauseRef, DocKind, EdgeStatus, EdgeType, EffectiveBasis
from inforce.domain.timeline import Revision, ValidityStatus, ValidityTimeline

__all__ = [
    "ClauseRef",
    "DocKind",
    "EdgeStatus",
    "EdgeType",
    "EffectiveBasis",
    "Interval",
    "Revision",
    "ValidityStatus",
    "ValidityTimeline",
    "clause_version_id",
    "normalize_text",
    "require_date",
    "stable_id",
    "text_sha",
]
