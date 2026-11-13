# InForce

**An agent that tracks regulatory change, and never answers from withdrawn text.**

InForce watches for new regulation, works out what it replaces and who it affects, and drafts the
updated obligations for a person to approve. Its tools enforce time: every read is filtered to what
was in force on the date you ask about, *before* anything is ranked. So a withdrawn circular cannot
reach an answer, however similar it is to the question.

> **Information tool, not legal advice.** InForce always shows its sources. Check the primary text
> before acting on anything it says.

## Why this exists

On **28 November 2025** the Reserve Bank of India withdrew **9,445 circulars** "with immediate
effect" and replaced them with **244 Master Directions** (RBI/2025-26/100). Every search index, blog
post and internal policy built on the old circulars went stale that day. Ordinary RAG makes this
worse: it retrieves by similarity, and a dead circular is just as similar to your question as its
replacement.

## What makes it different

* **Time-safe by construction.** Every clause has a validity interval derived from a graph of
  "supersedes / withdraws / substitutes / inserts / deletes" edges. Tools mask out-of-force text
  *before* ranking (filter, then rank), and two more gates (verifier and publish) re-check every
  citation.
* **Bitemporal.** "In force when?" is kept apart from "known when?". The replay benchmark cannot
  peek at the future.
* **Clause-level, not document-level.** "Paragraph 4 stands modified" closes exactly one clause and
  leaves the rest of the circular alive.
* **Hand-written agent loop** with typed tools, durable resumable runs, budgets, and an explicit
  "hand to a person" outcome.
* **A scoreboard, not a demo.** A replay benchmark scored against the RBI's own annex of withdrawn
  circulars, about 100 hand-written gold tasks, a plain-RAG baseline, repeat runs with spread, and a
  CI gate that blocks regressions.
* **A person approves every write.** The agent can only stage proposals. Reviewer edits are kept as
  feedback data.

## Status

Built in 17 shifts. See the [roadmap](docs/ROADMAP.md).

| Milestone | Scope | Status |
|---|---|---|
| M1 | Ingest, clause parser, MongoDB schema, 200 documents rendered | in progress |
| M2 | Validity graph, as-of retrieval, read tools, gold set, baseline measured | — |
| M3 | Agent loop, durable runs, verifier, as-of questions | — |
| M4 | Change runs, impact drafts, review queue, trace viewer | — |
| M5 | Replay benchmark, CI gate, MCP server | — |

The scoreboard (task success, stale-citation rate vs. baseline, cost per task) appears here once it
is measured. It is generated from eval reports, never typed by hand.

## Documentation

* [System design](docs/DESIGN.md): architecture, invariants, data model, parser grammar, validity
  semantics, tools, agent loop, verifier, frontend
* [Evaluation](docs/EVALUATION.md): replay benchmark, gold set, metrics, CI gate
* [Decisions](docs/DECISIONS.md): architecture decision records
* [Sources](docs/SOURCES.md): what we verified about the RBI data and how we crawl it
* [Roadmap](docs/ROADMAP.md): the 17 shifts

## Developing

Requirements: [uv](https://docs.astral.sh/uv/), Docker (for MongoDB, from Shift 04), Node 20+
(for the workbench, from Shift 05).

```bash
make setup      # install the backend toolchain
make check      # lint, strict type check, tests (what CI runs)
make mongo-up   # MongoDB single-node replica set on localhost:27017
```

## Repository layout

```
backend/   Python package `inforce` (domain core, ingest, parser, graph, tools, agent, eval, API)
web/       React + TypeScript workbench (from Shift 05)
eval/      gold tasks, frozen ground truth, committed baselines
docs/      design, evaluation, decisions, sources, roadmap
```
