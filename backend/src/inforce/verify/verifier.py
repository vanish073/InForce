"""The verifier (DESIGN §13): a separate pass with its own prompt and no access to the agent's
reasoning. It sees each claim of an answer and the text of the clauses the answer cites.

* **Gate A, citation validity** (deterministic): every cited clause exists and is in force on the
  question's ``as_of``, as known on its ``known_at``. A failure is ``STALE_CITATION``.
* **Gate B, numbers and dates** (deterministic): every amount, percentage, period and date in a
  claim appears in a cited clause (``verify.numbers``).
* **Gate C, support** (the small model): each claim is labelled SUPPORTED, PARTIAL, UNSUPPORTED or
  CONTRADICTED, with the quote that decides it. A quote that is not in the cited text (after
  folding spaces, hyphens and quote marks) turns the label into UNSUPPORTED: a model can claim
  support, but it cannot fake a substring.

A claim passes when Gate B finds nothing missing and Gate C says SUPPORTED or PARTIAL; an answer
passes when Gate A passes and every claim does. The answer's citations belong to the whole answer
(``submit_answer`` cites per answer), so each claim is checked against all of them.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date
from enum import StrEnum
from typing import Any

from inforce.domain.ids import normalize_text
from inforce.domain.timeline import ValidityStatus
from inforce.llm.gateway import Gateway
from inforce.llm.types import Message, Request, ToolSpec
from inforce.tools.models import FetchClauseInput
from inforce.tools.read import ReadContext, citation, fetch_clause
from inforce.verify.numbers import missing

QUOTE_MIN = 8
SOURCES_CHARS = 9000  # subparagraph text shown with an answer's cited clauses, in all
SUBPARAGRAPH_FLOOR = 1500  # but at least this much for each cited clause


class Label(StrEnum):
    SUPPORTED = "SUPPORTED"
    PARTIAL = "PARTIAL"
    UNSUPPORTED = "UNSUPPORTED"
    CONTRADICTED = "CONTRADICTED"


PASSING = (Label.SUPPORTED, Label.PARTIAL)

_ASCII = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2018": "'",
                        "\u2019": "'", "\u201c": '"', "\u201d": '"'})  # fmt: skip


def fold(text: str) -> str:
    """Text for substring checks: models write odd spaces (U+202F), non-breaking hyphens and curly
    quotes where the regulation has plain ones, and the reverse; and they hyphenate compounds the
    regulation writes open ("legal-entity customer", "full-time") or the reverse, so a hyphen
    folds to a space."""
    folded = normalize_text(text).translate(_ASCII).lower().replace("-", " ")
    return " ".join(folded.split())


# Where a quote may jump: an ellipsis, a semicolon between list items, a line break, or the end
# of a sentence (models quote two sentences of a clause that are not next to each other).
_PIECES = re.compile(r"\s*(?:\.\.\.|\u2026|;|\n)\s*|(?<=[.!?])\s+(?=[A-Z])")


def quoted(quote: str, texts: list[str]) -> bool:
    """Whether ``quote`` is copied from ``texts``. A quote may run through a list's items, which
    models join with "; " or elide with "...", or join two of a clause's sentences: each piece must
    be in the text, in any of them (or across two that follow each other), and together they must
    be long enough to prove anything."""
    haystack = fold(" ".join(texts))
    pieces = [fold(p).strip().rstrip(".!?").strip() for p in _PIECES.split(quote) if p]
    pieces = [p for p in pieces if len(p) >= 3]
    if not pieces or max(len(p) for p in pieces) < QUOTE_MIN:
        return False
    return all(p in haystack for p in pieces)


# -- claims ---------------------------------------------------------------------------------------

_ABBREVIATIONS = ("u.s.", "e.g.", "i.e.", "c.f.r.", "u.s.c.", "no.", "sec.", "fed.", "reg.",
                  "inc.", "corp.", "co.", "etc.", "vs.", "jan.", "feb.", "mar.", "apr.", "jun.",
                  "jul.", "aug.", "sept.", "sep.", "oct.", "nov.", "dec.")  # fmt: skip


# A reference to the regulation: "§ 1010.955(b)(5)(i)", "31 CFR 1010.230(b)", "(ii)".
_REFERENCE = re.compile(
    r"(?i)(?:\d+\s*c\.?\s*f\.?\s*r\.?\s*(?:part\s*)?|§+\s*|¶+\s*)?"
    r"\d+(?:\.\d+)?(?:\([0-9a-z]+\))*"
    r"|\((?:[0-9]{1,3}|[a-z]{1,5}|[A-Z])\)"
)
_REFERENCE_WORDS = frozenset(
    [
        "see",
        "also",
        "and",
        "or",
        "cf",
        "of",
        "at",
        "under",
        "section",
        "sections",
        "paragraph",
        "paragraphs",
        "part",
        "cfr",
        "id",
    ]
)


def _reference_only(sentence: str) -> bool:
    """Whether a sentence only points at provisions ("(See § 1010.955(b)(5)(i) and (ii)).") and
    so states nothing a clause could support or contradict."""
    words = re.findall(r"[A-Za-z]+", _REFERENCE.sub(" ", sentence))
    return all(w.lower() in _REFERENCE_WORDS for w in words)


# A list item's marker at the start of a line: "1.", "2)", "(a)", "iv.", "-", "*", "•".
_ITEM = re.compile(r"^\s*(?:[-*\u2022]|\(?(?:\d{1,2}|[a-z]|[ivx]{1,4})[.)])\s+")


def _sentences(block: str) -> list[str]:
    text = " ".join(block.split())
    sentences, start = [], 0
    for match in re.finditer(r"[.!?](?=\s+[A-Z(\"'§$0-9])", text):
        end = match.end()
        candidate = text[start:end]
        tail = candidate.lower().rsplit(" ", 1)[-1]
        if tail in _ABBREVIATIONS or re.search(r"\b[A-Z]\.$", candidate):
            continue  # "U.S." or an initial: not the end of a sentence
        if re.search(r"(?:^|:)\s*\(?\d{1,2}[.)]$", candidate):
            continue  # "to: 1." or a bare "2.": a list item's number, not a sentence
        sentences.append(_ITEM.sub("", candidate.strip()))
        start = end
    sentences.append(_ITEM.sub("", text[start:].strip()))
    return [re.sub(r":\s*\(?\d{1,2}[.)]\s+", ": ", s) for s in sentences if s]


def claims(answer: str) -> list[str]:
    """An answer's sentences: the claims the verifier checks one by one. Each list item starts
    a claim of its own, without its number, and a lead-in ending in a colon ("The rule requires
    covered institutions to:") is read with the first item, since alone it says nothing."""
    blocks: list[str] = []
    for line in answer.splitlines():
        item = _ITEM.match(line)
        if item:
            blocks.append(line[item.end() :])
        elif not blocks or not line.strip() or not blocks[-1].strip():
            blocks.append(line)  # a paragraph starts a block
        else:
            blocks[-1] += " " + line  # a line wrapped inside a sentence
    sentences = [s for block in blocks for s in _sentences(block)]
    merged: list[str] = []
    for sentence in sentences:
        if merged and re.fullmatch(r"(?i)(?:yes|no)\W*", merged[-1]):
            merged[-1] = f"{merged[-1]} {sentence}"  # "Yes." says nothing a clause can support
        elif merged and merged[-1].endswith(":"):
            merged[-1] = f"{merged[-1]} {sentence}"  # a lead-in, read with its first item
        else:
            merged.append(sentence)
    return [s for s in merged if len(s) > 3 and not _reference_only(s)]


# -- results --------------------------------------------------------------------------------------


@dataclass(slots=True)
class ClaimCheck:
    text: str
    missing: list[str]  # Gate B: quantities no cited clause states, as "unit:value"
    label: str  # Gate C
    quote: str
    reason: str
    quote_failed: bool = False  # the model's quote was not in the text: label forced UNSUPPORTED
    checked_by_model: bool = True

    @property
    def ok(self) -> bool:
        return not self.missing and self.label in PASSING


@dataclass(slots=True)
class Report:
    stale: list[str]  # Gate A: cited clauses not in force on as_of
    claims: list[ClaimCheck] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.stale and all(c.ok for c in self.claims)

    def failures(self) -> list[str]:
        """What failed, in words the agent (and a person) can act on."""
        out = [f"STALE_CITATION: {c} is not in force on the question's date" for c in self.stale]
        for claim in self.claims:
            if claim.missing:
                out.append(f'"{claim.text}": no cited clause states {", ".join(claim.missing)}')
            if claim.label not in PASSING:
                why = " (its quote is not in the cited text)" if claim.quote_failed else ""
                out.append(f'"{claim.text}": {claim.label}{why}: {claim.reason}')
        return out

    def to_json(self) -> dict[str, Any]:
        return {"stale": list(self.stale), "claims": [asdict(c) for c in self.claims],
                "ok": self.ok}  # fmt: skip

    @classmethod
    def from_json(cls, body: dict[str, Any]) -> Report:
        return cls(list(body["stale"]), [ClaimCheck(**c) for c in body["claims"]])


# -- Gate C ---------------------------------------------------------------------------------------

VERDICT = "verdict"
VERDICT_TOOL = ToolSpec(
    VERDICT,
    "Record whether the regulation text supports the claim.",
    {
        "type": "object",
        "properties": {
            "label": {"type": "string", "enum": [str(label) for label in Label]},
            "quote": {"type": "string", "description": "Words copied exactly from the text."},
            "reason": {"type": "string", "description": "One short sentence."},
        },
        "required": ["label", "quote", "reason"],
        "additionalProperties": False,
    },
)
SYSTEM = """\
You check one claim against the regulation text you are given. Use only that text, never what \
you know about the law. Call the verdict tool once:
- SUPPORTED: the text states everything the claim says.
- PARTIAL: the text states part of the claim, and nothing in it contradicts the rest.
- UNSUPPORTED: the text does not state the claim.
- CONTRADICTED: the text states something that conflicts with the claim.
quote: for SUPPORTED, PARTIAL and CONTRADICTED, copy word for word the phrase of the text that \
decides it; for UNSUPPORTED, leave it empty. reason: one short sentence."""

# Added to the prompt when the first reply held no verdict: a small model can spend its whole
# output limit on reasoning and be cut off before the call.
AT_ONCE = ("Call the verdict tool now. Keep any reasoning to one or two sentences: a longer reply "
           "is cut off before the verdict.")  # fmt: skip


@dataclass(frozen=True, slots=True)
class Source:
    citation: str
    text: str  # as the model reads it (with the subparagraphs' citations)
    # The regulation's own words, in document order, for quote checks: a quote may run from a
    # lead-in into its items ("Any entity that is: A corporation, …"), which ``text`` interrupts
    # with citations. Empty: ``text`` is the clause's own words.
    parts: tuple[str, ...] = ()

    def words(self) -> list[str]:
        return list(self.parts) or [self.text]


class Verifier:
    def __init__(self, gateway: Gateway | None, *, route: str = "small") -> None:
        """``gateway`` None: Gates A and B only, and every claim's Gate C label is SUPPORTED
        unchecked (``checked_by_model`` false) — the deterministic gates alone."""
        self.gateway = gateway
        self.route = route

    def _verdict(self, prompt: str) -> dict[str, Any] | None:
        """The model's verdict, or None when its reply holds none with a known label."""
        assert self.gateway is not None
        request = Request(route=self.route, system=SYSTEM, tools=(VERDICT_TOOL,),
                          messages=(Message(role="user", text=prompt),))  # fmt: skip
        response = self.gateway.call(request)
        verdict = next((c.input for c in response.tool_calls if c.name == VERDICT), None)
        if verdict is None or str(verdict.get("label")) not in [str(lb) for lb in Label]:
            return None
        return verdict

    def support(self, claim: str, sources: list[Source]) -> tuple[str, str, str, bool]:
        """Gate C for one claim: (label, quote, reason, quote_failed)."""
        assert self.gateway is not None
        text = "\n\n".join(f"[{s.citation}]\n{s.text}" for s in sources)
        prompt = f"Claim: {claim}\n\nRegulation text:\n{text}"
        verdict = self._verdict(prompt) or self._verdict(f"{prompt}\n\n{AT_ONCE}")
        if verdict is None:
            return str(Label.UNSUPPORTED), "", "the verifier gave no verdict", False
        label, quote = str(verdict["label"]), str(verdict.get("quote") or "")
        reason = str(verdict.get("reason") or "")
        # A quote may join sentences of two cited clauses ("… (d)(4)(i). United States persons
        # are exempt …"): each piece is checked against all the cited text.
        if label != Label.UNSUPPORTED and not quoted(
            quote, [w for s in sources for w in s.words()]
        ):
            return str(Label.UNSUPPORTED), quote, reason, True
        return label, quote, reason, False

    def check_claim(
        self,
        claim: str,
        sources: list[Source],
        *,
        quantities_of: str | None = None,
        as_of: date | None = None,
    ) -> ClaimCheck:
        """``quantities_of``: the part of the claim whose amounts and dates Gate B checks (all of
        it by default; the evaluation passes the answer of a question-and-answer claim).
        ``as_of``: the question's date, which an answer may restate ("As of September 2, 2025,
        …") though no clause states it."""
        checked = claim if quantities_of is None else quantities_of
        known = {("date", as_of.isoformat())} if as_of is not None else set()
        gaps = [f"{unit}:{value}" for unit, value in missing(checked, [s.text for s in sources])
                if (unit, value) not in known]  # fmt: skip
        if self.gateway is None:
            return ClaimCheck(claim, gaps, str(Label.SUPPORTED), "", "", False, False)
        label, quote, reason, failed = self.support(claim, sources)
        return ClaimCheck(claim, gaps, label, quote, reason, failed)

    def check(self, answer: str, clause_ids: list[str], reader: ReadContext, as_of: date) -> Report:
        corpus = reader.corpus
        stale, sources = [], []
        # Subparagraph text per cited clause, so a claim's prompt stays inside a free tier's
        # request limit however many clauses an answer cites (each clause's own text is whole).
        room = max(SUBPARAGRAPH_FLOOR, SOURCES_CHARS // max(1, len(set(clause_ids))))
        for clause_id in dict.fromkeys(clause_ids):
            position = corpus.position.get(clause_id)
            if position is None:
                stale.append(clause_id)
                continue
            clause = corpus.clauses[position]
            cited = citation(clause.section, clause.path)
            if clause.status(as_of, reader.known_at) is not ValidityStatus.IN_FORCE:
                stale.append(cited)
                sources.append(Source(cited, clause.text))
                continue
            sources.append(_in_context(reader, clause_id, as_of, room))
        report = Report(stale)
        for claim in claims(answer):
            report.claims.append(self.check_claim(claim, sources, as_of=as_of))
        return report


def _in_context(reader: ReadContext, clause_id: str, as_of: date, room: int) -> Source:
    """A cited clause as the agent read it: the lead-ins of the paragraphs around it ("beneficial
    owner means each of the following:"), its text, and its subparagraphs, up to ``room``
    characters of them."""
    view = fetch_clause(reader, FetchClauseInput(clause_id=clause_id, as_of=as_of))
    lines = [f"(within {c.citation}: {c.text})" for c in view.context]
    parts = [c.text for c in view.context]
    lines.append(view.text)
    parts.append(view.text)
    for part in view.subparagraphs:
        line = f"{part.citation}: {part.text}"
        if not part.text or len(line) > room:
            continue
        lines.append(line)
        parts.append(part.text)
        room -= len(line)
    return Source(view.citation, "\n".join(lines), tuple(parts))
