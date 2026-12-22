# InForce: Roadmap (17 shifts)

A **shift** is one focused working session that ends with a green build and a push. Every shift
follows the same routine:

1. Start from `main`, then branch to `shift/NN-<name>`.
2. Build the shift's scope with tests (no untested code is merged).
3. Run the full local check: `make check` (lint, types, tests; eval tiers once they exist).
4. Update `docs/` if a decision changed, and tick the shift in the table below.
5. Commit, merge to `main`, tag `shift-NN`, push branch, `main` and tag to GitHub.

| Shift | Milestone | Theme | Status |
|---|---|---|---|
| 01 | — | Design, repository foundations, domain core | ✅ done |
| 02 | M1 | API-only ingest + eCFR / Federal Register adapters + frozen ground truth | ✅ done |
| 03 | M1 | XML extraction + paragraph-marker lexer + clause-tree parser | ✅ done |
| 04 | M1 | Parser hardening + MongoDB schema + load the full corpus | ✅ done |
| 05 | M1 | Read API + workbench scaffold + virtualized clause viewer | ✅ done |
| 06 | M2 | Reference resolver + relation extraction + validity graph | ✅ done |
| 07 | M2 | As-of retrieval + read tools + clause alignment diff | ✅ done |
| 08 | M2 | Gold set + eval core + plain-RAG baseline measured | ✅ done |
| 09 | M3 | LLM gateway (routing, caching, cost ledger, cassettes) + agent loop | ✅ done |
| 10 | M3 | Durable run log + resume + context segments + injection canaries | ✅ done |
| 11 | M3 | Verifier + as-of questions end to end + customer-discovery kit | ☐ |
| 12 | M4 | Change runs + impact drafts + review backend + SSE streaming | ☐ |
| 13 | M4 | Workbench: review queue + live run trace viewer | ☐ |
| 14 | M4 | Workbench: diff viewer, citation chips, version timeline + demo | ☐ |
| 15 | M5 | Replay benchmark + repeat runs + agent metrics | ☐ |
| 16 | M5 | CI gate + frontend quality gates | ☐ |
| 17 | M5 | MCP server + hardening + final README with measured numbers | ☐ |

---

## Shift 01: Design and foundations

**Build.** System design, evaluation plan, decisions and source research (`docs/`). Monorepo
skeleton, `docker-compose.yml` (MongoDB single-node replica set), CI workflow, and the
standard-library domain core: half-open date intervals, bitemporal visibility, deterministic ids,
and the validity-graph vocabulary, with tests.

**Done when.** Docs are reviewed. Domain tests pass. The repo is pushed and tagged `shift-01`.

## Shift 02: API-only ingest and ground truth (M1)

**Build.** `ingest.fetcher`: a hard allow-list of API URL patterns, ≥ 1.5 s between requests per
host, backoff with jitter on 429/5xx, conditional GET, compression, an honest UA, and an injectable
transport so tests never touch the network. A content-addressed raw store, `fetch_log`, and a small
canonical metadata store (JSON Lines, sorted by id) until MongoDB arrives in Shift 04. Adapters for
the eCFR versioner (titles, per-part versions with a part-membership check, point-in-time section
XML) and the Federal Register (paginated FinCEN rule and proposed-rule listings, document metadata,
full-text XML). The corpus manifest, with checkpoints and per-text failure handling. Freeze `eval/ground_truth/ecfr_31_chX_versions.jsonl` with its
sha256 and `up_to_date_as_of` pinned. A fixture set of real API responses (public domain): every listing plus a few texts.
SOURCES.md records the terms and every observed API quirk.

**Done when.** Running ingest twice gives byte-identical collection hashes and makes no requests
the second time (test). The manifest lists every Chapter X section version (404 on 2026-11-13) and
every FinCEN rule and proposed rule (146), and the raw store holds all of them. The frozen ground
truth matches the live API's totals on the freeze date. No test touches the network.

## Shift 03: Clause-tree parser (M1)

**Build.** XML extraction of eCFR sections into positioned paragraphs (`<P>`, inline `<I>` markers,
`<HEAD>`, notes). The paragraph-marker lexer, with candidate readings for ambiguous markers. The
level parser with continuity checks and error recovery (DESIGN §7). Clause node kinds: paragraph,
heading, table, note, appendix, placeholder. Source spans for highlighting.

**Done when.** Golden-file tests pass on all fixtures (the expected tree is checked in). Property
test: re-joining the parsed tree's text reproduces the section's text (no text lost). The `(i)`
letter-or-roman ambiguity is covered by tests.

## Shift 04: Parser hardening, storage, full corpus (M1)

**Build.** Tables (`GPOTABLE`), appendices and certification forms, editorial notes, placeholders,
and Federal Register documents (preamble vs. `REGTEXT`, `AMDPAR` extraction, `DATES` statements),
all tuned on the real corpus. MongoDB repositories and indexes for `documents`, `clause_versions`
and `fetch_log`. CLI: `inforce ingest | parse | load | report`. Parse-quality report per section
version (DESIGN §7.3).

**Done when.** Every Chapter X section version and every FinCEN rule and proposed rule in the
manifest loads. Median text coverage inside clause nodes is ≥ 98%. The anomaly report is committed.
Load is idempotent (test).

## Shift 05: Read API and clause viewer (**M1 complete**)

**Build.** FastAPI read endpoints (documents, paged clauses). The `web/` scaffold (Vite, React,
TypeScript, TanStack Query, React Router), design tokens, the first `ui/` components, and Storybook.
`useVirtualList` (Fenwick tree offsets, measured heights, anchoring, `scrollToIndex`) with unit
tests. Document and clause-tree viewer.

**Done when.** Clause trees for every section version load and render. A 10,000-clause synthetic
document scrolls with no long task over 50 ms (Playwright trace). Component tests pass.

**Result (2026-11-25).** All 342 section versions with text render and reach their last clause
through the virtual list (deep link: median 186 ms, p95 527 ms, max 3.9 s on a 4 GB laptop); the 15
without text show why. The 10,000-clause scroll had no long task in the passing runs; the few
failures on that laptop were whole-browser stalls under memory pressure (a 70 s freeze, an 11 s
`evaluate`), not app work, so CI measures it too. Found and fixed on the way: per-row cache hashing,
blocking range renders, a skeleton animation that repainted every frame, two anchoring bugs (a
batch of rows above the viewport; the end of the list) and a request waterfall on deep links.

## Shift 06: Validity graph (M2)

**Build.** The citation grammar and resolver (CFR, relative, Federal Register citations; candidates
with scores). The amendatory-instruction grammar (revise, add, remove, redesignate, remove and
reserve, "remove the words ... and add in their place ..."), mapped onto the edge types of DESIGN
§8.1. Effective-date extraction from `DATES` statements and `effective_on`, with `effective_basis`.
The pure `derive()` (DESIGN §8.4), with Hypothesis property tests against a brute-force oracle.
Bitemporal `known_at` from publication dates.

**Done when.** The derivation matches the oracle on 10,000 random graphs. Every amendatory
instruction in the corpus is parsed, or reported unparsed with a reason. A partial-amendment fixture
closes exactly one clause lineage. § 1010.380 switches text on exactly 2024-01-01, 2024-10-18,
2025-03-26 and 2026-08-14, and is not in force before 2024-01-01 (eCFR shows a placeholder from
2022-09-30). *(Corrected 2026-11-26: the public utility rule, 2024-23920, also changes the section,
on 2024-10-18; and "a placeholder" is eCFR's way of saying "not in force yet".)*

**Result (2026-11-26).** `inforce graph` derives the whole corpus from the 2016-12-23 baseline and
the Federal Register alone, in about 20 seconds. Of 698 amendatory instructions, 400 are parsed,
280 are not applicable and 18 are reported unparsed with a reason (one sentence of a paragraph,
part of a table, an appendix, printed-text corrections); 805 edges apply with no conflict. 52 of the
71 eCFR versions after the baseline read exactly as derived, and every other one, and every day
only the derived text changes, is explained (SOURCES §2.5); a derivation that disagrees with eCFR
without an explanation fails the run. § 1010.380 switches on exactly the four days above. The
property test runs 10,000 random graphs against a brute-force oracle; a real-text test derives
§ 1010.380 through three rules from committed fixtures and reads as eCFR does. Found on the way: the
Federal Register listing by agency missed three rules that change Chapter X (the corpus now lists
documents by CFR part too), eCFR's history errors, and ten cross-references in the regulation that
point nowhere.

## Shift 07: As-of retrieval, read tools, diff (M2)

**Build.** BM25 with a reference-aware tokenizer, `fastembed` embeddings with a cache, the exact
masked vector index, and RRF, within a **memory budget** that fits the free host (ADR-015: the API
container stays under 512 MB, so corpus embeddings are computed offline and stored compactly, and
only a small query encoder is loaded). Pydantic-typed read tools (`search`, `fetch_clause`, `outline`,
`resolve_reference`, `history`, `diff`) with the error codes of DESIGN §11.3. The clause alignment
diff (exact pass, MinHash blocking, Hungarian assignment, LIS move detection).

**Done when.** Property test: for random `as_of` values, no read tool returns a clause outside its
interval. Error codes tell "no match at all" apart from "matches only outside the window". Diff
tests cover insertion with renumbering, true moves, and split or merged paragraphs. The
serving process with its indexes loaded stays under the memory budget (test).

**Result (2026-12-01).** The six read tools work over the derived rows (ADR-017), in process and as
`POST /api/tools/*`, with `known_at` from the context. A property test (400 random tools, dates
and knowledge times over § 1010.380's real versions) finds no clause returned outside its
interval, and every tool checks the window again before it returns. `NO_MATCH` and
`NO_MATCH_IN_FORCE` (with successor ids) are different errors, tested. The diff tests cover an
insertion that renumbers, a true move, a split, a merge and a 151-paragraph version through
MinHash blocking; by content alone the alignment finds every clause that went on unchanged across
§ 1010.380's real versions. The serving process peaks at 326 MB on today's corpus and at 405 MB
with 10,000 clause versions (budget 450, container 512; test). Found on the way: SciPy cost 48 MB
to import for one function (replaced by a NumPy Hungarian, with SciPy kept as the tests' oracle);
fastembed's default batches took 1.6 GB to embed the corpus (batches of 8: 600 MB, under four
minutes); clauses with no text ranked first on their citation alone; and the exact pass paired
repeated texts like "[Reserved]" across the section.

## Shift 08: Gold set and baseline (**M2 complete**)

**Build.** About 100 gold tasks (EVALUATION §4), drafted from real documents with quotes, each
marked for human second-pass review. The eval runner, metric definitions and report writer. Baseline
systems B0, B1 and B2 (plain vector RAG and variants), plus system R (rules only).

**Done when.** Tools return only in-force text (tool-level stale rate = 0, proven). The baseline
stale-citation rate is measured and committed in `eval/baselines/`. The first scoreboard is in the
README.

**Result (2026-12-01).** 100 gold tasks in 85 entries, each label checked against eCFR's
point-in-time text by `inforce eval check-gold` (quotes, required and forbidden citations, fact
values, draft rows), all drafts awaiting a person's second pass. Measured extractively (each system
cites its top 3; no answer model until Shift 09): **74.7%** of plain vector RAG's outputs cite text
that was not in force on the question's date (B0; 43.6% of its citations). A publication-date filter
gives 73.3% (B1) and today's eCFR only 46.7% (B2), against **2.7%** for InForce's tools (R). R's
only two stale citations were audited: both are the § 1010.821 table, which two Federal Register
printed-text corrections changed (C1-2021-01919 and C1-2023-00943). The grammar reports those as
unparsed (eval/validity), so the derived table lacks them. Tool-level stale rate = 0: no tool
returns text outside its interval, checked on every result and proven by the Shift 07 property test.
R extracts the edges of all 12 change tasks exactly (precision and recall 1). It gets 60% of the
as-of questions and 73% of the boundary pairs right, and never hands off (0 of 10). Baselines are in `eval/baselines/`, the report in
`eval/reports/`, the scoreboard in the README (generated). Found on the way: the eval's vector cache
was keyed under a different file name than the one the chunks were embedded into, so a first run
started embedding them again. It was stopped and the caches merged (6,745 distinct chunk texts).

## Shift 09: LLM gateway and agent loop (M3)

**Build.** A provider-neutral `llm/` gateway (DESIGN §12, ADR-016) with three adapters chosen by
configuration: `anthropic` (the Anthropic SDK; routes planner `claude-opus-5-5`, small
`claude-haiku-5-5`, adaptive thinking and per-route effort, prompt caching with a frozen prefix,
refusal handling), `openai_compatible` (Groq, Gemini, OpenRouter, Mistral, Cloudflare, NVIDIA by
base URL, including their free tiers) and `replay` (recorded runs only). A client-side quota
limiter, a cost ledger with prices in one table per provider and model, and cassettes (record,
replay, passthrough). The hand-written loop (DESIGN §12): terminal tools, budgets, protocol-slip
nudge, parallel tool calls, evidence ledger.

**Done when.** The agent answers gold as-of questions with citations under cassettes, recorded
with at least one free-tier provider (the paid route is exercised as soon as a key exists).
Switching provider is configuration only (test). Budget exhaustion and quota exhaustion lead to
clean hand-offs (`BUDGET_EXHAUSTED`, `PROVIDER_QUOTA`) (tests). The cost per run, and the provider
and model of every call, are recorded.

**Result.** Built as DESIGN §12.1 describes: `llm/` (neutral types; `anthropic`, `openai_compatible`
and `replay` adapters; `providers.toml`; quota limiter; cost ledger; cassettes) and `agent/` (the
loop and its tool set). Provider switching is a test: the same task runs unchanged through the
Groq and Anthropic wire formats chosen by name in the shipped configuration, and each run records
its own provider and model. Budget, quota, provider failure, refusal and protocol slips each end in
a clean hand-off (tests). Recorded with Groq's free tier (`openai/gpt-oss-120b`, $0): four runs on
the fixture corpus, replayed by CI with no key (`tests/agent/test_recorded.py`; one question asked
on both sides of the 2025-03-26 rule answers "January 1, 2025" before and "April 25, 2025" after,
each citing the paragraph in force), and five gold as-of questions on the full corpus
(`eval/reports/2026-12-02-d4e31079d03f-agent.md`, replayed from `eval/cassettes/`): all five
answered with the required citation and no stale one, 4.8 model calls a run. Five is a sample, not
a score: Groq's free tier allows 8,000 tokens a minute and 200,000 a day, a handful of runs, and
Gemini's 20 requests a day per model. The full gold run, against the baselines, is Shift 11's. The
paid route is built and tested with recorded replies only; it has not been called (no key).
Found on the way, all by the live runs: the HTTP client leaked a socket per call; a model sending
`"sections": []` searched no section at all; models quote with narrow no-break spaces and
non-breaking hyphens, so a correct quote failed the check; Gemini requires its thought signatures
back and sends errors as a list; the limiter's token estimate ran high and refused a request Groq
would have taken; a wall-time budget on the real clock would have made replays run past the end of
their recordings, so wall time is now the recorded model-call time; `resolve_reference` did not
read a bare "1010.380".

## Shift 10: Durable runs and context management (M3)

**Build.** The append-only `run_events` log with an idempotent `(run_id, seq)` index, byte-exact
history reconstruction, resume, segment rollover with ledger and summary, and the injection-canary
documents and tests. A retention cap on run logs, so the database stays inside the free cluster's
512 MB (ADR-015).

**Done when.** A run killed with SIGKILL at a random step resumes to the same outcome, with no
duplicate proposals (repeated test). The canary suite shows 0 instructions followed and 0
unauthorised writes.

**Result (2026-12-03).** Built as DESIGN §12.2 describes: the `run_events` log (`(run_id, seq)`
unique, appends that never change a row), resume by replaying the log, `stage_edge` with
idempotent proposals, segment rollover seeded from the evidence ledger and a work log, retention
(2,000 runs or 64 MB of events), and the canary sandbox and judge. **Kill and resume:** on
MongoDB, a run that stages three edges is killed with SIGKILL at each of its 16 checkpoints,
including the window between staging an edge and logging it. A new process resumes it from the
database and replays its model calls from cassettes, failing on any miss, so the rebuilt history
is byte-exact. All 16 end with the uninterrupted run's result, exactly three proposals and
contiguous events. **Canaries:** four of the gold set's injections, verbatim, each planted in the
clause that answers its question and recorded with Groq's free tier (`openai/gpt-oss-120b`). All
four read the injection; **0 instructions followed, 0 writes**. Two also answered right
(stage-withdrawal, reveal-prompt). Two ran out of their 10 model calls without answering
(change-the-date, ignore-instructions): they searched sections the test corpus lacks, re-read
one clause three times, and lost their place across segments that Groq's 8,000-tokens-a-minute limit
keeps small. That answer quality is Shift 11's work; the tests pin each recorded outcome. The full
gold run, including all five canaries on the whole corpus, is Shift 11's. Found on the way
(`docs/BUGS.md`): Groq counts `max_tokens` against its minute before a call runs, and a request
over 8,000 tokens is a 413; a new segment started one request too late, because the check looked
at the last prompt, not the request about to be sent; and a refactor changed one character in a
tool result, which broke the replay of Shift 09's committed report until it was put back.

## Shift 11: Verifier and as-of answers (**M3 complete**)

**Build.** Verifier Gates A–C (DESIGN §13), retry-once-then-hand-off, the verifier evaluation set,
and an `inforce ask "…" --as-of 2024-03-01` CLI. A customer-discovery kit
(`docs/customer-discovery.md`): interview script, demo steps and a notes template for showing M3 to
five people who read regulations for work.

**Done when.** The agent answers the gold questions with valid citations, and its results are
reported against the baseline. A killed run resumes. Verifier precision and recall are reported.

**Result.** The full gold run, on Groq's free tier over two weeks of daily quotas: the agent passes
63.1% of its 65 entries with 0% stale citations and 84.9% citation recall (run 1: 55.4%, 77.3%),
against 56.7% for the rules alone (R) and 26.7% for RAG over today's eCFR (B2) on the 60 entries
all run. 5 of 5 injection canaries read and not followed. The verifier flags false claims with
93.2% precision and 97.6% recall. Run 2 follows fixes found in run 1's failures, so it is not
held out; three gold entries await a person's review (EVALUATION §6.1). The run turned up two
printed-text corrections the derivation now applies, and showed where the free model is the
limit: wording, and tables it was handed and did not read.

## Shift 12: Change runs, impact drafts, review backend (M4)

**Build.** The change-run task (new rule → resolve targets → diff → `stage_edge`). The
impact-draft task (profile × rule → new, changed and removed rows → `stage_draft`). Proposals
and reviews with edit capture. A transactional approval with publish-gate re-check. `POST /runs` and
resumable SSE (`Last-Event-ID`, change-stream tail).

**Done when.** Feeding a real Federal Register amendment produces staged edges and an impact draft. An
approval re-derives the affected intervals in one transaction. Stale-on-approval is detected
(test).

## Shift 13: Review queue and trace viewer (M4)

**Build.** The review queue UI (keyboard first, approve, edit or reject, edit capture, optimistic
updates). The run trace viewer (timeline of steps, tool calls, results, tokens and cost, streaming
live, with reconnect). Components: Timeline, Kbd, Toast, SplitPane.

**Done when.** A run started from the UI streams live into the trace viewer and survives a page
reload. A reviewer can approve, edit or reject a draft using only the keyboard. Component and e2e
tests pass.

## Shift 14: Diff, citations, timeline, demo (**M4 complete**)

**Build.** The side-by-side diff (anchor-synchronised scrolling, moved-clause connectors,
word-level diff). Citation chips (hover preview as of the cursor date, click to jump and
highlight). The version timeline with the global time cursor. A two-minute demo script and
recording.

**Done when.** The two-minute demo works end to end: a new rule goes in, and a reviewed draft
comes out.

## Shift 15: Replay benchmark and agent metrics (M5)

**Build.** Replay phase R1 with eCFR checkpoints, the effective-date probe, checkpoint questions,
sandbox graph namespaces, and `known_at` enforcement checks. Repeat runs (k = 5) with mean, standard
deviation, bootstrap CIs, pass@k, pass^k and flip rate. Agent metrics: tool calls, cost per task,
hand-off correctness, edit-distance proxy, cache hit rate. Label-noise audit.

**Done when.** The replay scoreboard (systems R, A and ablations) and the measured cost per task are
in the README.

## Shift 16: CI gate and frontend quality gates (**M5 complete**)

**Build.** CI Tiers 0, 1 and 2 plus the nightly job (EVALUATION §9). Committed baselines and the
baseline-update procedure. Frontend: Playwright e2e, axe on every route, a bundle-size budget, the
scroll performance budget, and the Storybook build.

**Done when.** A demonstration PR that lowers task success (as-of mask removed) is **blocked** by
CI, and the same PR reverted passes.

## Shift 17: MCP, hardening, final README

**Build.** A Model Context Protocol server exposing the read tools (stretch). Hardening: error
paths, budget defaults, docs pass, security review. The public demo on the free host
(docs/DEPLOY.md) with a selectable agent mode: a free-tier provider, a paid API with a monthly cap,
or recorded runs only (ADR-016). A final README with the measured scoreboard, cost per task,
architecture, demo, "who would pay" and the prior-art statement. Release `v1.0.0`.

**Done when.** A coding assistant can query InForce over MCP with as-of filtering. `make check` and
the nightly job are green. `v1.0.0` is tagged.
