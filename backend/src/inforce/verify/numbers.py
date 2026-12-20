"""Gate B's vocabulary (DESIGN §13): the amounts, percentages, periods and dates in a sentence,
in one normal form, so "$10,000" matches "10,000 dollars" and "fifteen (15) days" matches
"15 days", while "$10,000" never matches "$1,000".

A **quantity** is a value with its unit: ``("usd", "10000")``, ``("percent", "25")``,
``("days", "15")``, ``("date", "2025-01-01")``. Bare numbers without a unit (paragraph numbers,
section numbers, citations) are not quantities: they are references, which Gate A checks.
"""

from __future__ import annotations

import re
from datetime import date

from inforce.domain.ids import normalize_text

WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
    "thirty": 30, "forty": 40, "forty-five": 45, "fifty": 50, "sixty": 60, "ninety": 90,
    "hundred": 100,
}  # fmt: skip
MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"], start=1)}  # fmt: skip
PERIODS = {
    "day": "days", "days": "days", "calendar day": "days", "calendar days": "days",
    "business day": "business_days", "business days": "business_days",
    "week": "weeks", "weeks": "weeks", "month": "months", "months": "months",
    "year": "years", "years": "years",
}  # fmt: skip

_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_WORD = "|".join(sorted((re.escape(w) for w in WORDS), key=len, reverse=True))
_COUNT = rf"(?:{_NUMBER}|{_WORD})(?:\s*\(\s*{_NUMBER}\s*\))?"
_MONEY = re.compile(rf"\$\s?({_NUMBER})(?:\s*(million|billion|thousand))?", re.I)
_PERCENT = re.compile(rf"({_COUNT})\s*(?:percent|per\s+cent|%)", re.I)
_PERIOD = re.compile(
    rf"\b({_COUNT})[\s-]+(calendar\s+days?|business\s+days?|days?|weeks?|months?|years?)\b", re.I
)
# "January 24, 2022", "2022-01-24", and "1/24/2022" (month first, as the § 1010.821 penalty
# tables head their columns: "penalties assessed on or after 1/24/2022").
_DATE = re.compile(
    rf"\b({'|'.join(MONTHS)})\s+(\d{{1,2}}),?\s+(\d{{4}})\b|\b(\d{{4}})-(\d{{2}})-(\d{{2}})\b"
    r"|(?<![\d/])(\d{1,2})/(\d{1,2})/(\d{4})\b",
    re.I,
)
_SCALE = {"thousand": 1_000, "million": 1_000_000, "billion": 1_000_000_000}

type Quantity = tuple[str, str]


def _clean(text: str) -> str:
    return normalize_text(text).replace("\u2011", "-").replace("\u2010", "-")


def _count(token: str) -> str:
    """A count as digits: "15", "fifteen", "fifteen (15)" and "1,000" → "15" / "1000"."""
    token = token.strip().lower()
    inner = re.search(r"\(\s*([\d,.]+)\s*\)", token)
    if inner:
        token = inner.group(1)
    if token in WORDS:
        return str(WORDS[token])
    value = token.replace(",", "")
    return value[:-2] if value.endswith(".0") else value


def quantities(text: str) -> set[Quantity]:
    """Every amount, percentage, period and date in ``text``, normalised."""
    text = _clean(text)
    found: set[Quantity] = set()
    for match in _MONEY.finditer(text):
        value = float(match.group(1).replace(",", ""))
        if match.group(2):
            value *= _SCALE[match.group(2).lower()]
        found.add(("usd", f"{value:.2f}".rstrip("0").rstrip(".")))
    for match in _PERCENT.finditer(text):
        found.add(("percent", _count(match.group(1))))
    for match in _PERIOD.finditer(text):
        unit = PERIODS[re.sub(r"\s+", " ", match.group(2).lower())]
        found.add((unit, _count(match.group(1))))
    for match in _DATE.finditer(text):
        try:
            if match.group(1):
                day = date(int(match.group(3)), MONTHS[match.group(1).lower()], int(match.group(2)))
            elif match.group(4):
                day = date(int(match.group(4)), int(match.group(5)), int(match.group(6)))
            else:
                day = date(int(match.group(9)), int(match.group(7)), int(match.group(8)))
        except ValueError:
            continue  # "February 30": not a date
        found.add(("date", day.isoformat()))
    return found


_GROUPED = re.compile(r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?![\d,])")


def missing(claim: str, sources: list[str]) -> list[Quantity]:
    """The claim's quantities that no source states (Gate B's failures), sorted.

    A dollar amount also counts as stated when a source has the same number with thousands
    separators and no "$": tables print amounts that way (the § 1010.821 penalty table:
    "5,000 9,250"). The separators are required, so a section number never matches."""
    stated: set[Quantity] = set()
    for source in sources:
        stated |= quantities(source)
        for match in _GROUPED.finditer(_clean(source)):
            stated.add(("usd", match.group().replace(",", "")))
    return sorted(quantities(claim) - stated)
