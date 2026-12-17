"""Scoring against external labels: citation classes, success rules, edge sets, intervals."""

from __future__ import annotations

from datetime import date

import pytest

from inforce.eval.gold import Question
from inforce.eval.labels import Labels, LabelVersion, norm
from inforce.eval.score import (
    COMMENTARY,
    FRESH,
    STALE,
    UNLABELLED,
    EdgeKey,
    bootstrap,
    classify,
    edge_scores,
    satisfies,
    score_question,
)
from inforce.eval.systems import FR_COMMENTARY, FR_REGTEXT, REGULATION, Cited, Output


def labels() -> Labels:
    built = Labels()
    built.add(LabelVersion("1099.1", date(2020, 1, 1), False, False,
                           {"a": norm("Banks file within 15 days."), "b": norm("Keep records.")},
                           norm("(a) Banks file within 15 days. (b) Keep records.")))  # fmt: skip
    built.add(LabelVersion("1099.1", date(2022, 1, 1), False, False,
                           {"a": norm("Banks file within 30 days."), "b": norm("Keep records.")},
                           norm("(a) Banks file within 30 days. (b) Keep records.")))  # fmt: skip
    built.add(LabelVersion("1099.2", date(2021, 6, 1), True, False, {}, norm("1099.2 xxx")))
    return built


QUESTION = Question(
    as_of=date(2023, 1, 2), known_at=date(2023, 1, 2),
    must_include=[{"fact": "30 days", "values": ["within 30 days"]}],  # type: ignore[list-item]
    required_citations=[["ecfr:31/1099.1#a"]],
    forbidden_citations=["ecfr:31/1099.1@2020-01-01#a", "fr:proposed-1"],
)  # fmt: skip


def cite(text: str, *, section: str | None = "1099.1", region: str = REGULATION,
         kind: str = "section", doc: str = "ecfr:31/1099.1@2022-01-01") -> Cited:  # fmt: skip
    return Cited("ref", text, doc, kind, section, region)


@pytest.mark.parametrize(
    ("cited", "expected"),
    [
        (cite("Banks file within 30 days."), FRESH),
        (cite("(a) Banks file within 30 days. (b) Keep records."), FRESH),  # a whole chunk
        (cite("Banks file within 15 days."), STALE),  # the superseded text (also forbidden)
        (cite("(a) * * * (b) Keep records. * * *", region=FR_REGTEXT, kind="rule"), FRESH),
        (cite("Banks file within 30 days.", kind="proposed_rule", region=FR_REGTEXT), STALE),
        (cite("Why we proposed this change.", region=FR_COMMENTARY, kind="rule"), COMMENTARY),
        (cite("Some text of a section outside the corpus.", section="9999.1"), UNLABELLED),
        (cite("Something.", section=None), UNLABELLED),
        (cite("1099.2 xxx placeholder text here", section="1099.2"), STALE),  # not yet in force
    ],
)
def test_classify(cited: Cited, expected: str) -> None:
    assert classify(cited, QUESTION, labels()) == expected


def test_a_forbidden_document_is_stale_whatever_it_says() -> None:
    assert classify(cite("Keep records.", doc="fr:proposed-1", kind="rule"), QUESTION,
                    labels()) == STALE  # fmt: skip


def test_satisfies_needs_the_paragraphs_text() -> None:
    on = date(2023, 1, 2)
    assert satisfies(cite("(a) Banks file within 30 days. (b) Keep records."), "ecfr:31/1099.1#a",
                     labels(), on)  # fmt: skip
    assert not satisfies(cite("Keep records."), "ecfr:31/1099.1#a", labels(), on)
    assert not satisfies(cite("Banks file within 30 days.", section="1099.2"), "ecfr:31/1099.1#a",
                         labels(), on)  # fmt: skip


def test_an_answer_succeeds_with_facts_a_required_citation_and_nothing_stale() -> None:
    good = Output([cite("Banks file within 30 days.")], [cite("Banks file within 30 days.")])
    assert score_question(QUESTION, good, labels()).success
    stale = Output([cite("Banks file within 30 days."), cite("Banks file within 15 days.")], [])
    result = score_question(QUESTION, stale, labels())
    assert not result.success
    assert result.classes == [FRESH, STALE]
    no_fact = Output([cite("Keep records.")], [])
    assert not score_question(QUESTION, no_fact, labels()).success
    handed_off = Output([], [], hand_off="OUT_OF_COVERAGE")
    assert not score_question(QUESTION, handed_off, labels()).success


def test_facts_match_across_case_odd_spaces_and_hyphens_but_not_other_words() -> None:
    for answer in ("banks file WITHIN 30\u202fDAYS.", "Banks file within\u00a030 days."):
        assert score_question(QUESTION, Output([cite(answer)], []), labels()).facts_found == 1
    paraphrase = Output([cite("Banks file in 30 days.")], [])
    assert score_question(QUESTION, paraphrase, labels()).facts_found == 0
    # Markdown emphasis is formatting, not words.
    for answer in ("Banks file **within 30 days**.", "Banks file *within* `30` __days__."):
        assert score_question(QUESTION, Output([cite(answer)], []), labels()).facts_found == 1


def test_hand_off_and_no_rule_questions() -> None:
    hand_off = QUESTION.model_copy(update={
        "expected_outcome": "hand_off", "acceptable_hand_offs": ["NOT_IN_FORCE"],
    })  # fmt: skip
    assert score_question(hand_off, Output([], [], hand_off="NOT_IN_FORCE"), labels()).success
    assert not score_question(hand_off, Output([], [], hand_off="CONFLICTING"), labels()).success
    no_rule = QUESTION.model_copy(update={"expected_outcome": "no_rule"})
    assert score_question(no_rule, Output([cite("Keep records.")], []), labels()).success
    assert not score_question(no_rule, Output([cite("Banks file within 15 days.")], []),
                              labels()).success  # fmt: skip


def test_edge_scores_and_bootstrap() -> None:
    gold: set[EdgeKey] = {("withdraws", "1099.1", None, None, date(2020, 1, 1))}
    assert edge_scores(gold, gold) == (1.0, 1.0)
    assert edge_scores(gold, set()) == (1.0, 0.0)
    extra: set[EdgeKey] = gold | {("supersedes", "1099.2", None, None, date(2020, 1, 1))}
    assert edge_scores(gold, extra) == (0.5, 1.0)
    values = [1.0, 0.0, 1.0, 1.0]
    low, high = bootstrap(values, lambda v: sum(v) / len(v))
    assert 0.0 <= low <= 0.75 <= high <= 1.0
    assert bootstrap(values, lambda v: sum(v) / len(v)) == (low, high)  # deterministic
