"""The gold task schema, the committed gold set, and the check against eCFR labels."""

from __future__ import annotations

from collections import Counter
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from inforce.eval.gold import Task, check, load
from inforce.eval.labels import Labels, LabelVersion, norm

GOLD = Path(__file__).resolve().parents[3] / "eval" / "gold"


def test_the_committed_gold_set_has_the_planned_shape() -> None:
    """EVALUATION §4: 35 + 15 pairs + 12 + 8 + 10 + 5 = 100 tasks, all drafts for review."""
    tasks = load(GOLD)
    kinds = Counter(t.type for t in tasks)
    assert kinds == {
        "as_of_question": 35, "boundary_pair": 15, "change_task": 12, "impact_draft": 8,
        "should_hand_off": 10, "injection_canary": 5,
    }  # fmt: skip
    assert sum(2 if t.type == "boundary_pair" else 1 for t in tasks) == 100
    for task in tasks:
        assert task.labelled_by == "model-draft"
        assert task.verified_by is None  # until a person's second pass
        for question in task.questions():
            assert question.known_at >= question.as_of or task.type == "should_hand_off"


def labels() -> Labels:
    built = Labels()
    built.add(LabelVersion("1099.1", date(2020, 1, 1), False, False,
                           {"a": norm("Old rule — files within 15 days.")},
                           norm("(a) Old rule — files within 15 days.")))  # fmt: skip
    built.add(LabelVersion("1099.1", date(2022, 1, 1), False, False,
                           {"a": norm("New rule - files within 30 days.")},
                           norm("(a) New rule - files within 30 days.")))  # fmt: skip
    return built


def task(**point: object) -> Task:
    base: dict[str, object] = {
        "as_of": "2023-01-02", "known_at": "2023-01-02",
        "must_include": [{"fact": "30 days", "values": ["within 30 days"]}],
        "required_citations": [["ecfr:31/1099.1#a"]],
        "evidence": [{"clause": "ecfr:31/1099.1#a", "quote": "files within 30 days"}],
    }  # fmt: skip
    base.update(point)
    return Task.model_validate({"id": "t-1", "type": "as_of_question", "question": "q",
                                "point": base})  # fmt: skip


def test_a_consistent_task_has_no_problems() -> None:
    assert check(task(), labels()) == []
    # Dash style is normalised: eCFR changed it in 2018 (SOURCES §2.5).
    dashes = [{"clause": "ecfr:31/1099.1#a", "quote": "New rule — files within 30 days"}]
    assert check(task(evidence=dashes), labels()) == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"evidence": [{"clause": "ecfr:31/1099.1#a", "quote": "within 45 days"}]}, "not in"),
        ({"must_include": [{"fact": "x", "values": ["90 days"]}]}, "in no evidence quote"),
        ({"forbidden_citations": ["ecfr:31/1099.1@2022-01-01#a"]}, "is in force"),
        ({"required_citations": [["ecfr:31/1099.9#a"]]}, "not in force"),
        ({"as_of": "2019-06-01", "known_at": "2019-06-01"}, "not in force"),
        ({"required_citations": [["ecfr:31/1099.1@2022-01-01#a"]]}, "names a version date"),
    ],
)
def test_inconsistent_labels_are_reported(change: dict[str, object], problem: str) -> None:
    assert any(problem in p for p in check(task(**change), labels()))


def test_a_forbidden_older_version_passes_when_it_is_not_in_force() -> None:
    assert check(task(forbidden_citations=["ecfr:31/1099.1@2020-01-01#a"]), labels()) == []


def test_task_shapes_are_enforced() -> None:
    with pytest.raises(ValidationError, match="missing its required fields"):
        Task.model_validate({"id": "x", "type": "boundary_pair", "question": "q"})
    with pytest.raises(ValidationError):
        Task.model_validate({"id": "Bad Id", "type": "as_of_question", "question": "q"})


def test_duplicate_ids_are_refused(tmp_path: Path) -> None:
    entry = ("- id: same\n  type: change_task\n  question: q\n  document: fr:1\n"
             "  known_at: 2020-01-01\n  edges: [{type: withdraws, dst: 'ecfr:31/1099.1', "
             "effective_on: 2020-01-01}]\n")  # fmt: skip
    (tmp_path / "a.yaml").write_text(entry, encoding="utf-8")
    (tmp_path / "b.yaml").write_text(entry, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate task ids: same"):
        load(tmp_path)
