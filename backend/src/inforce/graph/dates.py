"""Effective dates of Federal Register documents (DESIGN §8.3).

A rule's text changes the CFR on its **effective date**, not its publication date, and the two often
differ (§ 1010.380 was published 2022-09-30 and took effect 2024-01-01). The date comes from the
document's own ``DATES`` statement when it states one; the API's ``effective_on`` is the fallback;
the publication date is the last resort and is flagged. ``effective_basis`` records which was used,
and a disagreement between the statement and the API is flagged for a person.

Compliance and applicability dates are not effective dates ("Covered financial institutions must
comply ... by May 11, 2018"): the text is in force from the effective date even when compliance is
required later, which is what eCFR shows too.

A statement can also **delay** another document ("the effective date of the rule published ... at
89 FR 72156 is delayed until January 1, 2028"). Those are relations between documents, returned
separately (``Delay``) and turned into ``DELAYS`` edges.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from inforce.domain.model import DocKind, EffectiveBasis

_MONTHS = {
    name: number
    for number, names in enumerate(
        (
            ("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"),
            ("may",), ("june", "jun"), ("july", "jul"), ("august", "aug"),
            ("september", "sep", "sept"), ("october", "oct"), ("november", "nov"),
            ("december", "dec"),
        ),
        start=1,
    )
    for name in names
}  # fmt: skip
_DATE = r"(?P<month>[A-Z][a-z]{2,8})\.?\s+(?P<day>\d{1,2}),\s+(?P<year>\d{4})"
_DATE_RE = re.compile(_DATE)
_EFFECTIVE = re.compile(
    r"(?:effective|takes effect)(?:\s+date)?\s*(?:on|as of)?\s*:?\s*" + _DATE, re.IGNORECASE
)
_THIS_RULE_IS = re.compile(r"\bThis (?:rule|action|order) is\s+" + _DATE)  # "effective" missing
_AS_OF = re.compile(r"\b[Aa]s of\s+" + _DATE)  # "The finding is withdrawn as of March 17, 2016."
# In a delay, citations after these words name earlier changes, not the documents delayed now.
_HISTORY = re.compile(
    r",?\s+(?:and\s+)?(?:as\s+)?(?:extended|amended)\s+(?:in|by)\b", re.IGNORECASE
)
_DAYS_AFTER = re.compile(
    r"effective\s*\[\s*(?P<days>\d+)\s+days?\s+after\s+(?:the\s+date\s+of\s+)?publication",
    re.IGNORECASE,
)
_ON_PUBLICATION = re.compile(
    r"effective\s+(?:on|upon)\s+(?:the\s+date\s+of\s+)?(?:its\s+)?publication", re.IGNORECASE
)
_SENTENCE = re.compile(r"(?<=[.;])\s+(?=[A-Z])")
_NOT_EFFECTIVE = re.compile(r"\b(?:comply|compliance|applicab|comment)", re.IGNORECASE)
_DELAY = re.compile(
    r"effective date of (?P<what>.+?) is (?:delayed|extended|postponed)\s+(?:until|to)\s+" + _DATE,
    re.IGNORECASE,
)
_FR_CITATION = re.compile(r"\b(?P<volume>\d{1,3})\s+FR\s+(?P<page>\d{1,6})\b")


def parse_date(match: re.Match[str]) -> date | None:
    """The date of a ``_DATE`` match, or None when it is not a real date."""
    month = _MONTHS.get(match.group("month").lower())
    if month is None:
        return None
    try:
        return date(int(match.group("year")), month, int(match.group("day")))
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class EffectiveDate:
    effective_on: date | None
    basis: EffectiveBasis | None
    flags: tuple[str, ...] = ()

    @property
    def needs_review(self) -> bool:
        return any(flag in _REVIEW_FLAGS for flag in self.flags)


_REVIEW_FLAGS = frozenset(
    {"api_disagrees", "defaulted_to_publication", "bare_date", "statement_lacks_effective"}
)


@dataclass(frozen=True, slots=True)
class Delay:
    """'The effective date of <targets> is delayed until <until>', stated in a document."""

    targets: tuple[str, ...]  # Federal Register citations ("89 FR 72156")
    until: date
    quote: str


def _sentences(statement: str) -> list[str]:
    return [s.strip() for s in _SENTENCE.split(statement) if s.strip()]


def stated_effective_date(statement: str, published: date) -> tuple[date | None, tuple[str, ...]]:
    """The effective date a ``DATES`` statement gives for its own document, with flags.

    Sentences about delaying another document, compliance, applicability or comments are skipped.
    """
    for sentence in _sentences(statement):
        if _DELAY.search(sentence):
            continue
        if (days := _DAYS_AFTER.search(sentence)) is not None:
            return published + timedelta(days=int(days.group("days"))), ("computed_days_after",)
        if _ON_PUBLICATION.search(sentence):
            return published, ("on_publication",)
        if (match := _EFFECTIVE.search(sentence)) is not None:
            prefix = sentence[: match.start()]
            if not _NOT_EFFECTIVE.search(prefix):
                return parse_date(match), ()
    for sentence in _sentences(statement):
        if _DELAY.search(sentence) or _NOT_EFFECTIVE.search(sentence):
            continue
        if (match := _THIS_RULE_IS.search(sentence)) is not None:
            return parse_date(match), ("statement_lacks_effective",)
        if (match := _AS_OF.search(sentence)) is not None:
            return parse_date(match), ("as_of",)
    bare = statement.strip().rstrip(".")
    if (match := _DATE_RE.fullmatch(bare)) is not None:
        return parse_date(match), ("bare_date",)
    return None, ()


def effective_date(
    *,
    kind: str,
    statement: str | None,
    api_effective_on: date | None,
    published: date,
) -> EffectiveDate:
    """When a document's changes take effect, and how we know (``effective_basis``)."""
    if kind == DocKind.PROPOSED_RULE:
        return EffectiveDate(None, None, ("proposed_rule",))  # never in force (DESIGN §8.3)
    stated, flags = stated_effective_date(statement or "", published)
    if stated is not None:
        basis = EffectiveBasis.IMMEDIATE if "on_publication" in flags else EffectiveBasis.STATED
        if api_effective_on is not None and api_effective_on != stated:
            flags = (*flags, "api_disagrees")
        return EffectiveDate(stated, basis, flags)
    if api_effective_on is not None:
        return EffectiveDate(
            api_effective_on, EffectiveBasis.FR_EFFECTIVE_ON, ("not_in_statement",)
        )
    return EffectiveDate(published, EffectiveBasis.DEFAULTED, ("defaulted_to_publication",))


def delays(statement: str | None) -> list[Delay]:
    """Every 'the effective date of ... is delayed/extended until <date>' in a statement."""
    found: list[Delay] = []
    for sentence in _sentences(statement or ""):
        match = _DELAY.search(sentence)
        if match is None:
            continue
        until = parse_date(match)
        what = _HISTORY.split(match.group("what"), maxsplit=1)[0]
        targets = tuple(
            f"{m.group('volume')} FR {m.group('page')}" for m in _FR_CITATION.finditer(what)
        )
        if until is not None and targets:
            found.append(Delay(targets, until, sentence))
    return found
