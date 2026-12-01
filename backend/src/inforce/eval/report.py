"""Eval reports, baselines and the README scoreboard (EVALUATION §9, §10).

* ``eval/reports/<date>-<git sha>.json`` holds every per-task result; a Markdown summary sits next
  to it.
* ``eval/baselines/<system>.json`` holds a system's headline metrics; it changes only through a PR
  that attaches the report.
* The README scoreboard is generated from a report, between two markers, never typed by hand.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

START = "<!-- scoreboard:start -->"
END = "<!-- scoreboard:end -->"
SYSTEM_NAMES = {
    "B0": "B0 plain vector RAG (every document, no dates)",
    "B1": "B1 B0 + publication-date filter",
    "B2": "B2 B0 over today's eCFR only",
    "R": "R InForce rules only (as-of tools, no model)",
    "A": "A InForce agent (as-of tools and a model)",
}


def _pct(value: Any) -> str:
    if value is None or value != value:  # None or NaN
        return "n/a"
    return f"{100 * float(value):.1f}%"


def _ci(pair: Any) -> str:
    if not pair or any(v != v for v in pair):
        return ""
    return f" [{100 * pair[0]:.0f} to {100 * pair[1]:.0f}]"


def _answers(report: Mapping[str, Any]) -> str:
    extractive = [name for name in report["systems"] if name != "A"]
    parts = []
    if extractive:
        parts.append(
            f"{', '.join(extractive)} answer extractively: each cites its top {report['cite']}"
            " results."
        )
    if "A" in report["systems"]:
        agent = report["systems"]["A"]["agent"]
        parts.append(
            f"A answers in its own words through {report.get('llm', 'a model')}"
            f" ({', '.join(agent.get('models', [])) or 'no calls'})."
        )
    return " ".join(parts)


def scoreboard(report: Mapping[str, Any]) -> str:
    """The README table: one row per system."""
    lines = [
        f"Measured on {report['date']} (commit `{report['git_sha']}`) on {report['tasks']} gold"
        f" tasks in {report['entries']} entries (a boundary pair is one entry with two halves;"
        f" drafts awaiting a person's second pass). {_answers(report)} Success and stale"
        " rates are over the entries a system can run; 95% bootstrap intervals in brackets.",
        "",
        "| System | Task success | Stale citations (outputs) | Stale citations (all) | "
        "Citation recall | Entries run |",
        "|---|---|---|---|---|---|",
    ]
    for name, data in report["systems"].items():
        s = data["summary"]
        lines.append(
            f"| {SYSTEM_NAMES.get(name, name)} "
            f"| {_pct(s['task_success'])}{_ci(s['task_success_ci95'])} "
            f"| {_pct(s['stale_citation_rate_output'])}{_ci(s['stale_citation_rate_output_ci95'])} "
            f"| {_pct(s['stale_citation_rate_citation'])} | {_pct(s['citation_recall'])} "
            f"| {s['tasks']} |"
        )
    return "\n".join(lines)


def markdown(report: Mapping[str, Any]) -> str:
    lines = ["# Eval report", "", scoreboard(report), ""]
    for name, data in report["systems"].items():
        s = data["summary"]
        lines += [f"## {SYSTEM_NAMES.get(name, name)}", ""]
        by_type = ", ".join(f"{k} {_pct(v)}" for k, v in s["success_by_type"].items())
        lines.append(f"* Success by task type: {by_type}")
        lines.append(f"* Not run (needs the agent): {data['not_run'] or 'none'}")
        lines.append(
            f"* Citations: {s['citations']} ({s['commentary_citations']} commentary, "
            f"{s['unlabelled_citations']} unlabelled); stale in the retrieved context: "
            f"{_pct(s['stale_in_context'])}; hand-offs: {s['hand_offs']}"
        )
        if "agent" in data:
            a = data["agent"]
            lines.append(
                f"* Agent: {a['runs']} runs, ${a.get('cost_usd', 0):.4f} in all"
                f" (${a.get('cost_per_run_usd', 0):.4f} per run; ${a.get('spent_usd', 0):.4f}"
                f" paid by this run, the rest replayed); {a.get('model_calls_per_run', 0)} model"
                f" calls and {a.get('tool_calls_per_run', 0)} tool calls per run; cache hit rate"
                f" {_pct(a.get('cache_hit_rate'))}; models: {', '.join(a.get('models', []))};"
                f" hand-offs: {a.get('hand_offs') or 'none'}"
            )
        failed = [r["task"] for r in data["results"] if not r["success"]]
        lines.append(f"* Failed tasks ({len(failed)}): {', '.join(failed) or 'none'}")
        stale = [
            f"{r['task']} (as of {q['as_of']}): {ref}"
            for r in data["results"]
            for q in r.get("questions", [])
            for ref, kind in zip(q["cited"], q["classes"], strict=True)
            if kind == "stale"
        ]
        lines.append(f"* Stale citations ({len(stale)}), the first 15 for an audit:")
        lines += [f"  * {item}" for item in stale[:15]]
        lines.append("")
    return "\n".join(lines) + "\n"


def _stem(report: Mapping[str, Any]) -> str:
    label = f"-{report['label']}" if report.get("label") else ""
    return f"{report['date']}-{report['git_sha']}{label}"


def write(report: Mapping[str, Any], reports: Path) -> tuple[Path, Path]:
    reports.mkdir(parents=True, exist_ok=True)
    stem = _stem(report)
    json_path, md_path = reports / f"{stem}.json", reports / f"{stem}.md"
    json_path.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    md_path.write_text(markdown(report), encoding="utf-8")
    return json_path, md_path


def write_baselines(report: Mapping[str, Any], baselines: Path) -> list[Path]:
    baselines.mkdir(parents=True, exist_ok=True)
    written = []
    for name, data in report["systems"].items():
        path = baselines / f"{name}.json"
        body = {
            "system": name, "date": report["date"], "git_sha": report["git_sha"],
            "report": f"eval/reports/{_stem(report)}.json",
            "summary": data["summary"], "not_run": data["not_run"],
        }  # fmt: skip
        path.write_text(json.dumps(body, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        written.append(path)
    return written


def update_readme(report: Mapping[str, Any], readme: Path) -> None:
    text = readme.read_text(encoding="utf-8")
    pattern = re.compile(re.escape(START) + r".*?" + re.escape(END), re.S)
    if not pattern.search(text):
        raise ValueError(f"{readme} has no scoreboard markers")
    block = f"{START}\n{scoreboard(report)}\n{END}"
    readme.write_text(pattern.sub(lambda _: block, text), encoding="utf-8")
