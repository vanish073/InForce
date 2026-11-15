"""Parse-quality report (DESIGN §7.3): how well each text in the corpus parsed.

For every parsed text we record:

* ``chars``: non-whitespace characters of the source (every XML text node, in order);
* ``coverage``: the share of those characters held by a node of a recognised kind, i.e. not
  ``other`` (an element the extractor does not know, or loose text between elements). Text is
  never dropped, so whatever is not covered is still in the tree, just unclassified;
* ``in_paragraphs``: the share inside marked paragraphs, the part the paragraph grammar placed in
  the hierarchy (for a Federal Register document, the quoted regulatory text);
* ``clauses``, ``max_depth`` (the root is depth 0), ``empty_clauses`` (leaves with no text,
  apart from kinds that are empty by nature: elision stars and images), and anomalies by kind;
* ``text_preserved``: the tree holds exactly the source's characters, in order.

The report is deterministic (no timestamps, sorted rows), so the committed copy changes only when
the parser or the corpus changes, and the diff shows what changed.
"""

from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from inforce.parse.document import SOURCE_KINDS, ParsedDocument
from inforce.parse.markers import strip_sentinels
from inforce.parse.tree import Clause, ClauseKind

COVERAGE_TARGET = 0.98  # ROADMAP Shift 04: median coverage must reach this
_EMPTY_BY_NATURE = frozenset({ClauseKind.ELISION, ClauseKind.IMAGE})

ANOMALY_MEANINGS = {
    "sequence_gap": "a marker skips values in its sequence ((c) after (a))",
    "duplicate_or_backwards": "a marker repeats or goes back in its sequence",
    "child_does_not_start_at_first": "a first child starts after the first value ((2) under (a))",
    "unclosed_marker": "a marker's closing parenthesis is missing in the source",
    "skipped_level": "a marker opens two or more levels below its parent",
    "marker_read_as_text": "a leading marker fits no sequence, so the paragraph is kept as text",
    "inline_marker_not_a_child": "a second marker in a paragraph is not a first child",
    "marker_not_italic": "an italic-level marker ((1) under (A)) printed in roman type",
    "marker_unexpectedly_italic": "a plain marker printed in italics",
    "unknown_element": "an element the extractor does not know, kept as text",
    "loose_text": "text between elements, outside any element, kept as text",
}


def _nonspace(text: str) -> int:
    return len("".join(text.split()))


def _depths(root: Clause) -> Iterable[tuple[Clause, int]]:
    stack = [(root, 0)]
    while stack:
        clause, depth = stack.pop()
        yield clause, depth
        stack.extend((child, depth + 1) for child in reversed(clause.children))


def _in_paragraphs(root: Clause) -> int:
    """Non-whitespace characters inside paragraph nodes and their descendants."""
    total = 0
    stack = [(root, False)]
    while stack:
        clause, inside = stack.pop()
        inside = inside or clause.kind is ClauseKind.PARAGRAPH
        if inside:
            total += _nonspace(clause.line())
        stack.extend((child, inside) for child in clause.children)
    return total


@dataclass(frozen=True, slots=True)
class QualityRow:
    doc_id: str
    source_kind: str
    chars: int
    coverage: float
    in_paragraphs: float
    clauses: int
    max_depth: int
    empty_clauses: int
    anomalies: dict[str, int]
    text_preserved: bool
    placeholder: bool

    def to_json(self) -> dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "source_kind": self.source_kind,
            "chars": self.chars,
            "coverage": self.coverage,
            "in_paragraphs": self.in_paragraphs,
            "clauses": self.clauses,
            "max_depth": self.max_depth,
            "empty_clauses": self.empty_clauses,
            "anomalies": dict(sorted(self.anomalies.items())),
            "text_preserved": self.text_preserved,
            "placeholder": self.placeholder,
        }


def measure(document: ParsedDocument) -> QualityRow:
    total = _nonspace(strip_sentinels(document.source_text))
    covered = 0
    clauses = 0
    max_depth = 0
    empty = 0
    for clause, depth in _depths(document.root):
        clauses += 1
        max_depth = max(max_depth, depth)
        if clause.kind is not ClauseKind.OTHER:
            covered += _nonspace(clause.line())
        if not clause.text and not clause.children and clause.kind not in _EMPTY_BY_NATURE:
            empty += 1

    def share(part: int) -> float:
        return round(part / total, 6) if total else 1.0

    return QualityRow(
        doc_id=document.doc_id,
        source_kind=document.source_kind,
        chars=total,
        coverage=share(covered),
        in_paragraphs=share(_in_paragraphs(document.root)),
        clauses=clauses,
        max_depth=max_depth,
        empty_clauses=empty,
        anomalies=dict(Counter(a.kind for a in document.anomalies)),
        text_preserved=document.text_preserved,
        placeholder=document.placeholder,
    )


def anomaly_rows(document: ParsedDocument) -> list[dict[str, Any]]:
    return [
        {"doc_id": document.doc_id, **anomaly.to_json()}
        for anomaly in sorted(document.anomalies, key=lambda a: (a.block, a.path, a.kind))
    ]


def _median(values: Sequence[float]) -> float | None:
    return round(statistics.median(values), 6) if values else None


def summarise(rows: Sequence[QualityRow]) -> dict[str, Any]:
    """Totals per source kind and overall. ``passed`` applies the ROADMAP coverage target."""
    by_kind: dict[str, Any] = {}
    for kind in SOURCE_KINDS:
        group = [r for r in rows if r.source_kind == kind]
        anomalies: Counter[str] = Counter()
        for row in group:
            anomalies.update(row.anomalies)
        by_kind[kind] = {
            "documents": len(group),
            "text_preserved": sum(r.text_preserved for r in group),
            "placeholders": sum(r.placeholder for r in group),
            "median_coverage": _median([r.coverage for r in group]),
            "min_coverage": min((r.coverage for r in group), default=None),
            "median_in_paragraphs": _median([r.in_paragraphs for r in group]),
            "clauses": sum(r.clauses for r in group),
            "max_depth": max((r.max_depth for r in group), default=0),
            "empty_clauses": sum(r.empty_clauses for r in group),
            "anomalies": dict(sorted(anomalies.items())),
            "documents_with_anomalies": sum(bool(r.anomalies) for r in group),
        }
    median = _median([r.coverage for r in rows])
    return {
        "documents": len(rows),
        "text_preserved": sum(r.text_preserved for r in rows),
        "median_coverage": median,
        "min_coverage": min((r.coverage for r in rows), default=None),
        "coverage_target": COVERAGE_TARGET,
        "passed": bool(
            rows and median is not None and median >= COVERAGE_TARGET
            and all(r.text_preserved for r in rows)
        ),
        "by_source_kind": by_kind,
    }  # fmt: skip


def build_report(
    rows: Sequence[QualityRow],
    anomalies: Sequence[Mapping[str, Any]],
    *,
    corpus: Mapping[str, Any],
) -> dict[str, Any]:
    """The whole report as one JSON-ready value, rows sorted by document id."""
    return {
        "corpus": dict(corpus),
        "summary": summarise(rows),
        "documents": [r.to_json() for r in sorted(rows, key=lambda r: r.doc_id)],
        "anomalies": sorted(
            (dict(a) for a in anomalies),
            key=lambda a: (str(a["doc_id"]), int(a["block"]), str(a["path"]), str(a["kind"])),
        ),
    }


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.2f}%"


def render_markdown(report: Mapping[str, Any]) -> str:
    """A readable view of the report, for review in a pull request."""
    summary = report["summary"]
    corpus = report["corpus"]
    lines = [
        "# Parse quality report",
        "",
        "Generated by `inforce report` from the local corpus. Do not edit by hand; the numbers",
        "are defined in `backend/src/inforce/parse/quality.py` (DESIGN §7.3).",
        "",
        f"* eCFR title 31 up to date as of: {corpus.get('ecfr_up_to_date_as_of', 'n/a')}",
        f"* Manifest records: {corpus.get('manifest_records', 'n/a')} "
        f"({corpus.get('without_text', 'n/a')} without text: reserved ranges, a removed section, "
        "and Federal Register documents the API has no XML for)",
        f"* Texts parsed: {summary['documents']}; text preserved in "
        f"{summary['text_preserved']} of them",
        f"* Median coverage: {_percent(summary['median_coverage'])} "
        f"(target {_percent(summary['coverage_target'])}), minimum "
        f"{_percent(summary['min_coverage'])}: **{'pass' if summary['passed'] else 'FAIL'}**",
        "",
        "## By source",
        "",
        "| | eCFR section versions | Federal Register documents |",
        "|---|---|---|",
    ]
    ecfr = summary["by_source_kind"]["ecfr_section_version"]
    fr = summary["by_source_kind"]["fr_document"]
    rows: tuple[tuple[str, str, Callable[[Any], str]], ...] = (
        ("Texts parsed", "documents", str),
        ("Text preserved", "text_preserved", str),
        ("Placeholders", "placeholders", str),
        ("Median coverage", "median_coverage", _percent),
        ("Minimum coverage", "min_coverage", _percent),
        ("Median share in marked paragraphs", "median_in_paragraphs", _percent),
        ("Clauses", "clauses", str),
        ("Maximum depth", "max_depth", str),
        ("Empty clauses", "empty_clauses", str),
        ("Texts with anomalies", "documents_with_anomalies", str),
    )
    for label, key, fmt in rows:
        lines.append(f"| {label} | {fmt(ecfr[key])} | {fmt(fr[key])} |")
    lines += ["", "## Anomalies by kind", "", "| Kind | Meaning | eCFR | Federal Register |"]
    lines.append("|---|---|---|---|")
    kinds = sorted(set(ecfr["anomalies"]) | set(fr["anomalies"]))
    for kind in kinds:
        meaning = ANOMALY_MEANINGS.get(kind, "")
        lines.append(
            f"| `{kind}` | {meaning} | {ecfr['anomalies'].get(kind, 0)} | "
            f"{fr['anomalies'].get(kind, 0)} |"
        )
    if not kinds:
        lines.append("| (none) | | 0 | 0 |")
    lines += ["", "## Every anomaly", ""]
    lines += ["| Document | Kind | Path | Detail |", "|---|---|---|---|"]
    for anomaly in report["anomalies"]:
        detail = str(anomaly["detail"]).replace("|", "\\|")
        lines.append(
            f"| `{anomaly['doc_id']}` | `{anomaly['kind']}` | `{anomaly['path']}` | {detail} |"
        )
    lowest = sorted(report["documents"], key=lambda r: (r["coverage"], r["doc_id"]))[:10]
    lines += ["", "## Lowest coverage", "", "| Document | Coverage | Characters |"]
    lines.append("|---|---|---|")
    for row in lowest:
        lines.append(f"| `{row['doc_id']}` | {_percent(row['coverage'])} | {row['chars']} |")
    return "\n".join(lines) + "\n"
