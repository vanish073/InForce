"""The validity report: instruction coverage, edges, effective dates, the check against eCFR.

``inforce graph`` writes it to ``eval/validity/report.{json,md}``. Every number comes from the
corpus and the code; the report passes when no eCFR version disagrees with the derivation
without an explanation (``oracle``), and every instruction is parsed or reported with a reason.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

from inforce.graph.build import BASELINE_DATE, Inputs
from inforce.graph.citations import Corpus, Pages, find_citations, resolve
from inforce.graph.derive import Derivation
from inforce.graph.instructions import Outcome
from inforce.graph.materialize import Materialized
from inforce.graph.oracle import MATCH, MISMATCH, Check, summary
from inforce.ingest.ecfr import CHAPTER_X_PARTS

FOCUS = "1010.380"


def _iso(day: date | None) -> str | None:
    return None if day is None else day.isoformat()


def build_report(
    inputs: Inputs,
    derivation: Derivation,
    checks: list[Check],
    materialized: Materialized,
) -> dict[str, Any]:
    instructions = [i for doc in inputs.documents.values() for i in doc.instructions]
    by_outcome = Counter(i.outcome.value for i in instructions)
    proposed = {d.doc_id for d in inputs.documents.values() if d.kind == "proposed_rule"}
    unparsed = sorted(
        (
            {"doc_id": i.doc_id, "clause_path": i.clause_path, "text": i.text, "reason": i.reason,
             "proposed_rule": i.doc_id in proposed}
            for i in instructions
            if i.outcome is Outcome.UNPARSED
        ),
        key=lambda row: (str(row["doc_id"]), str(row["clause_path"])),
    )  # fmt: skip
    not_applicable = Counter(
        _reason_kind(i.reason or "") for i in instructions if i.outcome is Outcome.NOT_APPLICABLE
    )
    review = sorted(
        (
            {"doc_id": d.doc_id, "effective_on": _iso(d.effective.effective_on),
             "basis": d.effective.basis.value if d.effective.basis else None,
             "flags": list(d.effective.flags)}
            for d in inputs.documents.values()
            if d.effective.needs_review and d.instructions
        ),
        key=lambda row: str(row["doc_id"]),
    )  # fmt: skip
    verdicts = summary(checks)
    focus = derivation.versions.get(FOCUS, [])
    report: dict[str, Any] = {
        "baseline_date": BASELINE_DATE.isoformat(),
        "known_at": derivation.known_at.isoformat(),
        "ecfr_up_to_date_as_of": _iso(inputs.ecfr_as_of),
        "instructions": {
            "total": len(instructions),
            "by_outcome": dict(sorted(by_outcome.items())),
            "not_applicable_by_reason": dict(sorted(not_applicable.items())),
            "unparsed": unparsed,
        },
        "effective_dates": {
            "documents": len(inputs.documents),
            "needs_review": review,
            "delays": [
                {
                    "id": d.id,
                    "doc_id": d.doc_id,
                    "targets": list(d.targets),
                    "until": d.until.isoformat(),
                    "recorded_at": d.recorded_at.isoformat(),
                }
                for d in inputs.delays
            ],
            "unresolved_delay_citations": [list(pair) for pair in inputs.unresolved_delays],
        },
        "edges": {
            "total": len(inputs.edges),
            "by_type": dict(sorted(Counter(r["type"] for r in materialized.edges).items())),
            "applied": len(derivation.applied),
            "skipped": dict(sorted(Counter(s.reason for s in derivation.skipped).items())),
            "conflicts": [
                {
                    "edge_id": c.edge_id,
                    "section": c.section,
                    "on": c.on.isoformat(),
                    "reason": c.reason,
                }
                for c in derivation.conflicts
            ],
        },
        "derivation": {
            "knowledge_points": len(materialized.knowledge_points),
            "sections": len(derivation.versions),
            "section_versions": len(materialized.section_versions),
            "clause_versions": len(materialized.clauses),
            FOCUS: [
                {
                    "start": v.start.isoformat(),
                    "end": _iso(v.end),
                    "in_force": v.tree is not None,
                    "witnesses": len(v.witnesses),
                }
                for v in focus
            ],
        },
        "oracle": {
            "summary": verdicts,
            "ecfr_versions": _split(checks, ecfr_days=True),
            "derived_days": _split(checks, ecfr_days=False),
            "explained": [c.to_json() for c in checks if c.verdict not in (MATCH, MISMATCH)],
            "mismatches": [c.to_json() for c in checks if c.verdict == MISMATCH],
        },
        "references": reference_report(inputs, derivation),
    }
    report["passed"] = verdicts[MISMATCH] == 0 and all(row["reason"] for row in unparsed)
    return report


def _split(checks: list[Check], *, ecfr_days: bool) -> dict[str, int]:
    """Checks on eCFR's version days, or on days only the derived text changes."""
    chosen = [c for c in checks if (c.ecfr_version == c.day) == ecfr_days]
    return {"checked": len(chosen), "match": sum(c.verdict == MATCH for c in chosen)}


def _reason_kind(reason: str) -> str:
    for marker in ("authority citation", "part heading", "subpart heading", "introductory"):
        if marker in reason:
            return marker
    if "under an instruction for" in reason:
        return "under an instruction outside 31 CFR Chapter X"
    if "Part 103" in reason:
        return "Part 103 (before the 2010 move to Chapter X)"
    if "outside 31 CFR Chapter X" in reason:
        return "outside 31 CFR Chapter X"
    return reason


def reference_report(inputs: Inputs, derivation: Derivation) -> dict[str, Any]:
    """Citations in the text in force on ``known_at``, and those no paragraph answers well."""
    trees = {}
    for section in derivation.versions:
        version = derivation.at(section, derivation.known_at)
        if version is not None and version.tree is not None:
            trees[section] = version.tree
    paths = {section: {p for p, _ in tree.walk() if p} for section, tree in trees.items()}
    corpus = Corpus(
        sections=set(trees),
        parts=set(CHAPTER_X_PARTS),
        paths=lambda section: paths.get(section),
        documents=set(inputs.documents),
        pages=[
            Pages(d.doc_id, int(d.citation.split()[0]), d.first_page, d.last_page or d.first_page)
            for d in inputs.documents.values()
            if d.citation and d.first_page and d.citation.split()[0].isdigit()
        ],
    )
    kinds: Counter[str] = Counter()
    outcomes: Counter[str] = Counter()
    doubtful = []
    for section, tree in sorted(trees.items()):
        for path, node in tree.walk():
            for citation in find_citations(node.text):
                kinds[citation.kind] += 1
                candidates, _ = resolve(citation, corpus, citing_section=section, citing_path=path)
                best = candidates[0].score if candidates else None
                outcome = "none" if best is None else ("certain" if best == 1.0 else "uncertain")
                outcomes[f"{citation.kind}:{outcome}"] += 1
                if best is not None and best < 0.9:
                    doubtful.append({
                        "section": section, "path": path, "citation": citation.text,
                        "candidates": [
                            {"target": c.target, "score": c.score, "reason": c.reason}
                            for c in candidates[:3]
                        ],
                    })  # fmt: skip
    return {
        "as_of": derivation.known_at.isoformat(),
        "by_kind": dict(sorted(kinds.items())),
        "by_outcome": dict(sorted(outcomes.items())),
        "doubtful": doubtful,
    }


def write_report(report: Mapping[str, Any], out: Path) -> tuple[Path, Path]:
    out.mkdir(parents=True, exist_ok=True)
    json_path, md_path = out / "report.json", out / "report.md"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md_path.write_text(markdown(report), encoding="utf-8")
    return json_path, md_path


def markdown(report: Mapping[str, Any]) -> str:
    ins, eff, edges, der, ora, ref = (
        report["instructions"], report["effective_dates"], report["edges"],
        report["derivation"], report["oracle"], report["references"],
    )  # fmt: skip
    lines = [
        "# Validity report",
        "",
        "Generated by `inforce graph` from the local corpus. Do not edit by hand; the rules are in",
        "`backend/src/inforce/graph/` (DESIGN §8).",
        "",
        f"* Baseline: eCFR as of {report['baseline_date']}; knowledge as of {report['known_at']};"
        f" eCFR up to date as of {report['ecfr_up_to_date_as_of']}",
        f"* Instructions: {ins['total']} ({_counts(ins['by_outcome'])})",
        f"* Edges: {edges['total']}, applied {edges['applied']},"
        f" conflicts {len(edges['conflicts'])}",
        f"* Derived: {der['section_versions']} section versions, {der['clause_versions']} clause"
        f" versions, over {der['knowledge_points']} knowledge points",
        f"* Check against eCFR: {ora['ecfr_versions']['match']} of"
        f" {ora['ecfr_versions']['checked']} eCFR versions after the baseline read as derived;"
        f" on {ora['derived_days']['checked']} more days only the derived text changes"
        f" ({ora['derived_days']['match']} match eCFR). Verdicts: {_counts(ora['summary'])}:"
        f" **{'pass' if report['passed'] else 'fail'}**",
        "",
        f"## § {FOCUS}",
        "",
        "| From | Until | In force | Edges that opened it |",
        "|---|---|---|---|",
    ]
    for row in der[FOCUS]:
        lines.append(f"| {row['start']} | {row['end'] or ''} | {'yes' if row['in_force'] else 'no'}"
                     f" | {row['witnesses']} |")  # fmt: skip
    lines += [
        "", "## eCFR versions the derivation explains without matching", "",
        "| Section | Day | eCFR version | Verdict | Detail |", "|---|---|---|---|---|",
    ]  # fmt: skip
    for row in ora["explained"]:
        lines.append(f"| {row['section']} | {row['day']} | {row['ecfr_version'] or ''} | "
                     f"{row['verdict']} | {row['detail']} |")  # fmt: skip
    if ora["mismatches"]:
        lines += ["", "## Unexplained mismatches", ""]
        lines += [f"* § {r['section']} on {r['day']}: {', '.join(r['differing_paths'])}"
                  for r in ora["mismatches"]]  # fmt: skip
    lines += ["", "## Instructions not parsed", "", "| Document | Instruction | Reason |",
              "|---|---|---|"]  # fmt: skip
    for row in ins["unparsed"]:
        text = row["text"].replace("|", "\\|")
        lines.append(f"| {row['doc_id']} | {text[:120]} | {row['reason']} |")
    lines += ["", "Not applicable, by reason: " + _counts(ins["not_applicable_by_reason"]), ""]
    lines += ["## Edges", "", f"By type: {_counts(edges['by_type'])}.", "",
              f"Skipped: {_counts(edges['skipped'])}.", ""]  # fmt: skip
    if edges["conflicts"]:
        lines += [f"* conflict {c['edge_id']} (§ {c['section']}, {c['on']}): {c['reason']}"
                  for c in edges["conflicts"]]  # fmt: skip
    lines += ["## Effective dates", "", f"Delays: {len(eff['delays'])}."]
    lines += [f"* {d['doc_id']} delays {', '.join(d['targets'])} until {d['until']}"
              f" (recorded {d['recorded_at']})" for d in eff["delays"]]  # fmt: skip
    lines += [
        "",
        "For a person to confirm (statement and API disagree, or no clear statement):",
        "",
    ]
    lines += [f"* {r['doc_id']}: {r['effective_on']} ({r['basis']}; {', '.join(r['flags'])})"
              for r in eff["needs_review"]]  # fmt: skip
    lines += ["", "## References in the text in force", "",
              f"By kind: {_counts(ref['by_kind'])}.", "",
              f"By outcome: {_counts(ref['by_outcome'])}.", "",
              "Citations no paragraph answers with confidence (stale or mistaken references in the"
              " regulation itself, or ambiguous ones):", ""]  # fmt: skip
    for row in ref["doubtful"]:
        best = row["candidates"][0]
        where = "".join(f"({label})" for label in row["path"].split("/"))
        lines.append(f"* § {row['section']}{where}: \"{row['citation']}\" → "
                     f"{best['target']} ({best['score']}: {best['reason']})")  # fmt: skip
    return "\n".join(lines) + "\n"


def _counts(counts: Mapping[str, int]) -> str:
    return ", ".join(f"{key} {value}" for key, value in counts.items())
