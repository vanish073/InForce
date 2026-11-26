"""Paragraph designations in amendatory instructions and citations: "(a)(1)(i) and (ii)" → paths.

A designation is a run of labels, ``(b)(1)(i)(D)``, and its path joins them: ``b/1/i/D`` (the same
paths the clause parser gives, DESIGN §7.2 rule 6). Instructions list and range them:

* ``(a)(1)(i) and (ii)``: a later item may be **partial**; it replaces the deepest components of the
  item before it whose CFR level its first label can be (``(ii)`` is roman, so it replaces the
  ``(i)``: ``a/1/ii``). ``(h) and (i)`` stays at the letter level: ``i``.
* ``(b)(1)(i)(D) through (F)`` and ``(a)(1)(i)-(ii)``: ranges over one level, expanded label by
  label in that level's numbering (letters a..z, aa..zz; numbers; roman numerals; capitals).

CFR levels, from the top: lowercase letter, number, lowercase roman, capital letter, italic number,
italic roman. In instruction text the italics are lost, so a label's level is read from its
position and its style.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from inforce.parse.markers import letter_ordinal, roman_value

LEVEL_STYLES = ("lower", "number", "roman", "upper", "number", "roman")
_RUN = re.compile(r"(?:\(\s*[0-9a-zA-Z]{1,6}\s*\))+")
_LABEL = re.compile(r"\(\s*([0-9a-zA-Z]{1,6})\s*\)")
_RANGE = re.compile(
    r"^\s*(?:through|thru|to|-|\u2013|\u2014)\s*$", re.IGNORECASE
)  # - en dash em dash
_LIST = re.compile(r"^\s*(?:,|and|or|,\s*and|,\s*or|&)?\s*(?:paragraphs?\s+)?$", re.IGNORECASE)

type Path = tuple[str, ...]


class DesignationError(ValueError):
    """The text is not a designation list this grammar understands."""


def styles(label: str) -> set[str]:
    """The level styles a label can be written in."""
    if label.isdigit():
        return {"number"}
    if label.isupper() and label.isalpha():
        return {"upper"} if letter_ordinal(label) is not None else set()
    if label.islower() and label.isalpha():
        found = set()
        if letter_ordinal(label) is not None:
            found.add("lower")
        if roman_value(label) is not None:
            found.add("roman")
        return found
    return set()


def _ordinal(label: str, style: str) -> int | None:
    if style == "number":
        return int(label) if label.isdigit() else None
    if style == "roman":
        return roman_value(label)
    return letter_ordinal(label)


def _label(ordinal: int, style: str) -> str:
    if style == "number":
        return str(ordinal)
    if style == "roman":
        numerals = ((10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i"))
        out, rest = "", ordinal
        for value, digits in ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"),
                              (90, "xc"), (50, "l"), (40, "xl"), *numerals):  # fmt: skip
            while rest >= value:
                out += digits
                rest -= value
        return out
    letter = chr(ord("a") + (ordinal - 1) % 26) * ((ordinal - 1) // 26 + 1)
    return letter.upper() if style == "upper" else letter


def labels(run: str) -> Path:
    """``"(b)(1)(i)"`` → ``("b", "1", "i")``."""
    return tuple(m.group(1) for m in _LABEL.finditer(run))


def _style(depth: int) -> str:
    return LEVEL_STYLES[min(depth, len(LEVEL_STYLES) - 1)]


def _complete(partial: Path, previous: Path, offset: int = 0) -> Path:
    """Attach a partial designation to the item before it (see the module docstring)."""
    first = styles(partial[0])
    for depth in range(len(previous) - 1, -1, -1):
        if _style(depth + offset) in first:
            return previous[:depth] + partial
    raise DesignationError(f"cannot attach {partial} to {previous}")


def _expand_range(start: Path, end: Path, offset: int = 0) -> list[Path]:
    if len(start) != len(end) or start[:-1] != end[:-1]:
        raise DesignationError(f"range ends differ above the last level: {start} .. {end}")
    style = _style(len(start) - 1 + offset)
    low, high = _ordinal(start[-1], style), _ordinal(end[-1], style)
    if low is None or high is None or high < low:
        raise DesignationError(f"not a {style} range: {start[-1]} .. {end[-1]}")
    if high - low > 200:
        raise DesignationError(f"range too long: {start} .. {end}")
    return [(*start[:-1], _label(n, style)) for n in range(low, high + 1)]


def expand(text: str, *, context: Path = (), offset: int = 0) -> list[Path]:
    """Every path a designation list names, in order.

    ``context`` is a designation the first item may be partial against (an enclosing paragraph).
    ``offset`` is the depth the first label sits at (0: a top-level paragraph); a citation
    "paragraph (1)(i) and (ii)" read under (c) has offset 1, and its paths are relative to (c).
    Raises ``DesignationError`` when the text holds anything but designations and connectors.
    """
    runs = list(_RUN.finditer(text))
    if not runs:
        raise DesignationError(f"no designation in {text!r}")
    head = text[: runs[0].start()]
    if head.strip(" ,") and not re.fullmatch(r"\s*paragraphs?\s*", head, re.IGNORECASE):
        raise DesignationError(f"unexpected text before the designations: {head!r}")
    tail = text[runs[-1].end() :]
    if tail.strip(" ,.;"):
        raise DesignationError(f"unexpected text after the designations: {tail!r}")
    paths: list[Path] = []
    previous: Path | None = None
    pending_range = False
    for index, run in enumerate(runs):
        if index:
            between = text[runs[index - 1].end() : run.start()]
            if _RANGE.match(between):
                pending_range = True
            elif not _LIST.match(between):
                raise DesignationError(f"unexpected connector {between!r} in {text!r}")
        current = labels(run.group(0))
        if previous is not None and len(current) < len(previous):
            current = _complete(current, previous, offset)
        elif previous is None and context and len(current) < len(context):
            current = _complete(current, context, offset)
        if pending_range:
            assert previous is not None
            paths.extend(_expand_range(previous, current, offset)[1:])
            pending_range = False
        else:
            paths.append(current)
        previous = current
    return paths


def path_text(path: Sequence[str]) -> str:
    """``("a", "1", "i")`` → ``"a/1/i"`` (the clause path)."""
    return "/".join(path)


def designation(path: Sequence[str]) -> str:
    """``("a", "1", "i")`` → ``"(a)(1)(i)"``."""
    return "".join(f"({label})" for label in path)
