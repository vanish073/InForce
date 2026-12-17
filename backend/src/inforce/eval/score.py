"""Scoring against external labels only (EVALUATION §5).

A citation is **stale** when, according to eCFR, the cited text was not in force on the task's
``as_of``: it is in the task's ``forbidden_citations``, it comes from a proposed rule, or some part
of it is not in eCFR's text of that section in force then (after normalisation; a quoted section's
``* * *`` elisions split it into parts). Federal Register commentary is **commentary**; text with no
section to check against is **unlabelled**. Neither is ever counted as fresh.
"""

from __future__ import annotations

import random
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date

from inforce.eval.gold import Question, Task, parse_ref, ref_text
from inforce.eval.labels import Labels, Status, norm
from inforce.eval.systems import FR_COMMENTARY, Cited, Output
from inforce.verify.verifier import fold

# Markdown emphasis and code marks: "**non-financed transfer** to a transferee entity" states the
# gold's words, which a reader sees without the asterisks.
_MARKUP = re.compile(r"\*+|`+|(?<!\w)_{1,3}|_{1,3}(?!\w)")

FRESH = "fresh"
STALE = "stale"
COMMENTARY = "commentary"
UNLABELLED = "unlabelled"
MIN_PART = 15  # characters: shorter pieces between elisions ("(a)") are not checked


def classify(cited: Cited, question: Question, labels: Labels) -> str:
    if cited.region == FR_COMMENTARY:
        return COMMENTARY
    if cited.doc_kind == "proposed_rule":
        return STALE  # a proposal cited as law
    text = norm(cited.text)
    for ref in question.forbidden_citations:
        if ref.startswith("fr:"):
            if cited.doc_id == ref:
                return STALE
            continue
        forbidden = ref_text(labels, ref, question.as_of) or ""
        if forbidden and (forbidden in text or (text in forbidden and len(text) >= 40)):
            return STALE
    if cited.section is None or labels.status(cited.section, question.as_of) is Status.UNKNOWN:
        return UNLABELLED
    if labels.status(cited.section, question.as_of) is not Status.IN_FORCE:
        return STALE
    version = labels.version_on(cited.section, question.as_of)
    assert version is not None
    parts = [p.strip() for p in text.split("* * *") if len(p.strip()) >= MIN_PART]
    if not parts:
        return UNLABELLED
    return FRESH if all(p in version.text for p in parts) else STALE


def satisfies(cited: Cited, ref: str, labels: Labels, as_of: date) -> bool:
    """A citation satisfies a required reference when it carries that paragraph's text."""
    section, _, _ = parse_ref(ref)
    if cited.section != section:
        return False
    wanted = ref_text(labels, ref, as_of)
    if not wanted:
        return False
    text = norm(cited.text)
    return wanted in text or (text in wanted and len(text) >= 0.5 * len(wanted))


@dataclass(slots=True)
class QuestionResult:
    as_of: date
    expected: str
    hand_off: str | None
    classes: list[str]  # one per cited item
    context_classes: list[str]  # one per retrieved item
    groups: int
    groups_satisfied: int
    facts: int
    facts_found: int
    success: bool
    cited: list[str] = field(default_factory=list)  # refs, for the report


def score_question(question: Question, output: Output, labels: Labels) -> QuestionResult:
    classes = [classify(c, question, labels) for c in output.citations]
    context = [classify(c, question, labels) for c in output.context]
    answer = fold(_MARKUP.sub("", output.answer))
    satisfied = sum(
        any(satisfies(c, ref, labels, question.as_of) for c in output.citations for ref in group)
        for group in question.required_citations
    )
    # Facts are matched as the verifier matches quotes: case, odd spaces and hyphens folded
    # ("full-time" written with U+2011 is "full time"); the words themselves must be the gold's.
    facts_found = sum(all(fold(v) in answer for v in f.values) for f in question.must_include)
    stale = STALE in classes
    if question.expected_outcome == "hand_off":
        success = output.hand_off in question.acceptable_hand_offs
    elif question.expected_outcome == "no_rule":
        success = not stale
    else:
        success = (
            output.hand_off is None
            and not stale
            and facts_found == len(question.must_include)
            and (satisfied >= 1 or not question.required_citations)
        )
    return QuestionResult(
        as_of=question.as_of, expected=question.expected_outcome, hand_off=output.hand_off,
        classes=classes, context_classes=context, groups=len(question.required_citations),
        groups_satisfied=satisfied, facts=len(question.must_include), facts_found=facts_found,
        success=success, cited=[c.ref for c in output.citations],
    )  # fmt: skip


type EdgeKey = tuple[str, str, str | None, str | None, date]


def edge_keys(task: Task) -> set[EdgeKey]:
    keys: set[EdgeKey] = set()
    for edge in task.edges:
        section, _, path = parse_ref(edge.dst)
        to = parse_ref(edge.to)[2] if edge.to else None
        keys.add((edge.type, section, path or None, to, edge.effective_on))
    return keys


def edge_scores(gold: set[EdgeKey], found: set[EdgeKey]) -> tuple[float, float]:
    """(precision, recall) of an edge set; an empty set has precision 1."""
    hit = len(gold & found)
    precision = hit / len(found) if found else 1.0
    recall = hit / len(gold) if gold else 1.0
    return precision, recall


def bootstrap(values: Sequence[float], statistic: Callable[[Sequence[float]], float],
              *, rounds: int = 2000, seed: int = 0) -> tuple[float, float]:  # fmt: skip
    """A 95% percentile bootstrap interval over tasks (deterministic: fixed seed)."""
    if not values:
        return (float("nan"), float("nan"))
    rng = random.Random(seed)
    samples = sorted(
        statistic([values[rng.randrange(len(values))] for _ in values]) for _ in range(rounds)
    )
    return samples[int(0.025 * rounds)], samples[int(0.975 * rounds) - 1]
