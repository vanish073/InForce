"""Citations in regulatory text, and a resolver that returns candidates with scores (DESIGN §8.2).

``find_citations`` reads every citation in a text, with its character span:

* CFR: ``31 CFR 1010.230(b)(1)``, ``31 CFR part 1010``, ``§ 1020.220(a)(2)(ii)(A)(1)``,
  ``§§ 1010.311 through 1010.314``, ``§§ 1010.311 and 1010.313``;
* relative: ``paragraph (e) of this section``, ``paragraphs (d)(1) and (2) of this section``,
  ``paragraph (b) of § 1010.230``, ``this section``, ``this part``, ``this subpart``,
  ``this chapter``, ``part 1020 of this chapter``;
* Federal Register: ``87 FR 59498``; document numbers (``FR Doc. 2022-21020``); RINs
  (``RIN 1506-AB49``);
* United States Code: ``31 U.S.C. 5318(h)``, and paragraphs of statute sections ("paragraph (1)
  or (2) of section 4947(a) of the Code"): outside the corpus, never resolved.

``resolve`` turns one citation into **candidates with scores** in [0, 1], best first, each with
the reason for its score. It never picks silently: an ambiguous paragraph gives several
candidates, and a citation the corpus cannot answer gives none, with the reason.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field

from inforce.graph.designations import (
    LEVEL_STYLES,
    DesignationError,
    expand,
    labels,
    path_text,
    styles,
)

CFR = "cfr"
RELATIVE = "relative"
FR = "fr"
DOC_NUMBER = "doc_number"
RIN = "rin"
USC = "usc"
STATUTE = "statute"  # a paragraph of a statute's section ("of section 3(c) of that Act")

_SEC = r"\d{2,4}\.\d{1,4}[a-z]?"
_DESIGNATION = r"(?:\(\s*[0-9a-zA-Z]{1,6}\s*\))+"
_LIST_TAIL = (
    r"(?:\s*(?:,\s*(?:and|or)?|and|or|through|to|-|\u2013)\s*" + _DESIGNATION + r")*"
)  # ", (2) and (3)", " through (F)"

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("cfr_full", re.compile(
        r"\b(?P<title>\d{1,2})\s+CFR\s+(?:§§?\s*)?(?:(?:part|parts)\s+)?(?P<part>\d{1,4})"
        r"(?:\.(?P<num>\d{1,4}[a-z]?))?(?P<des>" + _DESIGNATION + r")?"
    )),
    ("section_range", re.compile(
        r"(?:§§|\b[Ss]ections)\s*(?P<first>" + _SEC + r")\s*(?:through|to|-|\u2013)\s*"
        r"(?P<last>" + _SEC + r")"
    )),
    ("section_list", re.compile(
        r"(?:§§|\b[Ss]ections)\s*(?P<list>" + _SEC + r"(?:\s*(?:,\s*(?:and|or)?|and|or)\s*"
        + _SEC + r")+)"
    )),
    ("paragraph_of_section", re.compile(
        r"\b[Pp]aragraphs?\s+(?P<des>" + _DESIGNATION + _LIST_TAIL + r")\s+of\s+(?:§\s*|section\s+)"
        r"(?P<sec>" + _SEC + r")"
    )),
    ("statute_paragraph", re.compile(  # "paragraph (1) or (2) of section 4947(a) of the Code"
        r"\b[Pp]aragraphs?\s+" + _DESIGNATION + _LIST_TAIL + r"\s+of\s+section\s+\d+[a-zA-Z]?"
        r"(?:" + _DESIGNATION + r")?(?![.\d])"
    )),
    ("section", re.compile(
        r"(?:§|\b[Ss]ection)\s*(?P<sec>" + _SEC + r")(?P<des>" + _DESIGNATION + r")?"
    )),
    ("paragraph", re.compile(
        r"\b[Pp]aragraphs?\s+(?P<des>" + _DESIGNATION + _LIST_TAIL + r")"
        r"(?P<scope>\s+of\s+this\s+section)?"
    )),
    ("part_of_chapter", re.compile(
        r"\b[Pp]arts?\s+(?P<part>\d{3,4})(?:\s+of\s+this\s+chapter)?\b"
    )),
    ("this", re.compile(r"\bthis\s+(?P<scope>section|subpart|part|chapter)\b")),
    ("fr", re.compile(r"\b(?P<volume>\d{1,3})\s+FR\s+(?P<page>\d{1,6})\b")),
    ("doc_number", re.compile(
        r"\bFR\s+Doc\.?\s*(?:No\.?\s*)?(?P<number>(?:[A-Z]\d-)?\d{2,4}-\d{3,6})"
    )),
    ("rin", re.compile(r"\bRIN\s+(?P<rin>\d{4}-[A-Z]{2}\d{2})\b")),
    ("usc", re.compile(
        r"\b(?P<title>\d{1,2})\s+U\.\s?S\.\s?C\.\s+(?P<num>\d+[a-z]*(?:-\d+[a-z]*)?)"
        r"(?P<des>" + _DESIGNATION + r")?"
    )),
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Citation:
    kind: str  # CFR, RELATIVE, FR, DOC_NUMBER, RIN, USC
    text: str
    start: int
    end: int
    title: str | None = None
    part: str | None = None
    sections: tuple[str, ...] = ()  # "1010.230"; several for a list; (first, last) for a range
    is_range: bool = False
    designation: str | None = None  # "(b)(1)" or a list "(d)(1) and (2)"
    scope: str | None = None  # RELATIVE: "section" | "subpart" | "part" | "chapter"
    volume: int | None = None
    page: int | None = None
    number: str | None = None  # document number or RIN


def find_citations(text: str) -> list[Citation]:
    """Every citation in ``text``, in order, without overlaps (the longest form wins)."""
    found: list[Citation] = []
    taken: list[tuple[int, int]] = []
    for name, pattern in _PATTERNS:
        for match in pattern.finditer(text):
            start, end = match.span()
            if any(start < b and a < end for a, b in taken):
                continue
            citation = _build(name, match)
            if citation is not None:
                found.append(citation)
                taken.append((start, end))
    return sorted(found, key=lambda c: c.start)


def _build(name: str, match: re.Match[str]) -> Citation | None:
    text, start, end = match.group(0), match.start(), match.end()
    groups = match.groupdict()
    if name == "cfr_full":
        title, part, number = groups["title"], groups["part"], groups["num"]
        sections = (f"{part}.{number}",) if number else ()
        return Citation(CFR, text, start, end, title=title, part=part, sections=sections,
                        designation=groups["des"])  # fmt: skip
    if name == "section_range":
        first, last = groups["first"], groups["last"]
        return Citation(CFR, text, start, end, title="31", part=first.split(".")[0],
                        sections=(first, last), is_range=True)  # fmt: skip
    if name == "section_list":
        listed: tuple[str, ...] = tuple(re.findall(_SEC, groups["list"]))
        return Citation(CFR, text, start, end, title="31", part=listed[0].split(".")[0],
                        sections=listed)  # fmt: skip
    if name in ("section", "paragraph_of_section"):
        section = groups["sec"]
        return Citation(CFR, text, start, end, title="31", part=section.split(".")[0],
                        sections=(section,), designation=groups.get("des"))  # fmt: skip
    if name == "paragraph":
        return Citation(RELATIVE, text, start, end, scope="section", designation=groups["des"])
    if name == "part_of_chapter":
        return Citation(CFR, text, start, end, title="31", part=groups["part"])
    if name == "this":
        return Citation(RELATIVE, text, start, end, scope=groups["scope"])
    if name == "fr":
        return Citation(
            FR, text, start, end, volume=int(groups["volume"]), page=int(groups["page"])
        )
    if name == "doc_number":
        return Citation(DOC_NUMBER, text, start, end, number=groups["number"])
    if name == "rin":
        return Citation(RIN, text, start, end, number=groups["rin"])
    if name == "statute_paragraph":
        return Citation(STATUTE, text, start, end)
    if name == "usc":
        return Citation(USC, text, start, end, title=groups["title"], sections=(groups["num"],),
                        designation=groups["des"])  # fmt: skip
    return None


# -- resolution -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Candidate:
    """A place a citation may point to: a section (``path`` None) or a paragraph, a part, or a
    Federal Register document."""

    target: str  # "31 CFR 1010.230", "31 CFR part 1010", "fr:2022-21020"
    section: str | None
    path: str | None
    score: float
    reason: str


@dataclass(frozen=True, slots=True)
class Pages:
    """A Federal Register document's citation range: ``volume FR first``..``last``."""

    doc_id: str
    volume: int
    first: int
    last: int


@dataclass(slots=True)
class Corpus:
    """What the resolver may point to."""

    sections: Collection[str]  # sections of Chapter X in the corpus
    parts: Collection[str]  # Chapter X parts
    paths: Callable[[str], Collection[str] | None] = lambda _: None  # paragraphs of a section
    documents: Collection[str] = ()  # Federal Register document ids ("fr:2022-21020")
    pages: Sequence[Pages] = field(default_factory=tuple)
    subpart_of: Callable[[str], str | None] = lambda _: None  # "1010.230" → "D"


def _section_target(section: str) -> str:
    return f"31 CFR {section}"


def _readings(
    designation: str, context: Sequence[str], *, relative: bool
) -> list[tuple[list[str], float, str]]:
    """The ways to read a designation, best first: from the section (when its first label can
    be a top-level paragraph), then, in a relative reference, under each enclosing paragraph of
    the citing one whose level the first label fits, nearest first ("paragraph (1)" inside
    (c)(2)(xix)(C) may be (c)(2)(xix)(C)(1) or (c)(1))."""
    runs = re.findall(_DESIGNATION, designation)
    first = labels(runs[0]) if runs else ()
    if not first:
        return []
    found: list[tuple[list[str], float, str]] = []
    if LEVEL_STYLES[0] in styles(first[0]):
        with contextlib.suppress(DesignationError):
            found.append(([path_text(p) for p in expand(designation)], 1.0, "a full designation"))
    if relative and len(first) < 4:
        score = 0.9
        for depth in range(min(len(context), len(LEVEL_STYLES) - 1), 0, -1):
            if LEVEL_STYLES[depth] not in styles(first[0]):
                continue
            prefix = tuple(context[:depth])
            with contextlib.suppress(DesignationError):
                paths = [path_text((*prefix, *p)) for p in expand(designation, offset=depth)]
                where = (
                    "under the citing paragraph"
                    if depth == len(context)
                    else (f"beside (a level up from) the citing paragraph, at level {depth + 1}")
                )
                found.append((paths, score, where))
                score = round(score - 0.2, 2) if score > 0.3 else score
    return found


def _paragraph_candidates(
    section: str, designation: str, context: Sequence[str], corpus: Corpus, *, relative: bool
) -> list[Candidate]:
    """Candidates from every reading. A reading whose paragraphs the section has is kept; one
    that names a paragraph the section lacks is kept, scored down, only when no reading names
    paragraphs it has (then it is the evidence of a stale or mistaken reference)."""
    known = corpus.paths(section)
    readings = _readings(designation, context, relative=relative)
    if known is not None:
        complete = [r for r in readings if all(path in known for path in r[0])]
        if complete:
            readings = complete
    found: list[Candidate] = []
    seen: set[str] = set()
    for paths, score, why in readings:
        for path in paths:
            if path in seen:
                continue
            seen.add(path)
            target = _section_target(section) + _designation(path)
            if known is not None and path not in known:
                why_not = f"{why}; no such paragraph"
                found.append(Candidate(target, section, path, round(score * 0.4, 2), why_not))
            else:
                found.append(Candidate(target, section, path, score, why))
    return found


def _designation(path: str) -> str:
    return "".join(f"({label})" for label in path.split("/"))


def resolve(
    citation: Citation,
    corpus: Corpus,
    *,
    citing_section: str | None = None,
    citing_path: str | None = None,
) -> tuple[list[Candidate], str]:
    """Candidates for a citation, best first, and a note when there are none."""
    candidates, note = _resolve(citation, corpus, citing_section, citing_path)
    return sorted(candidates, key=lambda c: (-c.score, c.target)), note


def _resolve(
    citation: Citation, corpus: Corpus, citing_section: str | None, citing_path: str | None
) -> tuple[list[Candidate], str]:
    context = tuple(p for p in (citing_path or "").split("/") if p)
    if citation.kind == USC:
        return [], "the United States Code is outside the corpus"
    if citation.kind == STATUTE:
        return [], "a statute is outside the corpus"
    if citation.kind == RIN:
        return [], "regulation identifier numbers are not in the catalog"
    if citation.kind == DOC_NUMBER:
        doc_id = f"fr:{citation.number}"
        if doc_id in corpus.documents:
            return [Candidate(doc_id, None, None, 1.0, "document number in the corpus")], ""
        return [], f"{doc_id} is not in the corpus"
    if citation.kind == FR:
        page = citation.page or 0
        hits = [
            p for p in corpus.pages if p.volume == citation.volume and p.first <= page <= p.last
        ]
        found = [Candidate(p.doc_id, None, None, 1.0 if citation.page == p.first else 0.9,
                           "first page" if citation.page == p.first else "a page inside it")
                 for p in hits]  # fmt: skip
        return found, "" if found else f"{citation.text} is in no document of the corpus"
    if citation.kind == RELATIVE:
        return _relative(citation, corpus, citing_section, context)
    return _cfr(citation, corpus, context)


def _relative(
    citation: Citation, corpus: Corpus, citing_section: str | None, context: Sequence[str]
) -> tuple[list[Candidate], str]:
    if citing_section is None:
        return [], "a relative reference needs the citing section"
    part = citing_section.split(".")[0]
    if citation.scope == "section" and citation.designation:
        found = _paragraph_candidates(
            citing_section, citation.designation, context, corpus, relative=True
        )
        return found, "" if found else f"cannot read {citation.designation!r}"
    if citation.scope == "section":
        return [Candidate(_section_target(citing_section), citing_section, None, 1.0,
                          "the citing section")], ""  # fmt: skip
    if citation.scope == "part":
        return [Candidate(f"31 CFR part {part}", None, None, 1.0, "the citing part")], ""
    if citation.scope == "subpart":
        subpart = corpus.subpart_of(citing_section)
        if subpart is None:
            return [], "the citing section's subpart is unknown"
        return [Candidate(f"31 CFR part {part} subpart {subpart}", None, None, 1.0,
                          "the citing subpart")], ""  # fmt: skip
    return [Candidate("31 CFR chapter X", None, None, 1.0, "the citing chapter")], ""


def _cfr(citation: Citation, corpus: Corpus, context: Sequence[str]) -> tuple[list[Candidate], str]:
    if citation.title not in (None, "31"):
        return [], f"title {citation.title} of the CFR is outside the corpus"
    if not citation.sections:
        if citation.part in corpus.parts:
            return [
                Candidate(f"31 CFR part {citation.part}", None, None, 1.0, "a Chapter X part")
            ], ""
        return [], f"part {citation.part} is outside 31 CFR Chapter X"
    sections: Iterable[str] = citation.sections
    if citation.is_range:
        first, last = citation.sections
        low, high = _section_key(first), _section_key(last)
        sections = sorted((s for s in corpus.sections if low <= _section_key(s) <= high),
                          key=_section_key)  # fmt: skip
    found: list[Candidate] = []
    notes: list[str] = []
    for section in sections:
        if section not in corpus.sections:
            if section.split(".")[0] in corpus.parts:
                found.append(Candidate(_section_target(section), section, None, 0.3,
                                       "a Chapter X section the corpus does not have"))  # fmt: skip
            else:
                notes.append(f"§ {section} is outside 31 CFR Chapter X")
            continue
        if citation.designation and not citation.is_range:
            found += _paragraph_candidates(
                section, citation.designation, (), corpus, relative=False
            )
        else:
            found.append(Candidate(_section_target(section), section, None, 1.0, "a section"))
    return found, "; ".join(notes)


def _section_key(section: str) -> tuple[int, int, str]:
    part, _, number = section.partition(".")
    digits = re.match(r"\d+", number)
    return int(part), int(digits.group(0)) if digits else 0, number
