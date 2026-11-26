"""Effective dates from real DATES statements (2026-11 corpus)."""

from __future__ import annotations

from datetime import date

import pytest

from inforce.domain.model import EffectiveBasis
from inforce.graph.dates import delays, effective_date, stated_effective_date

PUB = date(2024, 10, 18)


@pytest.mark.parametrize(
    ("statement", "expected", "flags"),
    [
        ("This rule is effective January 1, 2024.", date(2024, 1, 1), ()),
        ("Effective date: These rules are effective January 1, 2024.", date(2024, 1, 1), ()),
        (
            "Effective Date: August 1, 2016. Comment date: Written comments on this Interim Final "
            "Rulemaking must be submitted on or before August 1, 2016.",
            date(2016, 8, 1),
            (),
        ),
        ("Effective November 4, 2016.", date(2016, 11, 4), ()),
        (
            "Effective date: This action takes effect March 7, 2026. Compliance date: The "
            "compliance date for persons ... is April 6, 2026.",
            date(2026, 3, 7),
            (),
        ),
        ("Effective date: This action is effective on August 11, 2026.", date(2026, 8, 11), ()),
        (
            "Effective October 1, 2019, and applicable beginning March 19, 2018.",
            date(2019, 10, 1),
            (),
        ),
        # The applicability (compliance) date is not the effective date.
        (
            "The final rules are effective July 11, 2016. Applicability Date: Covered financial "
            "institutions must comply with these rules by May 11, 2018.",
            date(2016, 7, 11),
            (),
        ),
        ("This rule is October 18, 2024.", date(2024, 10, 18), ("statement_lacks_effective",)),
        ("December 1, 2016.", date(2016, 12, 1), ("bare_date",)),
        ("The finding is withdrawn as of March 17, 2016.", date(2016, 3, 17), ("as_of",)),
        (
            "This action is effective [21 DAYS AFTER PUBLICATION IN THE FEDERAL REGISTER].",
            date(2024, 11, 8),
            ("computed_days_after",),
        ),
        (
            "Applicability Date: This conditional exception is applicable beginning "
            "October 7, 2016.",
            None,
            (),
        ),
        ("", None, ()),
    ],
)
def test_stated_effective_date(
    statement: str, expected: date | None, flags: tuple[str, ...]
) -> None:
    assert stated_effective_date(statement, PUB) == (expected, flags)


def test_a_delay_sentence_does_not_give_the_documents_own_date() -> None:
    statement = (
        "As of December 31, 2025, the effective date of the rule published September 4, 2024, at "
        "89 FR 72156 is delayed until January 1, 2028. This rule is effective January 1, 2028."
    )
    assert stated_effective_date(statement, date(2026, 1, 2)) == (date(2028, 1, 1), ())
    (delay,) = delays(statement)
    assert (delay.targets, delay.until) == (("89 FR 72156",), date(2028, 1, 1))


def test_a_delay_names_only_the_documents_it_delays() -> None:
    statement = (
        "The effective date of the orders issued June 30, 2025, at 90 FR 27764, 90 FR 27770, and "
        "90 FR 27777, and extended in the order issued July 11, 2025, at 90 FR 30826, is extended "
        "to October 20, 2025."
    )
    (delay,) = delays(statement)
    assert delay.targets == ("90 FR 27764", "90 FR 27770", "90 FR 27777")
    assert delay.until == date(2025, 10, 20)
    assert delays("This rule is effective January 1, 2024.") == []


def test_basis_and_review_flags() -> None:
    stated = effective_date(
        kind="rule",
        statement="Effective January 19, 2023.",
        api_effective_on=date(2023, 1, 19),
        published=date(2023, 1, 19),
    )
    assert (stated.effective_on, stated.basis, stated.needs_review) == (
        date(2023, 1, 19),
        EffectiveBasis.STATED,
        False,
    )
    disagree = effective_date(
        kind="rule",
        statement="Effective January 19, 2023.",
        api_effective_on=date(2023, 2, 1),
        published=date(2023, 1, 19),
    )
    assert disagree.effective_on == date(2023, 1, 19)  # the document's own words win
    assert disagree.flags == ("api_disagrees",)
    assert disagree.needs_review
    api_only = effective_date(
        kind="correction",
        statement="",
        api_effective_on=date(1998, 8, 1),
        published=date(1998, 7, 1),
    )
    assert (api_only.effective_on, api_only.basis) == (
        date(1998, 8, 1),
        EffectiveBasis.FR_EFFECTIVE_ON,
    )
    nothing = effective_date(
        kind="correction", statement=None, api_effective_on=None, published=date(2021, 2, 2)
    )
    assert (nothing.effective_on, nothing.basis) == (date(2021, 2, 2), EffectiveBasis.DEFAULTED)
    assert nothing.needs_review
    immediate = effective_date(
        kind="rule",
        statement="This rule is effective upon publication.",
        api_effective_on=None,
        published=date(2020, 5, 5),
    )
    assert (immediate.effective_on, immediate.basis) == (date(2020, 5, 5), EffectiveBasis.IMMEDIATE)


def test_proposed_rules_never_take_effect() -> None:
    proposed = effective_date(
        kind="proposed_rule",
        statement="Effective January 1, 2024.",
        api_effective_on=date(2024, 1, 1),
        published=date(2023, 6, 1),
    )
    assert (proposed.effective_on, proposed.basis) == (None, None)
