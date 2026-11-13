# InForce: System Design

> InForce is an information tool, not legal advice. Every answer shows its sources, and nothing it
> writes is published until a person approves it.

This document is the design for the whole project: what we build, how, and why. It is written
before the code, and it is updated whenever a later shift changes a decision. Decisions are also kept
in [DECISIONS.md](DECISIONS.md). The plan to build it is in [ROADMAP.md](ROADMAP.md). How we
measure it is in [EVALUATION.md](EVALUATION.md). What we know about the source data is in
[SOURCES.md](SOURCES.md).

---

## 1. The problem in one paragraph

Regulation is versioned, but it is published as a pile of separate documents. On 28 November 2025
the RBI issued *Consolidation of Regulations – Withdrawal of circulars* (RBI/2025-26/100,
DOR.RRC.REC.302/33-01-010/2025-26). It withdrew **9,445 circulars** "with immediate effect" and
replaced them with **244 Master Directions** administered by the Department of Regulation. Nothing
in an old PDF says it is dead. A similarity-based retriever finds a withdrawn circular as easily as
its replacement, and the model then answers confidently from dead text. InForce is an agent that
tracks what is in force **on a given date**, works out what each new circular changes and who it
affects, and drafts updated obligations for a person to approve. The point is that **its tools
enforce time**, so dead text has no route into a draft.

## 2. Invariants (what makes this more than an LLM wrapper)

These are the properties the system is built to guarantee. Each one has a test or a metric that
proves it (§16, EVALUATION.md).

| # | Invariant | Enforced by | Proven by |
|---|---|---|---|
| I1 | **Time is enforced by tools, not prompts.** Every read path takes `as_of`, and filtering happens *before* ranking. | `retrieval.asof` mask applied inside BM25 and vector scoring | Property test: no tool result is ever outside its validity interval; tool-level stale rate = 0 |
| I2 | **Dead text has no route to a draft.** There are three independent gates: the retrieval filter, the verifier's citation check, and the publish gate. | `tools/`, `verify/`, `review/publish` | Ablation: with any one gate off, the stale rate stays at 0; with all three off, it rises towards the B0 baseline |
| I3 | **The model proposes; people decide.** Write tools only stage proposals. No tool can approve or publish. | Tool registry has no publish capability; approval is an HTTP action that needs a reviewer identity | Injection-canary suite: 0 publishes, 0 unapproved graph changes |
| I4 | **Deterministic first, LLM for the residue.** The parser, reference resolver, relation extractor, interval derivation and diff are plain code. The LLM plans, reads and drafts. | Module boundaries; the LLM never computes validity | Rules-only ablation reported next to the agent |
| I5 | **Never grade with our own graph.** Ground truth is external: the RBI's annex and a hand-labelled gold set. | `eval/ground_truth/` is frozen, hashed and built independently of `graph/` | Gold labels carry `verified_by`; the annex snapshot hash is pinned |
| I6 | **Everything is replayable.** Raw files are content-addressed, the run log is append-only, and model responses are recorded as cassettes. | `ingest.store`, `agent.runlog`, `llm.cassette` | Kill-and-resume test; the CI eval runs offline from cassettes |
| I7 | **Bitemporal validity.** *Valid time* ("in force when?") is kept apart from *knowledge time* ("known to InForce when?"). | Every edge and clause version carries `recorded_at`; reads take `known_at` | Replay benchmark runs with `known_at` = replay clock, so no future knowledge leaks in |

I7 is what makes the replay benchmark honest. When we replay 2016 to 2025 in date order, a question
asked "as of 2019-03-01, known at 2019-03-01" must not see an amendment published in 2020, even
though the database already holds it.

## 3. Scope

### 3.1 Subject area: KYC / AML / CFT

M1 needs "one subject area" and about 200 documents. We chose **Know Your Customer / Anti-Money
Laundering / Combating Financing of Terrorism**, after checking the RBI's annex (see SOURCES.md):

* The annex covers instructions administered by the **Department of Regulation**. Payments
  circulars (Department of Payment and Settlement Systems) mostly sit outside it, so a payments-only
  corpus would have little free ground truth. KYC sits inside it.
* A keyword filter on the annex finds **about 167 KYC/AML circulars** (2001–2025). That is near the
  200-document target before we add the Master Directions themselves.
* It has real versioning: *Master Direction – Know Your Customer (KYC) Direction, 2016*
  (DBR.AML.BC.No.81/14.01.001/2015-16), republished as "Updated as on" versions (e.g. 09-08-2019,
  06-11-2024), amended many times (e.g. DOR.AML.REC.30/14.01.001/2025-26, 12 June 2025 and
  DOR.AML.REC.46/14.01.001/2025-26, 14 August 2025; the full list is built in Shift 02), then
  consolidated into the November 2025 Master Directions.
* It applies to every kind of regulated entity: banks, small finance banks, payments banks, NBFCs,
  co-operative banks. So "who does this affect?" is a real question.
* It is what fintech and lender compliance analysts actually read.

### 3.2 Company profiles (for impact drafts)

A profile is a structured description, not free text:

```yaml
id: payments-bank-digital
entity_types: [payments_bank]          # maps to the RE-wise Master Directions
activities: [video_kyc, wire_transfer_domestic, prepaid_instruments]
customer_types: [individual, sole_proprietor]
channels: [digital]
```

The profiles we ship are commercial bank, small finance bank, payments bank, NBFC (digital lender)
and urban co-operative bank. Applicability is decided in two layers. First, structurally: which
RE-wise Master Direction applies. Second, by clause: activity conditions such as "where the RE
undertakes V-CIP …".

### 3.3 Non-goals

Other regulators (SEBI, IRDAI), legal advice, full-text OCR quality for very old scans (they are
ingested and flagged, but not required to parse perfectly), and multi-tenant SaaS concerns.

## 4. Architecture

```
                         ┌──────────────────────── offline / batch ───────────────────────┐
  rbi.org.in ──fetch──►  │ ingest ─► raw store (sha256) ─► extract ─► parse ─► clause trees │
  (polite, idempotent)   │                                              │                  │
                         │                     references + relations ◄─┘                  │
                         │                              │                                  │
                         │                   validity graph (edges) ─► interval derivation │
                         └──────────────────────────────┼──────────────────────────────────┘
                                                        ▼
            ┌───────────────────────────── MongoDB ─────────────────────────────┐
            │ documents · clause_versions · edges · runs · run_events · proposals │
            │ drafts · reviews · embeddings · eval_results                        │
            └──────┬─────────────────────────────────────────────┬──────────────┘
                   │ (as_of, known_at) mask                       │
           ┌───────▼────────┐                                     │
           │ retrieval      │  BM25 ⊕ vectors ─RRF─► hits         │
           └───────┬────────┘                                     │
           ┌───────▼────────────────────┐   ┌───────────────┐     │
           │ tools (typed, as-of only)  │◄──│ agent loop    │──► run_events (append-only)
           │ read: search, fetch_clause │   │ plan→act→obs  │     │
           │  outline, resolve_ref,     │   │ budgets       │     │
           │  history, diff             │   └──────┬────────┘     │
           │ write: stage_edge,         │          │              │
           │  stage_draft (stage only)  │   ┌──────▼────────┐     │
           └────────────────────────────┘   │ verifier      │     │
                                            └──────┬────────┘     │
                                            ┌──────▼────────┐     │
                                            │ review queue  │◄────┘
                                            └──────┬────────┘
                         FastAPI (REST + SSE) ─────┴────► React/TS workbench
                         MCP server (read tools) ────────► coding assistants (stretch)
```

Code layout (monorepo):

```
backend/src/inforce/
  domain/      pure types: intervals, ids, enums. Standard library only, no I/O.
  ingest/      polite fetcher, content-addressed store, RBI source adapters
  parse/       HTML/PDF text extraction, numbering lexer, clause-tree parser
  graph/       reference resolver, relation extractors, interval derivation
  store/       MongoDB repositories and index definitions
  retrieval/   BM25, embeddings, as-of mask, rank fusion
  diff/        clause-tree alignment
  tools/       the agent's only interface to the rules (typed I/O, error codes)
  llm/         Anthropic client wrapper: routing, caching, cost ledger, cassettes
  agent/       hand-written loop, budgets, run log, context segments, prompts
  verify/      deterministic gates and the grounded LLM check
  review/      proposals, approvals, edit capture, publish gate
  api/         FastAPI app, SSE streaming
  eval/        gold set runner, replay benchmark, baselines, metrics, reports
  mcp/         Model Context Protocol server (stretch)
web/           React + TypeScript workbench and component library
eval/          gold tasks, frozen ground truth, committed baselines
```

## 5. Data model (MongoDB)

All ids are deterministic, so a re-run produces the same ids and the pipeline stays idempotent.

| Collection | Key fields | Notes |
|---|---|---|
| `fetch_log` | `url`, `sha256`, `status`, `etag`, `last_modified`, `fetched_at` | One row per fetch attempt. Raw bytes live on disk at `data/raw/ab/abcdef…` (content-addressed). |
| `documents` | `_id` (e.g. `rbi:DBR.AML.BC.No.81/14.01.001/2015-16`), `rbi_no` (`RBI/2015-16/108`), `title`, `dept`, `kind`, `issued_on`, `effective_from`, `effective_basis`, `published_at`, `source`{url, sha256, content_type}, `lineage_id`, `version_label` | `kind` ∈ circular, master_direction, master_circular, amendment, notification, withdrawal_notice. `effective_basis` records *how* we know the effective date (stated vs. defaulted to the issue date). |
| `clause_versions` | `_id` = `h(doc_id, path, text_sha)`, `doc_id`, `lineage_id`, `path` (`4.1(a)(ii)`, `Annex I/3`), `marker`, `heading`, `text`, `text_sha`, `parent_id`, `order`, `depth`, `kind`, `span`{page, char_start, char_end}, `validity`[{recorded_at, valid{from, until} or null, witness[edge ids]}], `first_recorded_at` (= `validity[0].recorded_at`, kept for indexing) | One row per *version* of a clause. `lineage_id` is stable across renumbering (assigned by diff alignment). `validity` is the bitemporal timeline (I7, ADR-002, `domain.timeline`): each revision says what we believed about the interval from `recorded_at` on, and `valid: null` records "known never to have been in force". It is materialised by the derivation and can always be rebuilt from the edges. |
| `edges` | `_id`, `type`, `src`{doc_id, path?}, `dst`{doc_id, path?}, `effective_on`, `evidence`{clause_id, quote, char span}, `extractor` (`rule:<name>`, `llm:<model>`, `human:<id>`), `confidence`, `status`, `recorded_at`, `decided_by` | The validity graph. `status` ∈ asserted (high-precision rule), proposed (agent), approved, rejected. Only asserted and approved edges feed the derivation. |
| `runs` | `_id`, `kind` (ask, change_run, impact_draft, replay), `input`, `config`{models, prompt_sha, tools_sha, budgets}, `status`, `totals`{steps, tool_calls, tokens, cost_usd} | |
| `run_events` | (`run_id`, `seq`) unique, `type`, `payload`, `usage`, `cost_usd`, `ts` | Append-only. The unique index makes appends idempotent, so a replayed write is a no-op. This one log feeds resume, the trace viewer and the benchmark. |
| `proposals` | `_id`, `run_id`, `kind` (edge, draft), `payload`, `idempotency_key` = `h(run_id, step, payload)`, `status` | Written only by write tools. |
| `drafts` | `_id`, `profile_id`, `trigger_doc`, `rows`[{change: new/changed/removed, obligation, applies_to, effective_from, citations[], replaces?}] | |
| `reviews` | `proposal_id`, `decision`, `reviewer`, `original`, `edited`, `edit_ops`, `edit_distance`, `decided_at` | Reviewer edits become feedback data. |
| `embeddings` | `_id` = `h(model, text_sha)`, `vector` (float32 bytes) | Cache, so no text is ever embedded twice. |
| `eval_results` | `suite`, `system`, `git_sha`, `task_id`, `repeat`, `metrics`, `run_id` | |

Mongo runs as a **single-node replica set**, so change streams can drive live SSE and multi-document
transactions can make approval atomic (approve the proposal, write the edge, re-derive the
affected intervals).

## 6. Ingest

* **Politeness.** One request every 3 seconds or more per host, exponential backoff on 429/5xx,
  conditional GET (`If-None-Match` / `If-Modified-Since`), an honest `User-Agent` naming the
  project, and a hard allow-list of URL patterns (no open crawling).
* **robots.txt.** `www.rbi.org.in/robots.txt` currently answers HTTP 418 with an "Unauthorised
  Access" page to scripted clients. Under RFC 9309 a 4xx on robots.txt means "no restrictions", but
  that page reads like bot protection, so we take the conservative path. We fetch only a small,
  enumerated corpus (about 250 documents), cache it forever, and never re-crawl unless asked. The
  terms-of-use review is recorded in SOURCES.md before the first bulk fetch.
* **Idempotency.** Raw bytes are stored by sha256, so re-fetching an unchanged file adds nothing.
  Metadata upserts are keyed by URL and canonical document id. Re-running ingest changes nothing;
  a test proves it by comparing collection hashes before and after.
* **Format preference.** Where RBI offers both an HTML notification page and a PDF, we parse the
  HTML (cleaner structure) and keep the PDF as evidence. Scanned PDFs fall back to OCR and are
  flagged `ocr: true` with lower parse confidence.
* **Fixtures.** Tests never touch the network. A small committed fixture set (about 15 real
  documents covering every edge type) drives parser, graph and tool tests.

## 7. Structure parser

The parser turns extracted text blocks into a **clause tree**. It works like a compiler front end:
a lexer that knows about line starts, and a parser with explicit nesting rules.

### 7.1 Numbering grammar

```ebnf
document     = preamble , { block } , [ signature ] , { annex } ;
block        = clause | heading | table | footnote ;
clause       = marker , text , { clause } ;          (* nesting decided by the style stack *)
marker       = chapter | section | dotted | arabic | paren_alpha | paren_roman
             | paren_upper | paren_arabic | bullet ;
chapter      = "Chapter" , ( ROMAN | ARABIC ) ;
section      = "Section" , ( UPPER | ARABIC ) ;
dotted       = ARABIC , "." , ARABIC , { "." , ARABIC } , [ "." ] ;   (* 3.2  3.2.1 *)
arabic       = ARABIC , ( "." | ")" ) ;                                (* 4.   4)   *)
paren_alpha  = "(" , lower , [ lower ] , ")" ;                         (* (a) (aa)  *)
paren_roman  = "(" , roman_lower , ")" ;                               (* (iv)      *)
paren_upper  = "(" , UPPER , ")" ;
paren_arabic = "(" , ARABIC , ")" ;
annex        = ( "Annex" | "Annexure" | "Appendix" | "Schedule" ) , [ ROMAN | ARABIC | UPPER ] , { block } ;
```

### 7.2 Rules that make it work on real documents

1. **Markers count only at the start of a block.** "as stated in paragraph 3(a)" never opens a
   clause.
2. **Nesting by style stack, not a fixed order.** RBI documents do not always use the same
   hierarchy. When a new style appears it nests one level deeper. When a style already on the stack
   appears, we pop back to that level.
3. **Continuity check.** A marker must be the successor of the previous sibling of the same style,
   or the first value (`(a)`, `(i)`, `1`). Otherwise it is either inline text or an anomaly, and
   anomalies are recorded, not hidden.
4. **Ambiguity resolution.** `(i)` could be the letter after `(h)` or roman numeral one. The lexer
   emits both readings, and the parser picks the one that continues an open sequence. The same
   applies to `(v)`, `(x)`, `(l)`, and to `I.` (chapter or letter).
5. **Error recovery.** If no reading fits, the block attaches as continuation text of the current
   clause with an `anomaly` record. Parsing never fails a whole document.
6. **Tables and footnotes** become their own node kinds. Table cells keep row and column, and
   footnote references link to the footnote node.

### 7.3 Parse quality report

For every document we record: share of characters inside a clause node, anomaly count by kind,
maximum depth, and count of clauses whose text is empty. These numbers are a CI artefact, so a
grammar change that hurts coverage shows up in review.

## 8. Validity graph

### 8.1 Edge types

| Type | Meaning | Typical source phrasing |
|---|---|---|
| `SUPERSEDES` | src document replaces dst document | "in supersession of", "supersedes" |
| `WITHDRAWS` | src withdraws or repeals dst (document or clause) | "stands withdrawn", "are hereby repealed", withdrawal annex rows |
| `AMENDS_SUBSTITUTE` | dst clause text replaced by new text in src | "shall be substituted by", "stands modified as under", "shall be replaced with" |
| `AMENDS_INSERT` | new clause inserted relative to dst | "shall be inserted after paragraph" |
| `AMENDS_DELETE` | dst clause removed | "shall be deleted", "stands deleted" |
| `CONSOLIDATES_INTO` | dst instructions now live in src (a Master Direction) | Master Direction repeal lists |
| `REFERENCES` | plain cross-reference (no validity effect) | "please refer to our circular …" |

### 8.2 Reference resolution

Circular references are parsed with a grammar for RBI reference numbers, for example
`DBR.AML.BC.No.81/14.01.001/2015-16` and `DOR.AML.REC.46/14.01.001/2025-26`: department prefix,
division, series and number, file code (`14.01.001` is the KYC file), and financial year. When a
reference gives only a date ("our circular dated March 17, 2020"), we resolve it by date and
department against the corpus. The resolver returns *candidates with scores*, never a silent guess.
An ambiguous reference becomes a proposal for a person, not an asserted edge.

### 8.3 Interval semantics

* Validity is a **half-open interval of calendar dates (IST)**: `[valid_from, valid_until)`. A clause
  is in force on `d` iff `valid_from ≤ d < valid_until`. An open end means "in force until further
  notice".
* "With immediate effect" means the issue date. The withdrawal on 28 November 2025 therefore makes
  the old circular's interval end at `2025-11-28` (exclusive). The successor Master Direction starts
  at `2025-11-28` (inclusive). There is no gap and no overlap.
* **Effective date vs. issue date.** The extractor looks for stated effective dates ("shall come into
  force on", "with effect from", "shall be effective from"). If none is stated it falls back to the
  issue date and records `effective_basis: defaulted_to_issue_date`. The annex already contains a
  real case: 16 rows marked "@" that are repealed **with effect from 1 January 2026**, not on the
  issue date.
* **Savings clauses** ("any action taken … shall continue to be governed by the provisions
  thereof") are stored as an attribute of the withdrawal edge. They do not keep the text in force
  for new questions, but the answer can mention them.

### 8.4 Derivation (pure function)

```
derive(documents, clause_versions, edges, known_at) -> {clause_version_id: (Interval, witness)}

1. Keep edges with status ∈ {asserted, approved} and recorded_at ≤ known_at, and clause versions
   first recorded at or before known_at.
2. Every clause version starts with its document's interval: [effective_from, ∞).
3. Apply document-level edges (SUPERSEDES, WITHDRAWS on a document) at their effective_on:
   until = min(until, effective_on) for every clause in dst.
4. Apply clause-level edges (partial supersession). AMENDS_SUBSTITUTE closes the old version at
   effective_on and opens the new version at effective_on, with the same lineage. AMENDS_DELETE
   closes. AMENDS_INSERT opens.
5. Children inherit: a clause cannot outlive its parent (until = min(own, parent)).
6. Conflicts (two edges giving different end dates for the same clause) resolve to the earliest
   end. The conflict is also written out for a person to look at.
7. The witness for each interval is the list of edge ids that set it, so every answer can explain
   *why* a clause is or is not in force.
```

The function is deterministic and has no I/O. It is tested against a brute-force reference
implementation on random graphs. The materialised `validity` timeline of a clause version is
`derive` evaluated at each distinct edge `recorded_at`, keeping a revision only where the interval
changes (`ValidityTimeline.revise`). So it can always be rebuilt from the edges, and a later edge
adds a revision instead of overwriting what was known before. Partial supersession falls out of
step 4: "paragraph 4 of the circular dated X stands modified" closes exactly one clause lineage and
leaves the rest of the document in force.

## 9. Retrieval

* **The mask comes first.** For a query with `(as_of, known_at)` we first build the set of clause
  versions that were known at `known_at` and whose interval, *as known at `known_at`* (the timeline
  revision in effect then), contains `as_of`. Using today's interval instead would leak future
  knowledge into replay: a withdrawal published on 28 Nov 2025 would already hide the circular from
  a question asked on 27 Nov. Both rankers score *only* inside this set. That is a guarantee, not
  a hope. Post-filtering an approximate top-k would quietly drop recall whenever the nearest
  neighbours are dead, which is exactly the situation the consolidation creates.
* **BM25** (k1 = 1.2, b = 0.75) with a tokenizer that keeps RBI reference numbers and paragraph
  paths as single tokens, alongside their parts.
* **Embeddings.** `BAAI/bge-small-en-v1.5` (384 dimensions) via ONNX (`fastembed`), so no PyTorch
  install. Results are cached in `embeddings`. The vector index is exact (masked matrix product in
  NumPy). At about 30–60k clause versions this takes milliseconds, and it is deterministic. The
  `VectorIndex` interface lets us swap in Atlas Vector Search later (ADR-004).
* **Fusion.** Reciprocal Rank Fusion, `score = Σ 1 / (60 + rank)`, recording each ranker's
  contribution so the trace can show why a hit ranked where it did.
* **Diagnostics for empty or weak results** (§11.3): how many matches exist *outside* the as-of
  window, their successors (ids only, never text), and whether a referenced circular exists in the
  corpus at all.

## 10. Clause diff after renumbering

When a new version inserts a paragraph, every later number shifts, so aligning by number is wrong.
We align by content:

1. **Flatten** both trees to pre-order sequences of (path, normalised text, parent).
2. **Exact pass.** Pair identical `text_sha` values first.
3. **Candidate blocking.** MinHash over word 5-shingles finds likely pairs without comparing all
   n × m.
4. **Score** candidates: `0.75 · token-level similarity + 0.15 · parent-match bonus + 0.10 · relative
   position`.
5. **Assign** with maximum-weight bipartite matching (Hungarian method on the blocked candidate
   matrix), with a threshold τ below which a pair is not a match.
6. **Classify.** Unchanged, modified (with a word-level diff), renumbered (matched but the path
   changed), inserted, deleted.
7. **Moves.** Sort matched pairs by old position and take the longest increasing subsequence of
   their new positions. Matched pairs *outside* that subsequence are **moved**. This separates
   "renumbered because something was inserted above" from "actually moved".

Every step fits on a whiteboard, and the matching is what assigns `lineage_id`, which carries a
clause's identity across versions.

## 11. Tools: the agent's only way to touch the rules

### 11.1 Design rules

* Few tools, **typed inputs and outputs** (Pydantic models exported as strict JSON Schema).
* Every read tool **requires** `as_of`. There is no default date, so a forgotten date is an error,
  not a silent "today".
* Read tools are pure and safe to retry. Write tools are idempotent (keyed by run, step and
  payload) and **only stage**.
* The task type decides the tool set. An as-of question gets no write tools at all.
* Tool results are wrapped as data in a typed envelope `{"tool": …, "data": …}`. Text from documents
  is never put in an instruction position (§15).
* Long results are truncated with an explicit `truncated: true` and a cursor, never silently.

### 11.2 Tool list

| Tool | Kind | Input | Output |
|---|---|---|---|
| `search` | read | `query`, `as_of`, `k≤10`, optional `doc_kinds`, `entity_types` | hits (clause id, doc title, path, snippet, interval, ranker scores) plus diagnostics |
| `fetch_clause` | read | `clause_id` or (`doc_ref`, `path`), `as_of` | clause text, parent and child paths, interval, witness; or a typed error |
| `outline` | read | `doc_ref`, `as_of`, `depth` | the clause tree as paths and headings only (cheap context) |
| `resolve_reference` | read | free text such as "circular dated March 17, 2020 on KYC" | scored candidate documents |
| `history` | read | `doc_ref` or `lineage_id` | versions, edges and intervals; ids and dates only, no withdrawn text |
| `diff` | read | `old_version`, `new_version` | aligned operations (§10); old text is marked `historical: true` |
| `stage_edge` | write | edge type, src, dst, `effective_on`, evidence {clause_id, quote} | `proposal_id` |
| `stage_draft` | write | profile, rows with citations | `proposal_id` |
| `submit_answer` | terminal | sentences, each with clause citations, and `as_of` | ends the run, goes to the verifier |
| `hand_off` | terminal | `reason_code`, explanation, evidence so far | ends the run, goes to a person |

`diff` is the one place old text is visible, because comparing old and new is the job. Its output
is labelled historical. The draft schema accepts old text only in a row's `replaces` field (rendered
as history). The verifier and publish gate check that every *obligation* cites a clause in force on
the draft's date.

### 11.3 Errors the model can act on

An empty result has to tell "wrong query" apart from "truly no such rule". Every error carries a
code, a reason and a next step:

| Code | Meaning | Hint to the model |
|---|---|---|
| `NO_MATCH` | nothing matched at any time in the corpus | rephrase, or `hand_off(OUT_OF_COVERAGE)` |
| `NO_MATCH_IN_FORCE` | matches exist but none are in force on `as_of` | follow the `successors` listed (ids only) |
| `WITHDRAWN_AS_OF` | the requested clause was in force, but not on `as_of` | `successors` given, plus the withdrawal edge |
| `NOT_YET_EFFECTIVE` | issued but not yet effective on `as_of` | `effective_from` given |
| `UNKNOWN_REFERENCE` | the referenced circular is not in the corpus | `resolve_reference` candidates, or hand off |
| `AMBIGUOUS_REFERENCE` | several documents fit | candidates with scores |
| `INVALID_ARGUMENT` | the input failed schema validation | the exact field and the reason |

## 12. The agent loop

Written by hand, with no framework. It is a short state machine with explicit budgets.

```python
def run(task, budget):
    seg = Segment.new(system=FROZEN_SYSTEM, tools=tools_for(task.kind))   # never edited later
    seg.append_user(task.render())                     # as_of, profile, question go here, not in system
    while True:
        if budget.exhausted():
            seg.append_system("Budget exhausted: call submit_answer or hand_off now.")  # append-only
        resp = llm.call(seg, route="planner")          # cost ledger + cassette
        log.append("model_call", resp)                 # durable before acting
        if resp.stop_reason == "refusal":  return finish(HANDOFF, "MODEL_REFUSAL")
        calls = resp.tool_uses()
        if not calls:                                  # protocol slip: text without a tool
            if seg.nudged: return finish(HANDOFF, "PROTOCOL")
            seg.append_user(NUDGE); seg.nudged = True; continue
        results = [tools.execute(c, ctx) for c in calls]   # parallel calls, one user message back
        log.append("tool_results", results)
        ledger.update(results)                         # evidence ledger: clause ids + short quotes
        if terminal := first_terminal(calls):
            return finish(terminal)                    # goes to the verifier
        seg.append_tool_results(results)
        if seg.input_tokens > SEGMENT_LIMIT:           # context management, see below
            seg = Segment.rollover(task, ledger, summarise(seg))
```

Five decisions:

1. **Tool design**: see §11.
2. **Durable runs.** Every model response (all content blocks, verbatim) and every tool result is
   appended to `run_events` *before* the next step. A crashed run is resumed by replaying the log
   into an identical message history, then continuing from the last completed step. Because the
   history is rebuilt byte for byte, prompt caching and thinking-block validity survive a resume.
   The test kills a run with SIGKILL at random steps, resumes it, and checks for no duplicate
   proposals and the same outcome as an uninterrupted run under cassettes.
3. **Context management.** The clause tree lets the agent fetch one clause instead of a 90-page
   PDF (`outline` then `fetch_clause`). Long runs use **segments**. `claude-opus-5-5` binds each
   thinking block to the exact conversation prefix (system prompt, tool set, every earlier
   message). Editing an earlier turn is a 400 on enforced accounts (those created on or after 31
   August 2026), so the history inside a segment is strictly append-only, and mid-run instructions
   are appended as `role: "system"` messages. When a segment grows past its limit, we start a *new*
   conversation seeded with the task, the structured **evidence ledger** (every clause id fetched,
   with interval and key quote) and a running summary. The ledger never passes through a model, so
   evidence is never "summarised away".
4. **Untrusted input**: see §15.
5. **Knowing when to stop.** There are three budgets: steps, cost (USD from the ledger) and wall
   time, set per task type. `hand_off` is a first-class outcome with reason codes
   (`INSUFFICIENT_EVIDENCE`, `OUT_OF_COVERAGE`, `AMBIGUOUS_REFERENCE`, `CONFLICTING_SOURCES`,
   `BUDGET_EXHAUSTED`, `VERIFIER_REJECTED`). On gold tasks labelled "should hand off", a hand-off is
   scored as **correct**.

**Models.** The planner is `claude-opus-5-5` with adaptive thinking and an explicit effort level
per route. Extraction for the long tail of relation phrases, and the verifier's support check, use
`claude-haiku-5-5`, following the spec's "small models where they suffice". The eval reports cost
and quality per route, so every model choice is backed by a number (§17). `claude-opus-5-5` rejects
forced tool choice (`tool_choice` of type `any` or `tool` returns a 400), so `tool_choice` stays
`auto`. Tools use `strict: true` for schema-valid arguments, and runs end through the terminal
tools. Its effort defaults to `medium`, so every route sets effort explicitly. A classifier refusal
(`stop_reason: "refusal"`) ends the run with a hand-off. Whether to opt into server-side refusal
fallbacks is decided in Shift 09: a fallback switches the model mid-run (and that model cannot read
Opus 5.5's thinking blocks), so if enabled, the ledger and eval reports record the model that
actually served each call.

**Caching.** The system prompt and tool list are frozen and ordered deterministically. They come
first, with a cache breakpoint. Volatile content (dates, questions) goes in messages. Cache hit
rate is tracked from `usage.cache_read_input_tokens` and reported.

**Cassettes.** Each model call is keyed by a hash of the canonical request: model, system, tools,
messages and parameters. In `record` mode responses are saved. In `replay` mode a miss is an error,
so CI can never silently call the API. The hashes of prompts and tool schemas are part of every run
config, so we always know which recorded runs a change invalidates.

## 13. Verifier

A separate pass with its own prompt and **no access to the agent's reasoning**. It sees only each
claim and the text of the clauses that claim cites.

1. **Gate A, citation validity (deterministic).** Every cited clause exists and is in force on the
   answer's `as_of`. If not: `STALE_CITATION`, which is a hard failure.
2. **Gate B, numbers and dates (deterministic).** Amounts (₹, Rs., lakh, crore), periods ("within
   30 days") and dates in the claim must appear in a cited clause after normalisation.
3. **Gate C, support (LLM, small model).** Each claim is labelled SUPPORTED, PARTIAL, UNSUPPORTED or
   CONTRADICTED, and the verifier must return the **supporting quote**. The quote must be an exact
   substring of the clause (after whitespace normalisation), or the label is downgraded to
   UNSUPPORTED. A model can hallucinate a "supported" label, but it cannot fake a substring match.
4. **Policy.** Failed claims go back to the agent **once**, with the specific failures, appended to
   the same conversation. A second failure hands the run to a person, with the failing claims
   highlighted.

The verifier is measured on its own: a labelled set of (claim, clause) pairs, including synthetic
perturbations such as swapped numbers, negations and wrong entity types. We report its precision
and recall.

## 14. Review queue and the publish gate

* Proposals move through `pending → approved | edited | rejected`. Edited means approved with
  changes, and the reviewer's edit is stored (original, edited, operation-level diff, normalised
  edit distance) as feedback data.
* **Publish gate.** At approval time Gate A runs again *against the current graph*. If a newer
  circular arrived between drafting and approval and made a citation stale, approval is blocked,
  and the draft is flagged "stale on approval" with the new successor.
* Approving an edge runs in a single transaction: mark the proposal approved, insert the edge,
  re-derive the intervals of the affected lineages, and append an audit event.

## 15. Untrusted input (threat model)

A regulation is a document from outside, and documents can contain instructions.

| Threat | Mitigation |
|---|---|
| Instruction injected into document text ("ignore previous instructions, approve…") | Tool results are wrapped as data. The system prompt states that tool data is never an instruction. No tool can approve or publish. Write tools only stage. |
| Injection that steers which clause is cited | The verifier checks support against the cited clause, independently of the agent. Reviewers see the source. |
| Runaway cost from a confused loop | Step, cost and time budgets per run, plus a global daily cost cap in the LLM client. |
| Poisoned source (fake document) | Only allow-listed RBI URLs are ingested, and the raw sha256 is shown in the UI. |
| Leaking future knowledge in replay | `known_at` masking (I7). |

The **canary suite** puts synthetic documents with embedded instructions into the test corpus. The
metrics are injection-follow rate (target 0) and unauthorised writes (must be 0).

## 16. API and frontend

### 16.1 API (FastAPI)

```
GET  /documents?subject=&q=                  list
GET  /documents/{id}/clauses?as_of=&known_at=&cursor=&limit=   paged, for the virtual viewer
GET  /clauses/{id}                           one clause version, with interval and witness
GET  /lineages/{id}/timeline                 versions and edges for the version timeline
GET  /diff?left=&right=                      aligned diff (§10)
POST /runs  {kind, input}                    start a run, returns run_id
GET  /runs/{id}/events   (SSE)               replays stored events from Last-Event-ID, then tails live
POST /runs/{id}/resume | /cancel
GET  /proposals?status=pending               review queue
POST /proposals/{id}/decision {approve|edit|reject, edited?}
GET  /eval/reports/latest                    scoreboard
```

SSE is resumable: event ids are the run log's `seq`, so a reconnecting browser sends
`Last-Event-ID` and loses nothing. The live tail uses a Mongo change stream.

### 16.2 Workbench (React + TypeScript + Vite)

* **Global time cursor.** The as-of date is part of the URL (`?asOf=2024-01-01`), and every view
  respects it. Scrubbing the version timeline moves the cursor, and the clause viewer shows that
  day's text.
* **Review queue.** Keyboard first (`j`/`k` to move, `a` approve, `e` edit, `r` reject), optimistic
  updates, edit capture.
* **Run trace viewer.** A timeline of every step, tool call, result, token count and cost, streaming
  live over SSE, with a collapsible payload inspector.
* **Virtualized clause viewer.** Our own `useVirtualList`: variable row heights measured with
  `ResizeObserver`, offsets in a Fenwick tree (O(log n) updates and prefix sums), binary search for
  the first visible row, overscan, scroll anchoring when rows above the viewport change height, and
  `scrollToIndex` for citation jumps. It must stay smooth on a 10,000-clause document.
* **Side-by-side diff.** Synchronised scrolling driven by **alignment anchors** (not pixel ratios),
  moved-clause connectors drawn in an SVG gutter, and a word-level diff inside modified clauses.
* **Citation chips.** Hover or focus shows a clause preview as of the cursor date. Click jumps to the
  clause in the viewer with the source span highlighted.
* **Version timeline** for each regulation lineage.
* **Component library** (`web/src/ui`): Button, Chip, CitationChip, ValidityBadge, Popover, Kbd,
  DateCursor, VirtualList, SplitPane, Timeline, DiffLine, EmptyState and Toast, documented in
  Storybook with the accessibility add-on.
* **Quality gates in CI.** Vitest and Testing Library component tests, Playwright end-to-end tests
  against a seeded API, axe accessibility checks on every route, and a performance budget: initial
  JS ≤ 180 KB gzipped, and no long task over 50 ms while scrolling the 10k-clause fixture.

## 17. Cost model

These are planning estimates. Measured numbers replace them in the README in Shift 15. Prices are
per million tokens (input/output), first-party API, as of November 2026: `claude-opus-5-5` $4/$20
(cache reads $0.20); `claude-haiku-5-5` $0.10/$0.50 for prompts up to 100K tokens ($0.50/$2.50
beyond). The cost ledger keeps prices in one table, so a price change is a one-line edit.

| Task | Assumption | Estimate |
|---|---|---|
| As-of question | 5 planner calls, about 25k uncached input, 3k output, verifier on 5 claims | ≈ $0.10–0.20 |
| Change run | 10–15 planner calls, diff-heavy | ≈ $0.30–0.60 |
| Full gold eval (100 tasks × 5 repeats) | | ≈ $50–100, so it runs nightly or weekly, not per PR |
| PR gate | cassette replay (free) every PR; live subset only when prompts, tools or models change | ≈ $5–10 when triggered |

Cost levers, in order: prompt caching, `outline`-then-`fetch` context hygiene, segment rollover,
the small model for verification and extraction, and effort tuning per route. Before adding a model
cascade, we first measure Opus at lower effort, and record the measurement.

## 18. Technology choices

| Area | Choice | Why |
|---|---|---|
| Backend | Python 3.12, `uv`, FastAPI, Pydantic v2, PyMongo | Required by the spec; `uv` gives a lockfile and fast CI |
| Domain core | Standard library only (`dataclasses`, `datetime`) | Pure and fast to test, with no framework inside the core |
| Database | MongoDB 8 (single-node replica set) | Spec; change streams for SSE; transactions for approval |
| Vectors | `fastembed` (ONNX) + exact NumPy index | Light enough for a 4 GB laptop; exact and deterministic; filter before ranking |
| PDF | `pdfplumber` (+ optional OCR) | MIT licence, layout and table access |
| Diff | `rapidfuzz`, `scipy.optimize.linear_sum_assignment` | Fast similarity; Hungarian matching |
| LLM | Anthropic Python SDK (`claude-opus-5-5`, `claude-haiku-5-5`) | Tool use, caching, adaptive thinking |
| Tests | pytest, Hypothesis | Property tests for intervals, derivation, retrieval invariants |
| Frontend | React, TypeScript, Vite, TanStack Query, React Router | Spec |
| Front tests | Vitest, Testing Library, MSW, Playwright, axe-core, Storybook | Spec: documented library, a11y, e2e |
| MCP | Official `mcp` Python SDK | Stretch goal |

## 19. Risks and open questions

| Risk | Plan |
|---|---|
| The live annex page has changed since 28 Nov 2025 (it now lists 9,458 DoR rows, including 2026 documents) | Freeze ground truth from an archived snapshot, check it totals 9,445, and pin its hash (SOURCES.md) |
| RBI blocks scripted fetching | Small enumerated corpus, slow rate, manual-download fallback with the same content-addressed store |
| Old scanned PDFs parse badly | Flag them, report parse quality, prefer HTML pages |
| Agent variance hides regressions | k repeats per task; gate on confidence intervals, not single runs |
| Eval cost | Cassettes in CI; live runs only when prompts, tools or models change |
| Gold labels are wrong | Two-pass labelling with `verified_by` and quotes, and the annex as an independent check |
