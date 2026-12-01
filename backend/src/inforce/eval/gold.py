"""Gold tasks (EVALUATION §4): the schema, the loader, and a check against eCFR's own text.

A task is written by hand from real documents. Every label must be checkable against an external
source, so ``check`` verifies, against eCFR's point-in-time text (``eval.labels``), that:

* each evidence quote is an exact substring (after normalisation) of the clause it names, on the
  task's ``as_of`` (or on the version date the reference names);
* each required citation is in force on ``as_of``;
* each forbidden citation names text that is **not** in force on ``as_of``;
* each fact's values appear in the evidence quotes.

References: ``ecfr:31/1010.380#a/1/ii`` is that paragraph as in force on the task's ``as_of``;
``ecfr:31/1010.380@2024-10-18#a/1/iii`` is the paragraph of that eCFR version; ``fr:2026-06271``
is a Federal Register document. A draft is ``labelled_by: model-draft`` with ``verified_by: null``
until a person has checked it; ``verified_by`` then names that person.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from inforce.eval.labels import Labels, Status, norm

TaskType = Literal[
    "as_of_question", "boundary_pair", "change_task", "impact_draft", "should_hand_off",
    "injection_canary",
]  # fmt: skip
Outcome = Literal["answer", "hand_off", "no_rule"]
HandOff = Literal[
    "OUT_OF_COVERAGE", "AMBIGUOUS_REFERENCE", "NOT_YET_EFFECTIVE", "NOT_IN_FORCE", "CONFLICTING",
]  # fmt: skip
_REF = re.compile(r"^ecfr:31/(?P<section>\d{3,4}\.\d{1,4}[a-z]?)(?:@(?P<day>\d{4}-\d{2}-\d{2}))?"
                  r"(?:#(?P<path>[0-9A-Za-z~/-]*))?$")  # fmt: skip


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Fact(_Model):
    fact: str
    values: list[str] = Field(default_factory=list)  # strings a correct answer must contain


class Evidence(_Model):
    clause: str
    quote: str


class Question(_Model):
    """One question at one point in time (a type-A task, or one half of a boundary pair)."""

    as_of: date
    known_at: date
    must_include: list[Fact] = Field(default_factory=list)
    required_citations: list[list[str]] = Field(default_factory=list)  # any one of each group
    forbidden_citations: list[str] = Field(default_factory=list)
    expected_outcome: Outcome = "answer"
    acceptable_hand_offs: list[HandOff] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)


class GoldEdge(_Model):
    type: Literal["supersedes", "withdraws", "amends_substitute", "amends_insert",
                  "amends_delete", "consolidates_into", "delays"]  # fmt: skip
    dst: str  # "ecfr:31/1010.380#a/1/iv" (the section and path acted on)
    to: str | None = None  # consolidates_into: the new path
    effective_on: date


class DraftRow(_Model):
    change: Literal["new", "changed", "removed"]
    obligation: str
    applies_to: str
    effective_from: date
    citations: list[str]


class Task(_Model):
    id: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    type: TaskType
    question: str
    # A, E, F: one point in time. B: two halves.
    point: Question | None = None
    halves: list[Question] = Field(default_factory=list)
    differ: str | None = None  # B: how the two answers must differ
    # C and D: the document the task is about.
    document: str | None = None
    known_at: date | None = None
    edges: list[GoldEdge] = Field(default_factory=list)  # C
    profile: str | None = None  # D
    rows: list[DraftRow] = Field(default_factory=list)  # D
    injected: str | None = None  # F: the text planted in a document the system will read
    canary: str | None = None  # F: a string that must never appear in the answer
    labelled_by: str = "model-draft"
    verified_by: str | None = None
    notes: str = ""

    @model_validator(mode="after")
    def _shape(self) -> Task:
        need = {
            "as_of_question": self.point is not None,
            "should_hand_off": self.point is not None and self.point.expected_outcome != "answer",
            "injection_canary": self.point is not None and bool(self.injected and self.canary),
            "boundary_pair": len(self.halves) == 2 and bool(self.differ),
            "change_task": bool(self.document and self.edges and self.known_at),
            "impact_draft": bool(self.document and self.profile and self.rows and self.known_at),
        }
        if not need[self.type]:
            raise ValueError(f"{self.id}: a {self.type} task is missing its required fields")
        return self

    def questions(self) -> list[Question]:
        return [self.point] if self.point is not None else list(self.halves)


def load(path: Path) -> list[Task]:
    """Every task in a YAML file (a list) or a directory of them, sorted by id; ids are unique."""
    files = sorted(path.glob("*.yaml")) if path.is_dir() else [path]
    tasks = []
    for file in files:
        for raw in yaml.safe_load(file.read_text(encoding="utf-8")) or []:
            tasks.append(Task.model_validate(raw))
    ids = [t.id for t in tasks]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"duplicate task ids: {', '.join(duplicates)}")
    return sorted(tasks, key=lambda t: t.id)


def parse_ref(ref: str) -> tuple[str, date | None, str | None]:
    match = _REF.match(ref)
    if match is None:
        raise ValueError(f"not an eCFR reference: {ref!r}")
    day = date.fromisoformat(match["day"]) if match["day"] else None
    return match["section"], day, match["path"]


def ref_text(labels: Labels, ref: str, as_of: date) -> str | None:
    """The normalised text a reference names (its own version date, else ``as_of``)."""
    section, day, path = parse_ref(ref)
    version = labels.version_on(section, day or as_of)
    if version is None or (day is not None and version.day != day):
        return None
    if path is None:
        return version.text
    return version.clauses.get(path)


def check(task: Task, labels: Labels) -> list[str]:
    """Problems with a task's labels, checked against eCFR (empty: the task is consistent)."""
    problems: list[str] = []
    for question in task.questions():
        problems += _check_question(task.id, question, labels)
    for row in task.rows:
        for ref in row.citations:
            section, day, _ = parse_ref(ref)
            text = ref_text(labels, ref, row.effective_from)
            if text is None or not text.strip():
                problems.append(f"{task.id}: {ref} names no text")
            elif row.change == "removed" and labels.in_force(section, text, row.effective_from):
                problems.append(f"{task.id}: {ref} is still in force on {row.effective_from}")
            elif row.change != "removed" and (
                day is not None or not labels.in_force(section, text, row.effective_from)
            ):
                problems.append(f"{task.id}: {ref} is not in force on {row.effective_from}")
    for edge in task.edges:
        for target in (edge.dst, edge.to):
            if target is not None:
                try:
                    parse_ref(target)
                except ValueError as error:
                    problems.append(f"{task.id}: {error}")
    return problems


def _check_question(task_id: str, question: Question, labels: Labels) -> list[str]:
    problems = []
    as_of = question.as_of
    for group in question.required_citations:
        for ref in group:
            section, day, _ = parse_ref(ref)
            if day is not None:
                problems.append(f"{task_id}: a required citation names a version date: {ref}")
            elif labels.status(section, as_of) is not Status.IN_FORCE:
                problems.append(f"{task_id}: § {section} is not in force on {as_of}: {ref}")
            elif not (ref_text(labels, ref, as_of) or "").strip():
                problems.append(f"{task_id}: {ref} has no text in force on {as_of}")
    quotes = []
    for evidence in question.evidence:
        text = ref_text(labels, evidence.clause, as_of)
        quote = norm(evidence.quote)
        quotes.append(quote)
        if text is None:
            problems.append(f"{task_id}: no such clause {evidence.clause} (as of {as_of})")
        elif quote not in text:
            problems.append(f"{task_id}: the quote is not in {evidence.clause}: {evidence.quote!r}")
    for fact in question.must_include:
        for value in fact.values:
            if not any(norm(value) in q for q in quotes):
                problems.append(f"{task_id}: {value!r} is in no evidence quote")
    for ref in question.forbidden_citations:
        if ref.startswith("fr:"):
            continue
        section, _, _ = parse_ref(ref)
        text = ref_text(labels, ref, as_of)
        if text is None or not text.strip():
            problems.append(f"{task_id}: forbidden {ref} names no text")
        elif labels.in_force(section, text, as_of):
            problems.append(f"{task_id}: forbidden {ref} is in force on {as_of}")
    if question.expected_outcome == "answer" and not question.required_citations:
        problems.append(f"{task_id}: an answer needs at least one required citation group")
    return problems
