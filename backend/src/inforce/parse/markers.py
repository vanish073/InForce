"""Paragraph-marker lexer (DESIGN §7.1).

CFR paragraphs nest six levels deep, each with its own marker style:

====== ==================== ========================= ====================
Level  Style                Example                   Ordinal
====== ==================== ========================= ====================
1      lower-case letter    (a) … (z) (aa) … (aaa)    a=1 … z=26, aa=27
2      arabic number        (1) (2)                   the number
3      lower-case roman     (i) (ii) (iv)             the roman value
4      upper-case letter    (A) … (Z) (AA)            A=1 … Z=26, AA=27
5      italic arabic        (*1*) (*2*)               the number
6      italic roman         (*i*) (*ii*)              the roman value
====== ==================== ========================= ====================

A marker can be read more than one way: ``(i)`` is the ninth letter or roman one, ``(ii)`` is the
doubled letter after ``(hh)`` or roman two, and so are ``(v) (x) (c) (l) (d) (m) (cc) (xx)``. The
lexer returns **every** reading and lets the parser pick the one that continues an open sequence.

Italic runs are passed in wrapped in ``ITALIC_OPEN`` / ``ITALIC_CLOSE`` sentinels, so the lexer can
tell level 2 from level 5 without seeing XML.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import IntEnum

ITALIC_OPEN = "\x02"
ITALIC_CLOSE = "\x03"
MAX_LEADING_MARKERS = 4


class Level(IntEnum):
    LOWER = 1
    ARABIC = 2
    ROMAN = 3
    UPPER = 4
    ITALIC_ARABIC = 5
    ITALIC_ROMAN = 6


@dataclass(frozen=True, slots=True)
class Reading:
    level: Level
    ordinal: int  # position in its sequence, 1-based


@dataclass(frozen=True, slots=True)
class MarkerToken:
    raw: str  # as written, sentinels removed, e.g. "(ii)" or "(2"
    value: str  # the label inside the parentheses, e.g. "ii"
    italic: bool
    readings: tuple[Reading, ...]  # empty when the label fits no style
    unclosed: bool = False  # "(2 The ..." with the closing parenthesis missing (a source typo)
    start: int = 0  # offsets in the plain (sentinel-free) text
    end: int = 0
    marked_start: int = 0  # offset of the opening parenthesis in the sentinel-marked text
    marked_end: int = 0  # offset just after the marker in the sentinel-marked text


_ROMAN = re.compile(r"m{0,3}(cm|cd|d?c{0,3})(xc|xl|l?x{0,3})(ix|iv|v?i{0,3})")
_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
# One leading marker: "(", optional italic open, label, optional italic close, ")".
# The label is captured greedily but bounded; the closing parenthesis may be missing only when
# the label was italic and is followed by whitespace (the observed typo, SOURCES.md §2.2).
_MARKER = re.compile(
    rf"\((?P<io>{ITALIC_OPEN})?(?P<label>[0-9]{{1,3}}|[a-z]{{1,7}}|[A-Z]{{1,3}})"
    rf"(?P<ic>{ITALIC_CLOSE})?(?P<close>\))?"
)


# An italic heading between two markers. Three drafting styles occur in the corpus:
#   "(h) *Exemptions.* (1) Covered ..."          heading ends in "." or ":", then whitespace
#   "(2) *Check casher*—(i) *In general.* ..."   an em dash (optionally spaced)
#   "(a) *Customer Identification Program ...* - (1)"   a spaced hyphen
# The marker after the heading must still lex, otherwise the lexer stops before the heading.
HEADING_SEPARATOR = r"[.:]?(?:\s*\u2014\s*|\s+-\s+)"
_HEADING_BETWEEN = re.compile(
    rf"\s+{ITALIC_OPEN}[^{ITALIC_OPEN}{ITALIC_CLOSE}]{{1,200}}{ITALIC_CLOSE}"
    rf"(?:(?<=[.:]{ITALIC_CLOSE})\s+|{HEADING_SEPARATOR})(?=\()"
)

# A lead-in ending in a colon or an em dash before the first child:
#   "(e) *Covered financial institution* means: (1) For purposes of ..."
#   "(b) Prohibition on accounts ... institutions—(1) Prohibition on opening ..."
# Kept narrow: at most 160 characters, no parentheses, and the marker after it must be a first
# value ("1", "i", "a" or "A", optionally italic), so punctuation inside running text cannot open
# a clause by accident. On the 2026-11-13 corpus this matches exactly two paragraphs, both real.
_LEAD_IN = re.compile(
    rf"\s+[^()]{{1,160}}?(?::\s+|\u2014\s*)(?=\({ITALIC_OPEN}?(?:1|i|a|A){ITALIC_CLOSE}?\))"
)


def roman_value(text: str) -> int | None:
    """The value of a well-formed lower-case roman numeral, else ``None``."""
    if not text or not _ROMAN.fullmatch(text):
        return None
    total = 0
    for index, char in enumerate(text):
        value = _ROMAN_VALUES[char]
        following = _ROMAN_VALUES[text[index + 1]] if index + 1 < len(text) else 0
        total += -value if value < following else value
    return total


def letter_ordinal(text: str) -> int | None:
    """``a``=1 … ``z``=26, ``aa``=27 … ``zz``=52, ``aaa``=53 …: one letter repeated."""
    if not text or len(set(text)) != 1 or not text.isalpha():
        return None
    return (len(text) - 1) * 26 + (ord(text[0].lower()) - ord("a") + 1)


def readings_for(label: str, *, italic: bool) -> tuple[Reading, ...]:
    """Every level a label can belong to, deepest-meaning first is not implied (order is fixed)."""
    if label.isdigit():
        number = int(label)
        if number < 1:
            return ()
        return (Reading(Level.ITALIC_ARABIC if italic else Level.ARABIC, number),)
    if label.isupper():
        ordinal = letter_ordinal(label)
        return () if italic or ordinal is None else (Reading(Level.UPPER, ordinal),)
    roman = roman_value(label)
    if italic:
        return () if roman is None else (Reading(Level.ITALIC_ROMAN, roman),)
    found: list[Reading] = []
    letter = letter_ordinal(label)
    if letter is not None:
        found.append(Reading(Level.LOWER, letter))
    if roman is not None:
        found.append(Reading(Level.ROMAN, roman))
    return tuple(found)


def strip_sentinels(text: str) -> str:
    return text.replace(ITALIC_OPEN, "").replace(ITALIC_CLOSE, "")


def lex_leading_markers(marked: str) -> tuple[list[MarkerToken], int]:
    """Leading markers of a paragraph, and where the rest of the text starts (in ``marked``).

    ``marked`` is the paragraph text with italic runs wrapped in sentinels. Up to
    ``MAX_LEADING_MARKERS`` markers are read, separated by nothing or by one space, as in
    ``(b)(1) Text`` or ``(D) (1) Text``. A marker must be followed by whitespace, another marker or
    the end of the text, so ``(a)bc`` is text, not a marker.
    """
    tokens: list[MarkerToken] = []
    position = len(marked) - len(marked.lstrip())
    rest = position
    while len(tokens) < MAX_LEADING_MARKERS:
        match = _MARKER.match(marked, position)
        if match is None:
            break
        italic_open, italic_close = bool(match.group("io")), bool(match.group("ic"))
        if italic_open != italic_close:
            break  # half-italic label: not a marker we understand
        closed = match.group("close") is not None
        end = match.end()
        follower = marked[end : end + 1]
        if not closed and not (italic_open and follower.isspace()):
            break
        if closed and follower and not (follower.isspace() or follower == "("):
            break
        label = match.group("label")
        plain_start = len(strip_sentinels(marked[:position]))
        raw = strip_sentinels(match.group(0))
        tokens.append(
            MarkerToken(
                raw=raw,
                value=label,
                italic=italic_open,
                readings=readings_for(label, italic=italic_open),
                unclosed=not closed,
                start=plain_start,
                end=plain_start + len(raw),
                marked_start=position,
                marked_end=end,
            )
        )
        rest = end
        position = end
        if marked.startswith(" (", position):
            position += 1  # one space may separate consecutive markers
        elif (heading := _HEADING_BETWEEN.match(marked, position)) is not None:
            position = heading.end()  # "(h) *Exemptions.* (1) ...": a heading between markers
        elif (lead_in := _LEAD_IN.match(marked, position)) is not None:
            position = lead_in.end()  # "(e) *Term* means: (1) ...": a lead-in to the first child
        if not marked.startswith("(", position):
            break
    return tokens, rest
