# InForce

**An agent that tracks regulatory change, and never answers from superseded text.**

InForce watches for new regulation, works out what it changes and who it affects, and drafts the
updated obligations for a person to approve. Its tools enforce time: every read is filtered to what
was in force on the date you ask about, *before* anything is ranked. So superseded text, or a
proposed rule that never took effect, cannot reach an answer, however similar it is to the
question.

> **Information tool, not legal advice.** InForce always shows its sources. Check the primary text
> before acting on anything it says.

## Why this exists

US anti-money-laundering rules change constantly, through a stream of separate Federal Register
documents. The beneficial ownership reporting rule (31 CFR 1010.380) alone has had **ten versions
in four years**: published in September 2022 but in force only from 1 January 2024, then extended,
narrowed by an interim final rule on 26 March 2025, and revised again on 14 August 2026. Ordinary
RAG gets this wrong by construction: it retrieves by similarity, and last year's text, or a proposed
rule that was never adopted, is just as similar to your question as the rule in force today.

## What makes it different

* **Time-safe by construction.** Every paragraph has a validity interval derived from a graph of
  "supersedes / removes / revises / adds / redesignates" edges, built from the Federal Register's
  own amendatory instructions. Tools mask out-of-force text *before* ranking (filter, then rank),
  and two more gates (verifier and publish) re-check every citation.
* **Bitemporal.** "In force when?" is kept apart from "known when?". A rule published in 2022 and
  effective in 2024 is known from the first date and in force from the second, and the replay
  benchmark cannot peek at the future.
* **Paragraph-level, not document-level.** "Revising paragraph (a)(1)(i)" closes exactly one
  paragraph and leaves the rest of the section in force.
* **Hand-written agent loop** with typed tools, durable resumable runs, budgets, and an explicit
  "hand to a person" outcome.
* **A scoreboard, not a demo.** A replay benchmark scored against eCFR's independent point-in-time
  text, about 100 hand-written gold tasks, a plain-RAG baseline, repeat runs with spread, and a CI
  gate that blocks regressions.
* **A person approves every write.** The agent can only stage proposals. Reviewer edits are kept as
  feedback data.

**Data.** 31 CFR Chapter X (the Bank Secrecy Act regulations administered by FinCEN) from the eCFR
API, and FinCEN's rules and proposed rules from the Federal Register API. Both are US Government
works in the public domain; InForce uses only the official APIs ([sources](docs/SOURCES.md)).

## Status

Built in 17 shifts. See the [roadmap](docs/ROADMAP.md).

| Milestone | Scope | Status |
|---|---|---|
| M1 | API ingest, clause parser, MongoDB schema, the full Chapter X corpus rendered | done (Shift 05) |
| M2 | Validity graph, as-of retrieval, read tools, gold set, baseline measured | validity graph, retrieval and read tools done (Shifts 06–07) |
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
* [Sources](docs/SOURCES.md): licence and access terms, the APIs, and what we verified
* [Roadmap](docs/ROADMAP.md): the 17 shifts

## Developing

Requirements: [uv](https://docs.astral.sh/uv/), Docker (for MongoDB), Node 22.22+ (for the
workbench).

```bash
make setup         # install the backend toolchain
make check         # lint, strict type check, tests (what CI runs; fully offline)
make ingest        # fetch the corpus from the eCFR and Federal Register APIs into ./data
make ground-truth  # verify the frozen eCFR ground truth offline
make parse         # parse every stored text and check that no character is lost
make report        # write the parse-quality report to eval/parse_quality/
make graph         # derive which text was in force when, check it against eCFR (eval/validity/)
make graph-load    # the same, and write the derived versions and edges to MongoDB
make embed         # embed the derived clauses for search (offline, once; a cache)
make mongo-up      # MongoDB single-node replica set on localhost:27017
make load          # load documents, clause trees and the fetch log into MongoDB (idempotent)
make test-mongo    # the test suite including the MongoDB tests
make serve         # the read API on :8000
make web-setup     # install the workbench (locked)
make web-dev       # the workbench on :5173, proxying /api to `make serve`
make web-e2e       # build, Storybook, Playwright: viewer, scroll budget, axe on every route and story
```

## Deploying

One container (the API serving the built workbench) plus a MongoDB database. It runs on free
plans: a Render web service and a MongoDB Atlas M0 cluster. Step by step, with the security setup
(read-only database user, redacted secrets, content security policy): [docs/DEPLOY.md](docs/DEPLOY.md).
CI builds the image, starts it as Render would and runs a browser smoke test against it.

## Repository layout

```
backend/   Python package `inforce` (domain core, ingest, parser, graph, tools, agent, eval, API)
web/       React + TypeScript workbench: clause viewer, component library (Storybook)
eval/      gold tasks, frozen ground truth, parse-quality report, committed baselines
docs/      design, evaluation, decisions, sources, roadmap
```
