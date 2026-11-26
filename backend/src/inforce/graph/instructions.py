"""Amendatory instructions → operations on CFR sections (DESIGN §8.1, §8.2).

A Federal Register rule changes the CFR through numbered instructions (``<AMDPAR>``):

    2. Section 1010.380 is amended by:
    a. Revising paragraph (a)(1)(i) and (ii);
    c. Redesignating paragraph (a)(1)(iv) as (a)(1)(iii);
    d. In paragraph (c), remove the words "X" and add in their place the words "Y".

Each instruction becomes one of:

* **parsed**: a tuple of ``Op``s (add, revise, remove, reserve, redesignate, edit words, add or
  remove whole sections). An instruction that only names the section for the lettered items after
  it ("Section 1010.380 is amended by:") is parsed with no ops and sets the context.
* **not applicable**, with a reason: it changes nothing in a section's text in 31 CFR Chapter X (a
  part's authority citation, a part heading, another title, the pre-2010 Part 103).
* **unparsed**, with a reason: it changes text, but this grammar cannot apply it safely (one
  sentence of a paragraph, part of a table, an appendix); a person, or later the agent, must.
  Nothing is guessed.

Paths are relative to the section and use the clause parser's labels (``a/1/iii``). A target is
resolved against the section **as it reads when the rule takes effect** (the derivation applies
ops in effective-date order), which is how instructions are written: "newly redesignated paragraph
(b)(5)(ii)" names a path that exists only after an earlier op of the same rule.

Quotation marks: the source uses curly quotes and nests them (``“by Casinos (“SARC”)”``). Only
the outermost pair delimits the words; inner quotes are part of them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from inforce.graph.designations import DesignationError, expand, path_text
from inforce.ingest.ecfr import CHAPTER_X_PARTS


class Action(StrEnum):
    ADD_SECTION = "add_section"
    REVISE_SECTION = "revise_section"
    REMOVE_SECTION = "remove_section"
    RESERVE_SECTION = "reserve_section"
    ADD_SECTIONS = "add_sections"  # "Add part 1032 to read as follows": every section quoted
    REVISE = "revise"  # the node and everything under it, from the quoted text
    REVISE_TEXT = "revise_text"  # the node's own text only ("introductory text", the heading)
    ADD = "add"
    REMOVE = "remove"
    RESERVE = "reserve"  # the paragraph is replaced by "[Reserved]"
    REDESIGNATE = "redesignate"  # pairs moved together: (from, to), ...
    EDIT = "edit"  # words removed, replaced or added in one node's text


class Outcome(StrEnum):
    PARSED = "parsed"
    NOT_APPLICABLE = "not_applicable"
    UNPARSED = "unparsed"


@dataclass(frozen=True, slots=True)
class TextEdit:
    """A change of words inside one node's text."""

    remove: str | None  # the words to take out (None: a pure addition)
    add: str | None  # the words to put in (None: a pure removal)
    where: str = "replace"  # "replace" | "end" (at the end of the text) | "after" (after `anchor`)
    anchor: str | None = None
    every: bool = False  # "each place it appears"
    sentence: int | None = None  # "in the first sentence" → 1; -1 for "the last sentence"


# Targets that are not plain paths, resolved when the op is applied:
INTRO = "*intro"  # the section's introductory text (its first unmarked text block)
SEARCH = "*search"  # the one node whose text holds the words of an edit
HEADING = "*heading"  # the section heading


@dataclass(frozen=True, slots=True)
class Op:
    action: Action
    section: str  # "1010.380" ("" for ADD_SECTIONS)
    target: str = ""  # a path in the section, "" for the section, or INTRO / SEARCH / HEADING
    pairs: tuple[tuple[str, str], ...] = ()  # REDESIGNATE: (from, to)
    part: str | None = None  # ADD_SECTIONS: sections of this part only (None: every one)
    edit: TextEdit | None = None


@dataclass(frozen=True, slots=True)
class Instruction:
    doc_id: str
    clause_path: str  # the <AMDPAR> clause in the document's tree
    number: str | None  # "2", "a"
    text: str
    outcome: Outcome
    ops: tuple[Op, ...] = ()
    reason: str | None = None
    sections: tuple[str, ...] = ()  # sections named (also for context headers)


class GrammarError(ValueError):
    """The instruction does something this grammar cannot apply; the message is the reason."""


# -- text -----------------------------------------------------------------------------------------

_NUMBER = re.compile(r"^\s*(?P<n>\d{1,3}|[a-z]{1,2})\.\s+")
_SEC = r"\d{2,4}\.\d{1,4}[a-z]?"
_SECTION_REF = re.compile(
    r"(?:§§?|\b[Ss]ections?)\s*(?P<sec>" + _SEC + r")(?P<des>(?:\(\w{1,6}\))*)"
)
_SECTION_LIST = re.compile(
    r"\b[Ss]ections\s+(?P<list>" + _SEC + r"(?:\s*(?:,|and|,\s*and)\s*" + _SEC + r")+)"
)
_BARE_SECTION = re.compile(
    r"\b(?:[Aa]dd(?:ing)?|[Rr]evis(?:e|ing)|[Aa]mend)\s+(?:new\s+)?(?P<sec>" + _SEC + r")\b"
)
_QUOTED = re.compile(r'"(?P<q>[^"]*)"')
_PARA = r"(?:\(\w{1,6}\))+"


def normalise(text: str) -> str:
    """Single spaces; outermost curly quotes become ``"``, nested ones stay curly."""
    out: list[str] = []
    depth = 0
    for char in text:
        if char == "“":
            out.append('"' if depth == 0 else char)
            depth += 1
        elif char == "”" and depth > 0:
            depth -= 1
            out.append('"' if depth == 0 else char)
        else:
            out.append(char)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _part_of(section: str) -> str:
    return section.split(".", 1)[0]


def _in_chapter_x(section: str) -> bool:
    return _part_of(section) in CHAPTER_X_PARTS


def _paths(text: str, *, context: Sequence[str] = ()) -> list[str]:
    try:
        return [path_text(p) for p in expand(text, context=tuple(context))]
    except DesignationError as error:
        raise GrammarError(f"designation: {error}") from error


# -- word edits -----------------------------------------------------------------------------------

_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "last": -1}
_WORDS = r"(?:the\s+)?(?:words?|phrase|text|term|figure|number|citation|reference)?\s*"
_EACH = r"(?P<each>\s*,?\s*(?:each|every)\s+(?:place|time)\s+(?:it|they)\s+appears?)?"
_IN_PLACE = r"(?:in\s+(?:its|their)\s+place)"
_EDIT_REPLACE = re.compile(
    r"remov(?:e|ing)\s+" + _WORDS + r'"(?P<old>[^"]+)"' + _EACH + r"(?P<mid>[^\"]*?)"
    r",?\s+and\s+(?:by\s+)?(?:" + _IN_PLACE + r"\s+)?add(?:ing)?\s+(?:" + _IN_PLACE + r"\s+)?"
    + _WORDS + r'"(?P<new>[^"]*)"(?:\s+' + _IN_PLACE + r")?",
    re.IGNORECASE,
)  # fmt: skip
_EDIT_AT_END = re.compile(
    r"remov(?:e|ing)\s+the\s+(?:word\s+\"(?P<old>[^\"]+)\"|(?P<period>period))\s+at\s+the\s+end\s+of\s+"
    r"(?:paragraph\s+)?(?P<para>" + _PARA + r")"
    r'(?:,?\s+and\s+(?:' + _IN_PLACE + r"\s+)?add(?:ing)?\s+(?:" + _IN_PLACE + r"\s+)?"
    r'(?:the\s+words?\s+)?"(?P<new>[^"]*)")?',
    re.IGNORECASE,
)  # fmt: skip
_EDIT_ADD_AT_END = re.compile(
    r'add(?:ing)?\s+(?:the\s+words?\s+)?"(?P<new>[^"]+)"\s+at\s+the\s+end\s+of\s+'
    r"(?:paragraph\s+)?(?P<para>" + _PARA + r")",
    re.IGNORECASE,
)
_EDIT_ADD_AFTER = re.compile(
    r'add(?:ing)?\s+(?:the\s+words?\s+)?"(?P<new>[^"]+)"\s+(?:after|following)\s+'
    r'(?:the\s+words?\s+)?"(?P<anchor>[^"]+)"',
    re.IGNORECASE,
)
_EDIT_REMOVE = re.compile(r"remov(?:e|ing)\s+" + _WORDS + r'"(?P<old>[^"]+)"' + _EACH, re.I)
_SENTENCE_SCOPE = re.compile(
    r"in\s+the\s+(?P<which>first|second|third|fourth|fifth|last)\s+sentence", re.I
)
_PARA_SCOPE = re.compile(
    r"(?:in|from|of)\s+(?:the\s+)?(?:newly\s+(?:re)?designated\s+)?paragraph\s+(?P<des>" + _PARA
    + r")(?P<intro>\s+introductory\s+text)?",
    re.IGNORECASE,
)  # fmt: skip
_INTRO_SCOPE = re.compile(
    r"(?:in|from|of)\s+the\s+introductory\s+text(?:\s+(?:of|to)\s+paragraph\s+(?P<des>" + _PARA
    + r"))?",
    re.IGNORECASE,
)  # fmt: skip


def _clean_quote(words: str, *, closing: bool) -> str:
    """Words inside quotes, without the instruction's own final punctuation.

    American style puts a sentence's closing period inside the quotes ('the word "SAR."'): when
    the quote ends the instruction, a trailing period or comma belongs to the instruction.
    """
    if closing and len(words) > 1 and words[-1] in ".," and not words.endswith("..."):
        return words[:-1]
    return words


def _edits(body: str, section: str, target: str) -> list[Op]:
    """Word edits in ``body``. ``target`` is a path the whole instruction is scoped to, if any."""
    spans: list[tuple[int, int, Op]] = []

    def free(match: re.Match[str]) -> bool:
        return all(match.end() <= a or match.start() >= b for a, b, _ in spans)

    def node(match: re.Match[str], para: str | None = None) -> str:
        if para is not None:
            return _one(para)
        before = [m for m in _PARA_SCOPE.finditer(body[: match.start()])]
        intro_before = [m for m in _INTRO_SCOPE.finditer(body[: match.start()])]
        last_para = before[-1] if before else None
        last_intro = intro_before[-1] if intro_before else None
        if last_intro is not None and (last_para is None or last_intro.start() > last_para.start()):
            return _one(last_intro.group("des")) if last_intro.group("des") else INTRO
        if last_para is not None:
            return _one(last_para.group("des"))
        after = body[match.end() : match.end() + 80]
        if (m := _PARA_SCOPE.match(after.lstrip(" ,"))) is not None:
            return _one(m.group("des"))
        if (m := _INTRO_SCOPE.match(after.lstrip(" ,"))) is not None:
            return _one(m.group("des")) if m.group("des") else INTRO
        return target or SEARCH

    def sentence(match: re.Match[str]) -> int | None:
        found = None
        for scope in _SENTENCE_SCOPE.finditer(body[: match.start()]):
            found = _ORDINALS[scope.group("which").lower()]
        return found

    end = len(body.rstrip(" .;"))

    def closes(match: re.Match[str]) -> bool:
        return match.end() >= end - 1

    for match in _EDIT_AT_END.finditer(body):
        old = "." if match.group("period") else match.group("old")
        new = match.group("new")
        new = _clean_quote(new, closing=closes(match)) if new is not None else None
        op = Op(Action.EDIT, section, node(match, match.group("para")),
                edit=TextEdit(remove=old, add=new, where="end"))  # fmt: skip
        spans.append((*match.span(), op))
    for match in _EDIT_REPLACE.finditer(body):
        if not free(match):
            continue
        if re.search(r"\b(?:add|adding|remove|removing)\b", match.group("mid") or "", re.I):
            raise GrammarError("an edit whose replacement words cannot be paired")
        edit = TextEdit(
            remove=_clean_quote(match.group("old"), closing=False),
            add=_clean_quote(match.group("new"), closing=closes(match)),
            every=bool(match.group("each")),
            sentence=sentence(match),
        )
        spans.append((*match.span(), Op(Action.EDIT, section, node(match), edit=edit)))
    for match in _EDIT_ADD_AT_END.finditer(body):
        if free(match):
            edit = TextEdit(remove=None, add=_clean_quote(match.group("new"), closing=False),
                            where="end")  # fmt: skip
            spans.append(
                (
                    *match.span(),
                    Op(Action.EDIT, section, node(match, match.group("para")), edit=edit),
                )
            )
    for match in _EDIT_ADD_AFTER.finditer(body):
        if free(match):
            edit = TextEdit(
                remove=None,
                add=_clean_quote(match.group("new"), closing=False),
                where="after",
                anchor=_clean_quote(match.group("anchor"), closing=closes(match)),
                sentence=sentence(match),
            )
            spans.append((*match.span(), Op(Action.EDIT, section, node(match), edit=edit)))
    for match in _EDIT_REMOVE.finditer(body):
        if free(match):
            edit = TextEdit(remove=_clean_quote(match.group("old"), closing=closes(match)),
                            add=None, every=bool(match.group("each")))  # fmt: skip
            spans.append((*match.span(), Op(Action.EDIT, section, node(match), edit=edit)))
    # Every quoted phrase must belong to a recognised edit, or the instruction is not understood.
    for quote in _QUOTED.finditer(body):
        if not any(a <= quote.start() < b for a, b, _ in spans):
            raise GrammarError(f"quoted words outside any recognised edit: {quote.group(0)!r}")
    return [op for _, _, op in sorted(spans, key=lambda span: span[0])]


def _one(designation: str) -> str:
    paths = _paths(re.sub(r"^paragraphs?\s+", "", designation.strip()))
    if len(paths) != 1:
        raise GrammarError(f"an edit names {len(paths)} paragraphs: {designation}")
    return paths[0]


# -- structural operations ------------------------------------------------------------------------

_VERB = re.compile(
    r"\b(?P<verb>"
    r"revis(?:e|ing)(?:\s+and\s+republish(?:ing)?)?"
    r"|add(?:ing)?(?:\s+and\s+reserv(?:e|ing))?"
    r"|remov(?:e|ing)(?:\s+and\s+reserv(?:e|ing))?"
    r"|redesignat(?:e|ing)"
    r"|reserv(?:e|ing)"
    r")\b",
    re.IGNORECASE,
)
_FOLLOWS = re.compile(
    r"[,;]?\s*(?:(?:to\s+read|which\s+reads?)\s+)?as\s+(?:follows|set\s+forth\s+(?:above|below))"
    r"\s*[:.;]?\s*$|[,;]?\s*to\s+read\s*[:.;]?\s*$",
    re.IGNORECASE,
)
_SENTENCE_OF = re.compile(
    r"^(?:the\s+)?(?:first|second|third|fourth|fifth|last)\s+sentences?\s+(?:of|in)\b", re.I
)
_TABLE = re.compile(
    r"^(?:the\s+)?table\s+(?P<n>\d+)(?:\s+(?:of|to|in|following)(?:\s+paragraph\s+(?P<des>"
    + _PARA + r"))?)?$",
    re.IGNORECASE,
)  # fmt: skip
_NOTE = re.compile(r"^(?:the\s+)?note\s+to\s+paragraph\s+(?P<des>" + _PARA + r")$", re.I)
_INTRO_OF = re.compile(
    r"^(?:the\s+)?(?:introductory\s+)?text\s+(?:of|to)\s+paragraphs?\s+(?P<des>.+)$", re.I
)
_INTRO_SECTION = re.compile(r"^(?:the\s+)?introductory\s+text$", re.I)
_HEADING = re.compile(r"^(?:the\s+)?(?:section\s+heading|heading(?:\s+of\s+the\s+section)?)$", re.I)
_REDESIGNATE = re.compile(
    r"^(?:paragraphs?\s+)?(?P<src>.+?)\s+as\s+(?:new\s+)?(?:paragraphs?\s+)?(?P<dst>.+?)"
    r"(?:,?\s+respectively)?$",
    re.IGNORECASE,
)


def _targets(obj: str) -> list[tuple[str, Action | None]]:
    """The targets one verb's object names, with the action they force: introductory text and
    headings revise the node's own text only."""
    found: list[tuple[str, Action | None]] = []
    pieces = re.split(
        r",?\s+and\s+(?=the\s|paragraphs?\s|table\s)|,\s+(?=the\s)", obj, flags=re.IGNORECASE
    )
    for raw in pieces:
        piece = raw.strip(" ,;.")
        piece = re.sub(r"\s+(?:of|in|to)\s*$", "", piece).strip()
        if not piece:
            continue
        if _SENTENCE_OF.match(piece):
            raise GrammarError("revises one sentence of a paragraph")
        if _HEADING.match(piece):
            found.append((HEADING, Action.REVISE_TEXT))
            continue
        if (table := _TABLE.match(piece)) is not None:
            parent = _one(table.group("des")) + "/" if table.group("des") else "*"
            found.append((f"{parent}table-{table.group('n')}", None))
            continue
        if (note := _NOTE.match(piece)) is not None:
            found.append((_one(note.group("des")) + "/note-1", None))
            continue
        if (intro := _INTRO_OF.match(piece)) is not None:
            found.extend((path, Action.REVISE_TEXT) for path in _paths(intro.group("des")))
            continue
        if _INTRO_SECTION.match(piece):
            found.append((INTRO, Action.REVISE_TEXT))
            continue
        if re.match(r"^(?:the\s+)?(?:column\s+headings?|appendix|form)\b", piece, re.I):
            raise GrammarError(f"part of a table, a form or an appendix: {piece!r}")
        piece = re.sub(
            r"^(?:a\s+)?(?:new(?:ly\s+(?:re)?designated)?\s+)?paragraphs?\s+", "", piece, flags=re.I
        )
        # "(b)(6) introductory text and (b)(7) introductory text" inside a list.
        for chunk in re.split(r"(?<=introductory text)\s*(?:,|and|,\s*and)\s*", piece):
            chunk = chunk.strip(" ,")
            if not chunk:
                continue
            if chunk.endswith("introductory text"):
                # "(a), (b)(4) and (5), (b)(6) introductory text": only the last designation is
                # introductory text; the ones before it are whole paragraphs.
                paths = _paths(chunk[: -len("introductory text")].strip())
                found.extend((path, None) for path in paths[:-1])
                found.append((paths[-1], Action.REVISE_TEXT))
            else:
                found.extend((path, None) for path in _paths(chunk))
    if not found:
        raise GrammarError(f"no target in {obj!r}")
    return found


def _structural(body: str, section: str, scope: Sequence[str]) -> list[Op]:
    """Revise/add/remove/reserve/redesignate ops; an instruction may have several verbs."""
    verbs = list(_VERB.finditer(body))
    if not verbs:
        raise GrammarError("no verb this grammar knows")
    ops: list[Op] = []
    for index, verb in enumerate(verbs):
        end = verbs[index + 1].start() if index + 1 < len(verbs) else len(body)
        obj = body[verb.end() : end].strip()
        obj = _FOLLOWS.sub("", obj)
        obj = re.sub(r"^(?:by\s+)", "", obj)
        obj = re.sub(r"[,;]?\s*(?:and|or)?\s*(?:by)?\s*$", "", obj, flags=re.I)
        obj = re.sub(r"\s+in\s+subpart\s+\w+$", "", obj).strip(" ,;.:")
        word = verb.group("verb").lower()
        if not obj:
            if scope:  # "Revise § 1032.210(c) to read as follows"
                obj = "".join(f"({label})" for label in scope)
            else:
                raise GrammarError(f"no object for {verb.group('verb')!r}")
        if word.startswith("redesignat"):
            match = _REDESIGNATE.match(obj)
            if match is None:
                raise GrammarError(f"a redesignation without 'as': {obj!r}")
            sources = _paths(match.group("src"))
            targets = _paths(match.group("dst"), context=tuple(sources[0].split("/")))
            if len(sources) != len(targets):
                raise GrammarError(f"redesignates {len(sources)} paragraphs as {len(targets)}")
            pairs = tuple(zip(sources, targets, strict=True))
            ops.append(Op(Action.REDESIGNATE, section, pairs=pairs))
            continue
        for target, forced in _targets(obj):
            if word.startswith("add") and "reserv" in word:
                ops += [Op(Action.ADD, section, target), Op(Action.RESERVE, section, target)]
            elif "reserv" in word:
                ops.append(Op(Action.RESERVE, section, target))
            elif word.startswith("revis"):
                ops.append(Op(forced or Action.REVISE, section, target))
            elif forced is not None:
                raise GrammarError("adds or removes introductory text or a heading")
            elif word.startswith("add"):
                ops.append(Op(Action.ADD, section, target))
            else:
                ops.append(Op(Action.REMOVE, section, target))
    return ops


# -- whole instructions ---------------------------------------------------------------------------

_NOT_APPLICABLE = (
    (re.compile(r"\bauthority\s+citation", re.I), "a part's authority citation, not section text"),
    (re.compile(r"\bheading\s+(?:for|of|to)\s+part\b", re.I), "a part heading, not section text"),
    (
        re.compile(r"\bsubpart\s+\w+\s+heading\b|\bheading\s+(?:for|of|to)\s+subpart\b", re.I),
        "a subpart heading, not section text",
    ),
)
_OUTSIDE = "outside 31 CFR Chapter X"
_PART = re.compile(r"\bparts?\s+(?P<part>\d{1,4})\b", re.I)
_PASSIVE = re.compile(
    r"\bparagraphs?\s+(?P<des>" + _PARA + r"(?:\s*(?:,|and|through)\s*" + _PARA + r")*)"
    r"\s+(?:is|are)\s+(?P<verb>revised|added|removed)\b",
    re.I,
)
_ACTIVE = {"revised": "revising", "added": "adding", "removed": "removing"}
_HEADER = re.compile(
    r"^(?:(?:amend|in|revis(?:e|ing))\s+§\s*(?P<sec>" + _SEC + r")"
    r"(?:\s+as\s+follows)?\s*(?:by)?\s*:?"
    r"|section\s+(?P<sec2>" + _SEC + r")\s+is\s+amended(?:\s+as\s+follows)?\s*(?:by)?\s*:?)$",
    re.IGNORECASE,
)  # fmt: skip
_INTRO_SENTENCE = re.compile(
    r"\b(?:is|are)\s+(?:hereby\s+)?amended\s+as\s+(?:follows|set\s+forth\s+below)\s*:?$", re.I
)
_ADD_SECTION = re.compile(
    r"\badd(?:ing)?\s+(?:a\s+)?(?:new\s+)?(?:§\s*|section\s+)?(?P<sec>" + _SEC + r")\b(?!\()"
    r"|(?:§|\bsection)\s*(?P<sec2>" + _SEC + r")\s+is\s+added\b",
    re.I,
)
_SECTIONS_ADDED = re.compile(r"\bare\s+added\b", re.I)
_REMOVE_SECTION = re.compile(
    r"\bremov(?:e|ing)\s+(?P<reserve>and\s+reserv(?:e|ing)\s+)?(?:§|section)\s*(?P<sec>" + _SEC
    + r")\b(?!\()"
    r"|(?:§|\bsection)\s*(?P<sec2>" + _SEC + r")\s+is\s+(?:hereby\s+)?removed"
    r"(?P<reserved>\s+and\s+reserved)?",
    re.I,
)  # fmt: skip
_REVISE_SECTION = re.compile(
    r"\brevis(?:e|ing)\s+(?:§\s*|section\s+)?(?P<sec>" + _SEC + r")(?:\s+in\s+subpart\s+\w+)?"
    r"\s+to\s+read\b"
    r"|(?:§|\bsection)\s*(?P<sec2>" + _SEC + r")\s+is\s+revised\s+to\s+read\b"
    r"|\bamend\s+(?P<sec3>" + _SEC + r")\s+to\s+read\b",
    re.I,
)  # fmt: skip
_ADD_PART = re.compile(
    r"\badd(?:ing|ed)?\s+(?:a\s+new\s+)?part\s+(?P<part>\d{3,4})\b"
    r"|\bpart\s+(?P<part2>\d{3,4})\s+is\s+added\b",
    re.I,
)
_ADD_CHAPTER = re.compile(r"\bchapter\s+[XIV]+\b.*\bis\s+added\b", re.I)
_CORRECTION = re.compile(r"^on\s+page\s+\d+", re.I)
_EFFECTIVE_NOTE = re.compile(
    r",?\s*added\s+\w+\.?\s+\d+,\s+\d{4},?\s+at\s+\d+\s+FR\s+\d+,?"
    r"(?:\s+and\s+effective\s+\w+\.?\s+\d+,\s+\d{4},?)?",
    re.I,
)


def _sections_named(body: str) -> list[str]:
    found: list[str] = []
    for match in _SECTION_LIST.finditer(body):
        found += re.findall(_SEC, match.group("list"))
    found += [m.group("sec") for m in _SECTION_REF.finditer(body)]
    found += [m.group("sec") for m in _BARE_SECTION.finditer(body)]
    return list(dict.fromkeys(found))


def parse_instruction(
    text: str, *, context_section: str | None
) -> tuple[Outcome, tuple[Op, ...], str | None, tuple[str, ...]]:
    """Parse one instruction: (outcome, ops, reason, sections named)."""
    body = normalise(_NUMBER.sub("", text, count=1))
    body = _EFFECTIVE_NOTE.sub("", body)  # "Amend § 1010.380, added ... at 87 FR 59498, and ..."
    sections = tuple(_sections_named(body))
    for pattern, reason in _NOT_APPLICABLE:
        if pattern.search(body):
            return Outcome.NOT_APPLICABLE, (), reason, sections
    if _CORRECTION.search(body):
        reason = "corrects the printed text of a Federal Register document"
        return Outcome.UNPARSED, (), reason, sections
    parts = [m.group("part") or m.group("part2") for m in _ADD_PART.finditer(body)]
    if parts and not sections:
        outside = [p for p in parts if p not in CHAPTER_X_PARTS]
        if outside:
            return Outcome.NOT_APPLICABLE, (), f"part {outside[0]}, {_OUTSIDE}", ()
        return Outcome.PARSED, tuple(Op(Action.ADD_SECTIONS, "", part=p) for p in parts), None, ()
    if _ADD_CHAPTER.search(body) and not sections:
        return Outcome.PARSED, (Op(Action.ADD_SECTIONS, "", part=None),), None, ()
    named = list(sections) or ([context_section] if context_section else [])
    outside = [s for s in named if not _in_chapter_x(s)]
    if outside:
        why = (
            f"Part 103, {_OUTSIDE} since it was moved there in 2010"
            if _part_of(outside[0]) == "103"
            else f"§ {outside[0]}, {_OUTSIDE}"
        )
        return Outcome.NOT_APPLICABLE, (), why, tuple(named)
    if not named:
        if _INTRO_SENTENCE.search(body) or re.search(r"\bfor the reasons\b", body, re.I):
            return Outcome.NOT_APPLICABLE, (), "an introductory sentence", ()
        part = _PART.search(body)
        if part is not None and part.group("part") not in CHAPTER_X_PARTS:
            reason = f"part {part.group('part')}, {_OUTSIDE}"
            return Outcome.NOT_APPLICABLE, (), reason, ()
        return Outcome.UNPARSED, (), "names no section, and no section is in context", ()
    if (header := _HEADER.match(body)) is not None:
        return Outcome.PARSED, (), None, (header.group("sec") or header.group("sec2"),)
    try:
        ops = _section_ops(body, named[0], sections)
    except GrammarError as error:
        return Outcome.UNPARSED, (), str(error), tuple(named)
    return Outcome.PARSED, tuple(ops), None, tuple(named)


def _section_ops(body: str, section: str, sections: Sequence[str]) -> list[Op]:
    if len(sections) > 1:
        if _SECTIONS_ADDED.search(body) and '"' not in body:
            return [Op(Action.ADD_SECTION, s) for s in sections]
        raise GrammarError(f"names {len(sections)} sections: {', '.join(sections)}")
    if (match := _REMOVE_SECTION.search(body)) is not None:
        sec = match.group("sec") or match.group("sec2")
        reserved = bool(match.group("reserve") or match.group("reserved"))
        return [Op(Action.RESERVE_SECTION if reserved else Action.REMOVE_SECTION, sec)]
    if (match := _REVISE_SECTION.search(body)) is not None and '"' not in body:
        return [
            Op(
                Action.REVISE_SECTION,
                match.group("sec") or match.group("sec2") or match.group("sec3"),
            )
        ]
    if (match := _ADD_SECTION.search(body)) is not None and not re.search(
        r"\bparagraph", body, re.I
    ):
        return [Op(Action.ADD_SECTION, match.group("sec") or match.group("sec2"))]
    # "§ 1022.380(b)(1)(i)" or "Revise § 1032.210(c)": the instruction acts on that paragraph.
    scope: list[str] = []
    ref = _SECTION_REF.search(body)
    if ref is not None and ref.group("des"):
        scope = _one(ref.group("des")).split("/")
    rest = _SECTION_REF.sub(" ", body)
    if '"' in rest:
        # Word edits keep every word: "In paragraph (a)(3), remove ..." scopes the edit.
        return _edits(re.sub(r"\s+", " ", rest).strip(" ,"), section, "/".join(scope))
    # Only a leading "Amend" / "In" / "Section" word: "in" elsewhere ("in its place",
    # "introductory") is part of the operation.
    rest = re.sub(r"^\s*(?:amend|in|section)\b\s*(?:is\s+amended\s+)?(?:by\b\s*:?)?", " ", rest,
                  flags=re.I)  # fmt: skip
    rest = re.sub(r"^\s*(?:,\s*)?(?:is\s+amended\s+)?(?:by\s*:?)?", " ", rest, flags=re.I)
    rest = re.sub(r"\s+", " ", rest).strip(" ,")
    # Passive voice: "paragraph (d) is revised to read as follows" → "revising paragraph (d) ...".
    rest = _PASSIVE.sub(
        lambda m: f"{_ACTIVE[m.group('verb').lower()]} paragraph {m.group('des')}", rest
    )
    if '"' in rest:
        return _edits(rest, section, "/".join(scope))
    ops = _structural(rest, section, scope)
    if scope:
        prefix = "/".join(scope)
        ops = [
            op if op.action is Action.REDESIGNATE else replace(op, target=op.target or prefix)
            for op in ops
        ]
    return ops


def parse_document(
    doc_id: str, amdpars: Iterable[tuple[str, str | None, str]]
) -> list[Instruction]:
    """Parse a document's instructions in order: ``(clause path, number, text)`` each.

    A numbered instruction that names a section ("2. Section 1010.380 is amended by:") sets the
    section for the lettered items after it, until the next numbered instruction. One that acts
    outside Chapter X ("5. Amend appendix A to part 501 as follows:") makes the lettered items
    after it not applicable for the same reason, unless they name a section of their own.
    """
    found: list[Instruction] = []
    context: str | None = None
    outside: str | None = None
    for clause_path, number, text in amdpars:
        top_level = number is None or number.isdigit()
        if top_level:
            context = outside = None
        outcome, ops, reason, sections = parse_instruction(text, context_section=context)
        if top_level and sections:
            context = sections[0]
        if top_level and outcome is Outcome.NOT_APPLICABLE and reason and _OUTSIDE in reason:
            outside = reason
        elif not top_level and outside is not None and not sections:
            outcome, ops, reason = Outcome.NOT_APPLICABLE, (), f"under an instruction for {outside}"
        found.append(
            Instruction(
                doc_id, clause_path, number, normalise(text), outcome, ops, reason, sections
            )
        )
    return found
