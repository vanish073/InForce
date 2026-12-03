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
from inforce.tools.read import ReadContext, citation
from inforce.verify.numbers import missing

QUOTE_MIN = 8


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
    quotes where the regulation has plain ones, and the reverse."""
    return normalize_text(text).translate(_ASCII).lower()


# -- claims ---------------------------------------------------------------------------------------

_ABBREVIATIONS = ("u.s.", "e.g.", "i.e.", "c.f.r.", "u.s.c.", "no.", "sec.", "fed.", "reg.",
                  "inc.", "corp.", "co.", "etc.", "vs.", "jan.", "feb.", "mar.", "apr.", "jun.",
                  "jul.", "aug.", "sept.", "sep.", "oct.", "nov.", "dec.")  # fmt: skip


def claims(answer: str) -> list[str]:
    """An answer's sentences: the claims the verifier checks one by one."""
    text = " ".join(answer.split())
    sentences, start = [], 0
    for match in re.finditer(r"[.!?](?=\s+[A-Z(\"'§$0-9])", text):
        end = match.end()
        candidate = text[start:end]
        tail = candidate.lower().rsplit(" ", 1)[-1]
        if tail in _ABBREVIATIONS or re.search(r"\b[A-Z]\.$", candidate):
            continue  # "U.S." or an initial: not the end of a sentence
        sentences.append(candidate.strip())
        start = end
    sentences.append(text[start:].strip())
    return [s for s in sentences if len(s) > 3]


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


@dataclass(frozen=True, slots=True)
class Source:
    citation: str
    text: str


class Verifier:
    def __init__(self, gateway: Gateway | None, *, route: str = "small") -> None:
        """``gateway`` None: Gates A and B only, and every claim's Gate C label is SUPPORTED
        unchecked (``checked_by_model`` false) — the deterministic gates alone."""
        self.gateway = gateway
        self.route = route

    def support(self, claim: str, sources: list[Source]) -> tuple[str, str, str, bool]:
        """Gate C for one claim: (label, quote, reason, quote_failed)."""
        assert self.gateway is not None
        text = "\n\n".join(f"[{s.citation}]\n{s.text}" for s in sources)
        prompt = f"Claim: {claim}\n\nRegulation text:\n{text}"
        request = Request(route=self.route, system=SYSTEM, tools=(VERDICT_TOOL,),
                          messages=(Message(role="user", text=prompt),))  # fmt: skip
        response = self.gateway.call(request)
        verdict = next((c.input for c in response.tool_calls if c.name == VERDICT), None)
        if verdict is None or str(verdict.get("label")) not in [str(lb) for lb in Label]:
            return str(Label.UNSUPPORTED), "", "the verifier gave no verdict", False
        label, quote = str(verdict["label"]), str(verdict.get("quote") or "")
        reason = str(verdict.get("reason") or "")
        if label != Label.UNSUPPORTED:
            found = len(quote.strip()) >= QUOTE_MIN and any(
                fold(quote) in fold(s.text) for s in sources
            )
            if not found:
                return str(Label.UNSUPPORTED), quote, reason, True
        return label, quote, reason, False

    def check_claim(
        self, claim: str, sources: list[Source], *, quantities_of: str | None = None
    ) -> ClaimCheck:
        """``quantities_of``: the part of the claim whose amounts and dates Gate B checks (all of
        it by default; the evaluation passes the answer of a question-and-answer claim)."""
        checked = claim if quantities_of is None else quantities_of
        gaps = [f"{unit}:{value}" for unit, value in missing(checked, [s.text for s in sources])]
        if self.gateway is None:
            return ClaimCheck(claim, gaps, str(Label.SUPPORTED), "", "", False, False)
        label, quote, reason, failed = self.support(claim, sources)
        return ClaimCheck(claim, gaps, label, quote, reason, failed)

    def check(self, answer: str, clause_ids: list[str], reader: ReadContext, as_of: date) -> Report:
        corpus = reader.corpus
        stale, sources = [], []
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
        report = Report(stale)
        for claim in claims(answer):
            report.claims.append(self.check_claim(claim, sources))
        return report
