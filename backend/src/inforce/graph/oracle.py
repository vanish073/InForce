"""The derivation checked against eCFR's own history (the oracle).

The derivation reads eCFR only on the baseline date. Every later eCFR version of a section is then
an independent answer to "what did the section say from this day?", and each is compared with the
derived section in force on that day. The comparison is by **reading**: path → text, with
differences that change nothing for a reader set aside:

* whitespace, and dash style ("requirements -" in old eCFR XML, "requirements—" in later XML and
  in the Federal Register);
* the section heading's final period (the Federal Register prints it without one);
* a reserved range eCFR prints as one line, "(2)—(3) [Reserved]" (an em dash), which is the reserved
  paragraphs (2) and (3).

A version that does not match is **classified**, and only an unexplained one is a failure:

``placeholder``
    eCFR shows its stand-in ("§ 1010.660 xxx") while the derived section is not in force.
``early``
    eCFR shows text from this day that the derivation puts in force later, on the rule's
    effective date (eCFR files some rules under their publication date).
``ecfr_corrected_later``
    the derived text equals eCFR's next version, which no rule explains: eCFR codified this day
    wrongly and corrected itself.
``unparsed_instruction``
    a rule in force (or a correction published) on this day has an instruction the grammar
    reports unparsed, for this section or its part.
``ecfr_editorial``
    no rule in the corpus names the section between eCFR's previous version and this one: eCFR
    changed its own text (a typo fixed, markup changed).
``mismatch``
    none of the above; a person must look.

The check also runs on every day the derived text changes and eCFR has no version, against the
eCFR version in force that day:

``future``
    the day is after eCFR's ``up_to_date_as_of``: eCFR cannot show it yet.
``ecfr_late``
    eCFR shows the derived text from a later day (it posted the rule late).
``ecfr_skipped``
    eCFR never shows this text: its version in force already has text the derivation puts in
    force later (eCFR's "2019-10-04" § 1010.821 prints the penalty table of February 19, 2020, so
    the table of October 10, 2019 is in no eCFR version).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from inforce.domain.ids import normalize_text
from inforce.graph.build import EcfrVersion, FrDocument
from inforce.graph.derive import Derivation, SectionVersion
from inforce.graph.designations import DesignationError, expand, path_text
from inforce.graph.instructions import Outcome
from inforce.graph.sections import ELISION, Node

MATCH = "match"
PLACEHOLDER = "placeholder"
EARLY = "early"
CORRECTED_LATER = "ecfr_corrected_later"
UNPARSED = "unparsed_instruction"
EDITORIAL = "ecfr_editorial"
MISMATCH = "mismatch"
FUTURE = "future"
LATE = "ecfr_late"
SKIPPED = "ecfr_skipped"
CLASSES = (
    MATCH, PLACEHOLDER, EARLY, CORRECTED_LATER, UNPARSED, EDITORIAL, FUTURE, LATE, SKIPPED,
    MISMATCH,
)  # fmt: skip

_DASH = re.compile("\\s*(?:\u2014|\u2013|(?<=\\s)-(?=\\s|$))\\s*")  # em, en dash, " - "
_RESERVED_RANGE = re.compile(
    "^\\((?P<first>\\w{1,6})\\)\\s*(?:\u2014|\u2013|-|through)\\s*\\((?P<last>\\w{1,6})\\)\\s*"
    r"\[Reserved\]\.?$"
)


def _text(text: str) -> str:
    return _DASH.sub("—", normalize_text(text))


def reading(tree: Node | None) -> dict[str, str] | None:
    """What a reader sees in a section: path → normalised text (see the module docstring)."""
    if tree is None:
        return None
    found: dict[str, str] = {}
    for path, node in tree.walk():
        if node.kind == ELISION:
            continue
        text = _text(node.text)
        if not path:
            found[path] = text.rstrip(".")
            continue
        match = _RESERVED_RANGE.match(text)
        if node.kind == "text" and match is not None:
            parent = tuple(path.split("/")[:-1])
            try:
                paths = expand(f"({match['first']}) through ({match['last']})", context=parent)
            except DesignationError:
                found[path] = text
                continue
            for reserved in paths:
                found[path_text(reserved)] = "[Reserved]"
            continue
        found[path] = text
    return found


@dataclass(frozen=True, slots=True)
class Check:
    section: str
    day: date  # the eCFR version's date, or a day the derived text changes
    ecfr_version: date | None  # the eCFR version compared (None: eCFR has none in force)
    verdict: str
    derived_start: date | None  # the derived version in force on ``day`` (None: none)
    detail: str = ""
    differing: tuple[str, ...] = ()  # paths whose reading differs (for a person)

    def to_json(self) -> dict[str, Any]:
        return {
            "section": self.section,
            "day": self.day.isoformat(),
            "ecfr_version": None if self.ecfr_version is None else self.ecfr_version.isoformat(),
            "verdict": self.verdict,
            "derived_version": None
            if self.derived_start is None
            else self.derived_start.isoformat(),
            "detail": self.detail,
            "differing_paths": list(self.differing),
        }


def _differing(a: Mapping[str, str] | None, b: Mapping[str, str] | None) -> tuple[str, ...]:
    a, b = a or {}, b or {}
    return tuple(sorted(p for p in set(a) | set(b) if a.get(p) != b.get(p)))[:20]


def _part(section: str) -> str:
    return section.split(".", 1)[0]


def check(
    ecfr: Mapping[str, list[EcfrVersion]],
    derivation: Derivation,
    documents: Mapping[str, FrDocument],
    *,
    baseline_date: date,
    ecfr_as_of: date | None,
) -> list[Check]:
    """One ``Check`` per eCFR version after the baseline date, and per day the derived text changes
    without one, in (section, day) order."""
    naming = _documents_naming(documents.values(), derivation)
    checks: list[Check] = []
    for section, versions in sorted(ecfr.items()):
        derived = derivation.versions.get(section, [])
        for index, version in enumerate(versions):
            if version.day <= baseline_date:
                continue
            at = derivation.at(section, version.day)
            ours = reading(at.tree) if at is not None else None
            theirs = reading(version.tree)
            start = at.start if at is not None else None
            verdict, detail = MATCH, ""
            if ours != theirs:
                verdict, detail = _classify(
                    section, index, versions, ours, theirs, at.tree if at else None,
                    derived, naming, documents, derivation,
                )  # fmt: skip
            differing = () if verdict == MATCH else _differing(ours, theirs)
            checks.append(
                Check(section, version.day, version.day, verdict, start, detail, differing)
            )
    for section, derived_versions in sorted(derivation.versions.items()):
        versions = list(ecfr.get(section, []))
        days = {version.day for version in versions}
        for derived_version in derived_versions[1:]:
            if derived_version.start not in days:
                checks.append(_check_derived_day(section, derived_version, versions, ecfr_as_of))
    return sorted(checks, key=lambda item: (item.section, item.day))


def _check_derived_day(
    section: str, derived: SectionVersion, versions: list[EcfrVersion], ecfr_as_of: date | None
) -> Check:
    day = derived.start
    ours = reading(derived.tree)
    before = [v for v in versions if v.day <= day]
    after = [v for v in versions if v.day > day]
    in_force = before[-1] if before else None
    theirs = reading(in_force.tree) if in_force is not None else None
    compared = in_force.day if in_force is not None else None

    def make(verdict: str, detail: str = "") -> Check:
        differing = () if verdict == MATCH else _differing(ours, theirs)
        return Check(section, day, compared, verdict, day, detail, differing)

    if ours == theirs:
        return make(MATCH)
    if ecfr_as_of is not None and day > ecfr_as_of:
        return make(FUTURE, f"after eCFR's history ends ({ecfr_as_of.isoformat()})")
    if after and reading(after[0].tree) == ours:
        return make(LATE, f"eCFR shows this text from {after[0].day.isoformat()}")
    if in_force is not None and in_force.day < day:
        return make(SKIPPED, f"eCFR's version of {in_force.day.isoformat()} already has later text")
    return make(MISMATCH, "unexplained")


def _documents_naming(
    documents: Iterable[FrDocument], derivation: Derivation
) -> dict[str, list[tuple[date, date | None, str]]]:
    """Section → (publication date, effective date, document) of every rule naming it."""
    naming: dict[str, list[tuple[date, date | None, str]]] = {}
    for doc in documents:
        if doc.kind == "proposed_rule":
            continue
        effective = derivation.effective.get(doc.doc_id, doc.effective.effective_on)
        for section in sorted({s for i in doc.instructions for s in i.sections}):
            naming.setdefault(section, []).append((doc.published, effective, doc.doc_id))
    return naming


def _classify(
    section: str,
    index: int,
    versions: list[EcfrVersion],
    ours: dict[str, str] | None,
    theirs: dict[str, str] | None,
    tree: Node | None,
    derived: list[SectionVersion],
    naming: Mapping[str, list[tuple[date, date | None, str]]],
    documents: Mapping[str, FrDocument],
    derivation: Derivation,
) -> tuple[str, str]:
    version = versions[index]
    day = version.day
    if version.placeholder and tree is None:
        return PLACEHOLDER, "eCFR shows its placeholder; the section is not in force yet"
    for later in derived:
        if later.start > day and reading(later.tree) == theirs:
            return EARLY, f"the derived text is in force from {later.start.isoformat()}"
    if index + 1 < len(versions) and reading(versions[index + 1].tree) == ours:
        corrected = versions[index + 1].day
        if not _named_between(naming.get(section, []), day, corrected):
            return (
                CORRECTED_LATER,
                f"eCFR's version of {corrected.isoformat()} has the derived text",
            )
    unparsed = _unparsed_on(section, day, documents, derivation)
    if unparsed:
        return UNPARSED, "unparsed instructions in " + ", ".join(unparsed)
    previous = versions[index - 1].day if index > 0 else date.min
    if not _named_between(naming.get(section, []), previous, day):
        return EDITORIAL, f"no rule names § {section} after {previous.isoformat()} and by this day"
    return MISMATCH, "unexplained"


def _named_between(
    rules: Iterable[tuple[date, date | None, str]], after: date, until: date
) -> bool:
    """A rule naming the section was published or took effect in ``(after, until]``."""
    return any(
        after < published <= until or (effective is not None and after < effective <= until)
        for published, effective, _ in rules
    )


def _unparsed_on(
    section: str, day: date, documents: Mapping[str, FrDocument], derivation: Derivation
) -> list[str]:
    found = []
    for doc in documents.values():
        if doc.kind == "proposed_rule":
            continue
        effective = derivation.effective.get(doc.doc_id, doc.effective.effective_on)
        if day not in (doc.published, effective):
            continue
        for instruction in doc.instructions:
            if instruction.outcome is not Outcome.UNPARSED:
                continue
            names = instruction.sections
            if section in names or (not names and _part(section) in _parts(doc)):
                found.append(doc.doc_id)
                break
    return sorted(found)


def _parts(doc: FrDocument) -> set[str]:
    return {s.split(".", 1)[0] for i in doc.instructions for s in i.sections} | set(doc.parts)


def summary(checks: Iterable[Check]) -> dict[str, int]:
    counts = dict.fromkeys(CLASSES, 0)
    for item in checks:
        counts[item.verdict] += 1
    return counts
