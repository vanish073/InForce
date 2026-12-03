"""The verifier's own evaluation (DESIGN §13, EVALUATION §7).

**The set** (``build``): (claim, clause) pairs whose right label is known by construction, so no
model labels them.

* ``true``: a gold fact, stated as a sentence, with the eCFR clause its evidence quotes: it must
  pass.
* ``number``, ``date``: the same claim with one amount, percentage, period or date changed.
* ``negation``: the same claim with its modal negated ("must" → "need not").
* ``entity``: the same claim about another kind of institution, one the clause never names.
* ``sibling``: the true claim cited to another paragraph of the same section that states none of
  its values.

Every perturbed pair must fail. The set is capped (EVALUATION §7: about 150) by taking the true
pairs and then perturbations round-robin across kinds, deterministically, and it is committed
(``eval/verifier/pairs.jsonl``) with the clause text in it, so the evaluation replays anywhere.

**The metrics** (``evaluate``): a pair is *flagged* when the verifier fails it. Precision and recall
are for flagging (the positive class is "should fail"), overall and per kind, for the
deterministic Gate B alone and for Gates B and C together; plus how often the model's quote was not
in the text (a claimed label downgraded to UNSUPPORTED).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from inforce.eval.gold import Task, parse_ref, ref_text
from inforce.eval.labels import Labels, norm
from inforce.verify.numbers import quantities
from inforce.verify.verifier import Label, Source, Verifier

CAP = 150
KINDS = ("number", "negation", "sibling", "entity", "date")
NEGATIONS = (
    (r"\bmust not\b", "must"), (r"\bmust\b", "need not"), (r"\bshall not\b", "shall"),
    (r"\bshall\b", "shall not"), (r"\bis required\b", "is not required"),
    (r"\bare required\b", "are not required"), (r"\bmay not\b", "may"), (r"\bmay\b", "may not"),
    (r"\bdoes not\b", "does"), (r"\bis not\b", "is"), (r"\bare not\b", "are"),
    (r"\bis\b", "is not"), (r"\bare\b", "are not"), (r"^no(?=[;,])", "yes"),
)  # fmt: skip
# Swaps between kinds of institution that do not include each other. Never "financial
# institution" → a kind of it: a casino *is* a financial institution (31 CFR 1010.100(t)), so the
# swapped claim would still be true (Shift 11 found two such pairs labelled wrongly).
ENTITIES = (
    ("money services business", "casino"), ("reporting company", "casino"),
    ("broker-dealer", "casino"), ("insurance company", "casino"),
    ("casino", "insurance company"), ("bank", "casino"),
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Pair:
    id: str
    kind: str  # true | number | date | negation | entity | sibling
    question: str
    answer: str  # a gold fact (or its perturbation); Gate B checks this part
    citation: str  # the eCFR reference the clause text comes from
    clause: str
    should_pass: bool

    @property
    def claim(self) -> str:
        """The claim the verifier reads: the question and its answer (many gold facts are only
        meaningful as the answer to their question, "Within 15 days.")."""
        return f"{self.question} {self.answer}"


def _sentence(fact: str) -> str:
    text = " ".join(fact.split())
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "?", "!")) else text + "."


def _bump(value: str, unit: str) -> str:
    """A different value of the same unit, plainly wrong."""
    number = float(value.replace(",", ""))
    if unit == "usd":
        bumped = number * 2
    elif unit == "percent":
        bumped = number + 10 if number < 50 else number - 10
    else:
        bumped = number * 2 if number < 100 else number + 1
    return f"{bumped:,.0f}" if bumped == int(bumped) else f"{bumped:,}"


def _change_number(claim: str) -> str | None:
    """The claim with its first amount, percentage or period changed (not a date)."""
    for match in re.finditer(r"\$?\d[\d,]*(?:\.\d+)?", claim):
        token = match.group()
        found = quantities(claim[max(0, match.start() - 1) : match.end() + 25])
        units = {u for u, _ in found if u != "date"}
        if not units or re.fullmatch(r"\d{4}", token.lstrip("$")):
            continue
        unit = sorted(units)[0]
        new = ("$" if token.startswith("$") else "") + _bump(token.lstrip("$"), unit)
        return claim[: match.start()] + new + claim[match.end() :]
    return None


def _change_date(claim: str) -> str | None:
    match = re.search(r"\b(19|20)(\d{2})\b", claim)
    if match is None or not any(u == "date" for u, _ in quantities(claim)):
        return None
    year = str(int(match.group()) + 1)
    return claim[: match.start()] + year + claim[match.end() :]


def _negate(claim: str) -> str | None:
    for pattern, replacement in NEGATIONS:
        match = re.search(pattern, claim, flags=re.I)
        if match:
            return claim[: match.start()] + replacement + claim[match.end() :]
    return None


def _swap_entity(claim: str, clause: str) -> str | None:
    lowered = clause.lower()
    for source, target in ENTITIES:
        match = re.search(rf"\b{re.escape(source)}s?\b", claim, flags=re.I)
        if match and target not in lowered:
            return claim[: match.start()] + target + claim[match.end() :]
    return None


def _sibling(labels: Labels, ref: str, as_of: Any, values: Sequence[str]) -> tuple[str, str] | None:
    """Another paragraph of the same section, in force then, stating none of the fact's values."""
    section, _, path = parse_ref(ref)
    version = labels.version_on(section, as_of)
    if version is None:
        return None
    wanted = [norm(v) for v in values]
    for other, text in version.clauses.items():
        if other == path or len(text) < 60 or any(w in text for w in wanted):
            continue
        if path and (other.startswith(path + "/") or path.startswith(other + "/")):
            continue  # a parent or child holds the same words
        return f"ecfr:31/{section}#{other}", text
    return None


def build(tasks: Iterable[Task], labels: Labels, cap: int = CAP) -> list[Pair]:
    base: list[tuple[Pair, Any, list[str]]] = []
    seen: set[tuple[str, str, str]] = set()
    for task in tasks:
        for index, question in enumerate(task.questions()):
            if question.expected_outcome != "answer":
                continue
            for number, fact in enumerate(question.must_include):
                values = [norm(v) for v in fact.values]
                evidence = next((e for e in question.evidence
                                 if all(v in norm(e.quote) for v in values)), None)  # fmt: skip
                if evidence is None:
                    continue
                text = ref_text(labels, evidence.clause, question.as_of)
                answer = _sentence(fact.fact)
                if not text or (task.question, answer, evidence.clause) in seen:
                    continue
                seen.add((task.question, answer, evidence.clause))
                pair = Pair(f"{task.id}/{index}/{number}", "true", task.question, answer,
                            evidence.clause, text, True)  # fmt: skip
                base.append((pair, question.as_of, list(fact.values)))
    variants: dict[str, list[Pair]] = {kind: [] for kind in KINDS}
    for pair, as_of, values in base:
        made = {
            "number": _change_number(pair.answer),
            "date": _change_date(pair.answer),
            "negation": _negate(pair.answer),
            "entity": _swap_entity(pair.answer, pair.clause),
        }
        for kind, changed in made.items():
            if changed is not None and changed != pair.answer:
                variants[kind].append(Pair(f"{pair.id}/{kind}", kind, pair.question, changed,
                                           pair.citation, pair.clause, False))  # fmt: skip
        sibling = _sibling(labels, pair.citation, as_of, values)
        if sibling is not None:
            cited, text = sibling
            variants["sibling"].append(Pair(f"{pair.id}/sibling", "sibling", pair.question,
                                            pair.answer, cited, text, False))  # fmt: skip
    pairs = [p for p, _, _ in base]
    queues = {kind: list(found) for kind, found in variants.items()}
    while len(pairs) < cap and any(queues.values()):
        for kind in KINDS:
            if queues[kind] and len(pairs) < cap:
                pairs.append(queues[kind].pop(0))
    return pairs


def save(pairs: Sequence[Pair], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(asdict(p), ensure_ascii=False, sort_keys=True) for p in pairs]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def load(path: Path) -> list[Pair]:
    rows = path.read_text(encoding="utf-8").splitlines()
    return [Pair(**json.loads(line)) for line in rows if line.strip()]


# -- evaluation -----------------------------------------------------------------------------------


def _scores(flagged: Sequence[bool], should_fail: Sequence[bool]) -> dict[str, Any]:
    tp = sum(f and s for f, s in zip(flagged, should_fail, strict=True))
    fp = sum(f and not s for f, s in zip(flagged, should_fail, strict=True))
    fn = sum((not f) and s for f, s in zip(flagged, should_fail, strict=True))
    return {
        "flagged": sum(flagged),
        "precision": round(tp / (tp + fp), 4) if tp + fp else None,
        "recall": round(tp / (tp + fn), 4) if tp + fn else None,
    }


def evaluate(pairs: Sequence[Pair], verifier: Verifier) -> dict[str, Any]:
    rows = []
    for pair in pairs:
        check = verifier.check_claim(pair.claim, [Source(pair.citation, pair.clause)],
                                     quantities_of=pair.answer)  # fmt: skip
        rows.append({
            "id": pair.id, "kind": pair.kind, "should_pass": pair.should_pass,
            "missing": check.missing, "label": check.label, "quote_failed": check.quote_failed,
            "passed": check.ok, "gate_b_passed": not check.missing,
        })  # fmt: skip
    should_fail = [not r["should_pass"] for r in rows]
    kinds = ["true", *KINDS]
    summary: dict[str, Any] = {
        "pairs": len(rows),
        "by_kind": {k: sum(1 for r in rows if r["kind"] == k) for k in kinds},
        "gates_b_and_c": _scores([not r["passed"] for r in rows], should_fail),
        "gate_b_only": _scores([not r["gate_b_passed"] for r in rows], should_fail),
        "true_claims_passed": sum(r["passed"] for r in rows if r["should_pass"]),
        "recall_by_kind": {},
        "labels": {str(lb): sum(1 for r in rows if r["label"] == lb) for lb in Label},
        "quote_failed": sum(r["quote_failed"] for r in rows),
    }
    for kind in KINDS:
        chosen = [r for r in rows if r["kind"] == kind]
        if chosen:
            summary["recall_by_kind"][kind] = round(
                sum(not r["passed"] for r in chosen) / len(chosen), 4
            )
    return {"summary": summary, "results": rows}


def markdown(report: dict[str, Any]) -> str:
    s = report["summary"]

    def pct(value: Any) -> str:
        return "n/a" if value is None else f"{100 * value:.1f}%"

    both, alone = s["gates_b_and_c"], s["gate_b_only"]
    true = s["by_kind"]["true"]
    lines = [
        "# Verifier evaluation", "",
        f"Measured on {report['date']} (commit `{report['git_sha']}`) with {report['llm']} on "
        f"{s['pairs']} (claim, clause) pairs: {true} true claims from the gold set and "
        f"{s['pairs'] - true} perturbations whose right label is known by construction "
        "(EVALUATION §7). A pair is flagged when the verifier fails it; precision and recall are "
        "for flagging.", "",
        "| Gates | Flagged | Precision | Recall |", "|---|---|---|---|",
        f"| B only (deterministic) | {alone['flagged']} | {pct(alone['precision'])} | "
        f"{pct(alone['recall'])} |",
        f"| B and C (with the model) | {both['flagged']} | {pct(both['precision'])} | "
        f"{pct(both['recall'])} |", "",
        f"* True claims passed: {s['true_claims_passed']} of {true}.",
        "* Recall by perturbation: " + ", ".join(
            f"{k} {pct(v)} (of {s['by_kind'][k]})" for k, v in s["recall_by_kind"].items()),
        f"* Gate C labels: {', '.join(f'{k} {v}' for k, v in s['labels'].items())}; a model quote "
        f"not in the text (label downgraded): {s['quote_failed']}.",
        "",
    ]  # fmt: skip
    return "\n".join(lines)
