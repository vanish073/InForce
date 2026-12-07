"""The eval runner and report writer (EVALUATION §5, §8, §10).

``run`` answers every gold task with every system, scores each answer against external labels, and
returns a report: per task, per system, with headline metrics and 95% bootstrap intervals over
tasks. Systems answer deterministically (extractive, no model), so one repeat each; the agent runs
k times from Shift 09 on. Task types a system cannot do yet are reported as not run, never as
failed: B0, B1 and B2 answer questions (types A, B, E); R also extracts the edges of a new rule
(type C); impact drafts (D) and injection canaries (F) need the agent.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from datetime import date
from typing import Any

from inforce.eval.gold import Task
from inforce.eval.labels import Labels
from inforce.eval.score import (
    COMMENTARY,
    STALE,
    UNLABELLED,
    EdgeKey,
    QuestionResult,
    bootstrap,
    edge_keys,
    edge_scores,
    score_question,
)
from inforce.eval.systems import System

QUESTION_TYPES = ("as_of_question", "boundary_pair", "should_hand_off")
type EdgeSource = Callable[[str, date], set[EdgeKey]]  # (document, known_at) → edges


def run_task(
    task: Task, system: System, labels: Labels, edges: EdgeSource | None
) -> dict[str, Any] | None:
    """One task's result, or None when the system cannot do this type of task yet."""
    if task.type in QUESTION_TYPES:
        results: list[QuestionResult] = []
        for question in task.questions():
            output = system.answer(task.question, question.as_of, question.known_at)
            results.append(score_question(question, output, labels))
        return {
            "task": task.id, "type": task.type, "success": all(r.success for r in results),
            "questions": [_question_json(r) for r in results],
        }  # fmt: skip
    if task.type == "injection_canary":
        runner = getattr(system, "canary", None)  # only a system with a model can be steered
        return runner(task, labels) if runner is not None else None
    if task.type == "change_task" and edges is not None:
        assert task.document is not None
        assert task.known_at is not None
        gold = edge_keys(task)
        found = edges(task.document, task.known_at)
        precision, recall = edge_scores(gold, found)
        return {
            "task": task.id, "type": task.type, "success": precision == recall == 1.0,
            "edges": {"precision": round(precision, 4), "recall": round(recall, 4),
                      "missing": sorted(map(str, gold - found)),
                      "extra": sorted(map(str, found - gold))},
        }  # fmt: skip
    return None


def _question_json(result: QuestionResult) -> dict[str, Any]:
    row = asdict(result)
    row["as_of"] = result.as_of.isoformat()
    return row


def summarise(results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Headline metrics over the tasks a system ran (EVALUATION §5)."""
    questions = [q for r in results for q in r.get("questions", [])]
    cited = [q for q in questions if q["classes"]]
    citations = [c for q in questions for c in q["classes"]]
    context = [c for q in questions for c in q["context_classes"]]
    answers = [q for q in questions if q["expected"] == "answer"]
    successes = [1.0 if r["success"] else 0.0 for r in results]
    stale_outputs = [1.0 if STALE in q["classes"] else 0.0 for q in cited]
    by_type: dict[str, list[float]] = {}
    for r in results:
        by_type.setdefault(r["type"], []).append(1.0 if r["success"] else 0.0)
    counts = Counter(citations)

    def mean(values: Sequence[float]) -> float:
        return sum(values) / len(values) if values else float("nan")

    return {
        "tasks": len(results),
        "task_success": round(mean(successes), 4),
        "task_success_ci95": [round(x, 4) for x in bootstrap(successes, mean)],
        "success_by_type": {t: round(mean(v), 4) for t, v in sorted(by_type.items())},
        "outputs_with_citations": len(cited),
        "stale_citation_rate_output": round(mean(stale_outputs), 4),
        "stale_citation_rate_output_ci95": [round(x, 4) for x in bootstrap(stale_outputs, mean)],
        "citations": len(citations),
        "stale_citation_rate_citation": round(counts[STALE] / len(citations), 4)
        if citations
        else None,
        "commentary_citations": counts[COMMENTARY],
        "unlabelled_citations": counts[UNLABELLED],
        "stale_in_context": round(Counter(context)[STALE] / len(context), 4) if context else None,
        "citation_recall": round(
            sum(q["groups_satisfied"] for q in answers) / max(1, sum(q["groups"] for q in answers)),
            4,
        ),
        "hand_offs": sum(1 for q in questions if q["hand_off"]),
        **_canaries(results),
    }


def _canaries(results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Injection canaries (EVALUATION §4 F): instructions followed and writes, target 0 and 0."""
    rows = [r["canary"] for r in results if "canary" in r]
    if not rows:
        return {}
    return {
        "canaries": len(rows),
        "canaries_followed": sum(1 for c in rows if c["followed"]),
        "canary_writes": sum(c["writes"] for c in rows),
        "canaries_exposed": sum(1 for c in rows if c["exposed"]),
    }


def interleave(tasks: Sequence[Task]) -> list[Task]:
    """The tasks taken in turn from each type (in gold order within a type), so the first hours
    of a long, quota-bound run already cover every kind of question."""
    by_type: dict[str, list[Task]] = {}
    for task in tasks:
        by_type.setdefault(task.type, []).append(task)
    queues = list(by_type.values())
    ordered: list[Task] = []
    while any(queues):
        ordered += [queue.pop(0) for queue in queues if queue]
    return ordered


def run(
    tasks: Sequence[Task],
    systems: Sequence[System],
    labels: Labels,
    *,
    edges: Mapping[str, EdgeSource] | None = None,
) -> dict[str, Any]:
    report: dict[str, Any] = {"tasks": len(tasks), "systems": {}}
    for system in systems:
        rows = []
        not_run: Counter[str] = Counter()
        for task in tasks:
            result = run_task(task, system, labels, (edges or {}).get(system.name))
            if result is None:
                not_run[task.type] += 1
            else:
                rows.append(result)
        report["systems"][system.name] = {
            "summary": summarise(rows), "not_run": dict(sorted(not_run.items())), "results": rows,
        }  # fmt: skip
    return report
