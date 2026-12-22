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

Regulation is versioned, but it is published as a stream of separate amending documents. One US
anti-money-laundering rule, the beneficial ownership reporting requirement (31 CFR 1010.380), has
had **ten versions in four years**: a placeholder published in 2022 that took effect on 1 January
2024, deadline extensions, an exemption update, an interim final rule on 26 March 2025 that
narrowed who must report, and a final rule on 14 August 2026 (SOURCES.md §4). Every blog post,
compliance memo and search index written against an earlier version is now quietly wrong, and so
is ordinary RAG: it retrieves by similarity, and last year's text, or a proposed rule that never
took effect, is just as similar to your question as the rule in force. InForce is an agent that
tracks what is in force **on a given date**, works out what each new rule changes and who it
affects, and drafts updated obligations for a person to approve. The point is that **its tools
enforce time**, so superseded text has no route into a draft.

## 2. Invariants (what makes this more than an LLM wrapper)

These are the properties the system is built to guarantee. Each one has a test or a metric that
proves it (§16, EVALUATION.md).

| # | Invariant | Enforced by | Proven by |
|---|---|---|---|
| I1 | **Time is enforced by tools, not prompts.** Every read path takes `as_of`, and filtering happens *before* ranking. | `retrieval.asof` mask applied inside BM25 and vector scoring | Property test: no tool result is ever outside its validity interval; tool-level stale rate = 0 |
| I2 | **Dead text has no route to a draft.** There are three independent gates: the retrieval filter, the verifier's citation check, and the publish gate. | `tools/`, `verify/`, `review/publish` | Ablation: with any one gate off, the stale rate stays at 0; with all three off, it rises towards the B0 baseline |
| I3 | **The model proposes; people decide.** Write tools only stage proposals. No tool can approve or publish. | Tool registry has no publish capability; approval is an HTTP action that needs a reviewer identity | Injection-canary suite: 0 publishes, 0 unapproved graph changes |
| I4 | **Deterministic first, LLM for the residue.** The parser, reference resolver, relation extractor, interval derivation and diff are plain code. The LLM plans, reads and drafts. | Module boundaries; the LLM never computes validity | Rules-only ablation reported next to the agent |
| I5 | **Never grade with our own graph.** Ground truth is external: eCFR's point-in-time text and version history, and a hand-labelled gold set. | `eval/ground_truth/` is frozen, hashed and built independently of `graph/` | Gold labels carry `verified_by`; the frozen eCFR version index is hashed and pinned |
| I6 | **Everything is replayable.** Raw files are content-addressed, the run log is append-only, and model responses are recorded as cassettes. | `ingest.store`, `agent.runlog`, `llm.cassette` | Kill-and-resume test; the CI eval runs offline from cassettes |
| I7 | **Bitemporal validity.** *Valid time* ("in force when?") is kept apart from *knowledge time* ("known to InForce when?"). | Every edge and clause version carries `recorded_at`; reads take `known_at` | Replay benchmark runs with `known_at` = replay clock, so no future knowledge leaks in |

I7 is what makes the replay benchmark honest. When we replay 2016 to 2026 in date order, a question
asked "as of 2019-03-01, known at 2019-03-01" must not see a rule published in 2020, even though
the database already holds it. It also separates "published" from "in force": a rule published on
30 September 2022 and effective on 1 January 2024 is known from the first date and in force only
from the second.

## 3. Scope

### 3.1 Subject area: US AML/CFT (Bank Secrecy Act regulations)

**31 CFR Chapter X**, the regulations FinCEN administers under the Bank Secrecy Act: customer
identification, customer due diligence and beneficial ownership, currency transaction and
suspicious activity reporting, recordkeeping, special measures. Why this corpus (SOURCES.md,
ADR-011):

* **Clean terms.** US Government works are public domain, and both sources are official APIs.
* **Real versioning, with external ground truth.** 294 section entries, 404 versions on 45 amendment
  dates since 2016-12-23. eCFR serves any section's text as it stood on any day, so validity can be
  scored without trusting our own graph.
* **Structured amendments.** Federal Register rules state their changes as amendatory instructions
  ("Revising paragraph (a)(1)(i)", "Redesignating paragraph (a)(1)(iv) as (a)(1)(iii)"), with
  explicit effective dates that often differ from publication dates.
* **Natural decoys.** 68 proposed rules that were never in force, preambles that discuss
  alternatives, and superseded versions.
* **"Who does this affect?" is real.** Part 1010 applies generally, and each later part targets one
  kind of institution (1020 banks, 1021 casinos, 1022 money services businesses, 1023
  broker-dealers, 1024 mutual funds, and so on).

### 3.2 Company profiles (for impact drafts)

A profile is a structured description, not free text:

```yaml
id: msb-digital-remittance
institution_types: [money_services_business]   # maps to Part 1022 (plus Part 1010)
activities: [money_transmission, prepaid_access]
customer_types: [individual, legal_entity]
channels: [digital]
```

The profiles we ship are bank, money services business, broker-dealer, mutual fund and casino.
Applicability is decided in two layers. First, structurally: which parts apply (1010 always, plus
the institution's own part). Second, by paragraph: conditions such as "a covered financial
institution that opens an account for a legal entity customer ...".

### 3.3 Non-goals

Other regulators and other CFR chapters (except as cross-reference targets), statutes (31 U.S.C.)
beyond what the rules quote, agency guidance and FAQs, legal advice, and multi-tenant SaaS
concerns.

## 4. Architecture

```
                         ┌──────────────────────── offline / batch ───────────────────────┐
  eCFR + FR APIs ─────►  │ ingest ─► raw store (sha256) ─► extract ─► parse ─► clause trees │
  (API only, polite)     │                                              │                  │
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
  ingest/      polite API fetcher, content-addressed store, eCFR and Federal Register adapters
  parse/       XML extraction, paragraph-marker lexer, clause-tree parser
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
| `fetch_log` | `_id` = `h(url, started_at, attempt)`, `url`, `attempt`, `started_at`, `status`, `sha256` and `bytes` (a response) or `error` (a network failure) | One row per fetch attempt, mirrored from the catalog by `inforce load`. Raw bytes live on disk at `data/raw/ab/abcdef…` (content-addressed); validators (`etag`, `last_modified`) live in the catalog's HTTP cache. |
| `documents` | `_id` (e.g. `ecfr:31/1010.230@2016-12-23`, `fr:2025-05199`), `source_kind` (ecfr_section_version, fr_document), `citation` (`31 CFR 1010.230`, `90 FR 13688`), `title`, `kind`, `published_on`, `effective_from`, `effective_basis`, `cfr_refs`[{title, part, section?}], `source`{url, sha256, content_type}, `lineage_id`, `version_label`, `ecfr`{part, subpart, version_date, issue_dates, substantive, removed, reserved_range, heading} or `fr`{document_number, type, action, effective_on, correction_of, cfr_references, dates_statement, action_statement, rin, regtext_parts, amendatory_instructions, quoted_sections, first_page, last_page}, `parse`{status, error, placeholder, text_sha, text_preserved, quality, anomalies} | `kind` ∈ section, rule, interim_final_rule, proposed_rule, order, correction, notice (`domain.DocKind`). `effective_basis` records *how* we know the effective date: here `ecfr_version_date` or `fr_effective_on` (the API field); the derivation's own date for each rule, read from its DATES statement first (`stated`, `immediate`, then `fr_effective_on`, `defaulted`), is on its edges (`graph.dates`, Shift 06). `published_on` is the first eCFR issue date of a section version (knowledge time), or the Federal Register publication date. `lineage_id` groups the versions of one section (`ecfr:31/1010.230`). `parse.status` ∈ parsed, no_text (reserved ranges, a removed section, documents without XML), failed. |
| `clause_versions` | `_id` = `h(doc_id, path, text_sha)`, `doc_id`, `lineage_id`, `path` (`b/1`, `a/2/ii/A/1`, `supplementary/regtext-2/sec-1010.380/a/1/i`; `""` is the document itself), `kind`, `marker`, `heading`, `level`, `ordinal`, `text`, `text_sha`, `parent_id`, `order`, `depth`, `span`{char_start, char_end}, `attrs` (table rows, page, `elided`, …), `validity`[{recorded_at, valid{from, until} or null, witness[edge ids]}], `first_recorded_at` (= `validity[0].recorded_at`, kept for indexing) | One row per *version* of a clause, for every node of every tree (sections and Federal Register documents alike). `lineage_id` is stable across versions: provisionally `h(document lineage, path)`, which is right for every clause that keeps its path; The true lineage through renumbering and moves is on the derived rows, from the derivation's edges (ADR-017); the alignment diff (§10) checks it. `validity` is the bitemporal timeline (I7, ADR-002, `domain.timeline`): each revision says what we believed about the interval from `recorded_at` on, and `valid: null` records "known never to have been in force". On these source rows it stays empty: the derivation materialises it on `derived_clauses` and `section_versions`, and can always rebuild it from the edges (ADR-017). |
| `edges` | `_id`, `type`, `src`{doc_id, path?}, `dst`{doc_id, path?}, `effective_on`, `evidence`{quote}, `extractor` (`rule:amendatory_instruction`, `rule:dates_statement`, `llm:<model>`, `human:<id>`), `confidence`, `status`, `recorded_at`, `decided_by`; for an amendment also `action`, `pairs`, `edit`, `effective_basis`, `effective_flags` | The validity graph. `status` ∈ asserted (high-precision rule), proposed (agent), approved, rejected. Only asserted and approved edges feed the derivation. `src` is the instruction (`fr:2025-05199#supplementary/regtext-2/amdpar-4`), `dst` the section lineage and path it acts on (`ecfr:31/1010.380#a/1/iv`); a `DELAYS` edge goes document to document. |
| `section_versions` | `_id` = `derived:31/<section>@<start>~<content hash>`, `section`, `lineage_id`, `start`, `heading`, `clause_ids` (document order), `validity`[{recorded_at, valid{from, until} or null, witness[edge ids]}], `first_recorded_at` | A section as the derivation says it reads over an interval (§8.5). Written by `inforce graph`. |
| `derived_clauses` | `_id` = `h(section, lineage, path, kind, marker, heading, text_sha, run)`, `section`, `section_lineage_id`, `lineage_id`, `path`, `kind`, `marker`, `heading`, `level`, `text`, `text_sha`, `source` (the clause version or edit its text came from), `validity`, `first_recorded_at` | A clause version in force: one clause at one path with one text, over the run of section versions it appears in unchanged. This is the text the read tools serve (Shift 07); `clause_versions` keep the sources (ADR-017). |
| `runs` | `_id`, `kind` (ask, change_run, impact_draft, replay), `input`, `config`{models, prompt_sha, tools_sha, budgets}, `status`, `totals`{steps, tool_calls, tokens, cost_usd} | |
| `run_events` | (`run_id`, `seq`) unique, `type`, `payload`, `usage`, `cost_usd`, `ts` | Append-only. The unique index makes appends idempotent, so a replayed write is a no-op. This one log feeds resume, the trace viewer and the benchmark. |
| `proposals` | `_id`, `run_id`, `kind` (edge, draft), `payload`, `idempotency_key` = `h(run_id, step, payload)`, `status` | Written only by write tools. |
| `drafts` | `_id`, `profile_id`, `trigger_doc`, `rows`[{change: new/changed/removed, obligation, applies_to, effective_from, citations[], replaces?}] | |
| `reviews` | `proposal_id`, `decision`, `reviewer`, `original`, `edited`, `edit_ops`, `edit_distance`, `decided_at` | Reviewer edits become feedback data. |
| `embeddings` | `_id` = `h(model, text_sha)`, `vector` (float32 bytes) | Cache, so no text is ever embedded twice. |
| `eval_results` | `suite`, `system`, `git_sha`, `task_id`, `repeat`, `metrics`, `run_id` | |

**Who writes what.** The derivation (`inforce graph --load`) owns `edges`, `section_versions` and
`derived_clauses`, and rewrites them to mirror its output exactly (a second run changes nothing;
`inforce load` never touches them). The loader (`inforce load`, `store.load`) owns every field of
`documents` and every `clause_versions` field except `validity` and `first_recorded_at`, which stay
empty: the in-force text and its validity are the derived rows (ADR-017). It writes all of its
fields on every load (absent values as `null`), so a reload can never leave a stale value behind;
the derivation's fields are written only when a row is first inserted, so a reload never resets
them. A document's clause set is replaced stale-rows-first, so a path whose text changed (same
path, new id) never meets its old row on the unique `(doc_id, path)` index. A second load of the
same data writes nothing (tested on both stores).

**Indexes** (`store.schema`): `documents` on `(source_kind, kind)`, `citation`,
`(lineage_id, effective_from)`, `published_on`, `cfr_refs.part`; `clause_versions` on
`(doc_id, path)` unique, `(doc_id, order)` for paging, `lineage_id`, `text_sha`,
`first_recorded_at`; `fetch_log` on `(url, started_at)` and `sha256`; `edges` on `src.doc_id`,
`(dst.doc_id, dst.path)`, `(type, status)`, `recorded_at`; `section_versions` on
`(section, start)` and `first_recorded_at`; `derived_clauses` on `lineage_id`, `(section, path)`,
`text_sha` and `first_recorded_at`.

Mongo runs as a **single-node replica set**, so change streams can drive live SSE and multi-document
transactions can make approval atomic (approve the proposal, write the edge, re-derive the
affected intervals).

## 6. Ingest

* **API only** (ADR-012). A hard allow-list of URL patterns: the eCFR versioner API and the
  Federal Register `api/v1` endpoints, plus the full-text XML URLs the Federal Register API returns.
  HTML pages are never fetched; both sites reserve programmatic access for their APIs.
* **Politeness.** At most one request per 1.5 s per host, exponential backoff with jitter on 429 and
  5xx, conditional GET (`If-None-Match` / `If-Modified-Since`), compression (required by the eCFR
  full-text endpoint), and an honest `User-Agent` naming the project.
* **Enumerated corpus.** The work list is derived from API listings: every version of every Chapter
  X section (one request per part), then one full-text request per section version, and every
  FinCEN rule and proposed rule. Nothing is re-fetched unless asked.
* **Resumable.** The catalog is checkpointed every 25 records, so a run killed from outside loses
  little. A text that still fails after retries is recorded and skipped, and the next run retries
  only the failures. Three failures in a row stop the run: the network or the API is down.
* **Idempotency.** Raw bytes are stored by sha256, so re-fetching an unchanged file adds nothing.
  Metadata records are keyed by deterministic ids and written in canonical form. Running ingest
  twice changes nothing; a test proves it by comparing collection hashes before and after.
* **Freshness.** `titles.json` reports `up_to_date_as_of` for title 31, recorded with every run, so
  every answer can say how current its data was.
* **Fixtures.** Tests never touch the network. A committed fixture set of real API responses
  (public domain) covering every edge type drives parser, graph and tool tests.

## 7. Structure parser

The parser turns a section's XML into a **clause tree**. eCFR marks up sections and paragraphs but
not their nesting: every paragraph is a flat `<P>` whose marker is inline text. So the parser works
like a compiler front end: a lexer for paragraph markers, and a parser with explicit nesting rules.

### 7.1 Paragraph grammar

The CFR convention for paragraph levels (Office of the Federal Register drafting style):

```ebnf
section     = head , { paragraph } , [ appendix ] ;
paragraph   = marker , { marker } , text ;        (* "(a)(1) Text" opens two levels at once *)
marker      = level1 | level2 | level3 | level4 | level5 | level6 ;
level1      = "(" , lower , ")" ;                 (* (a) (b) ... (z) (aa)            *)
level2      = "(" , ARABIC , ")" ;                (* (1) (2) ...                      *)
level3      = "(" , roman_lower , ")" ;           (* (i) (ii) ...                     *)
level4      = "(" , UPPER , ")" ;                 (* (A) (B) ...                      *)
level5      = "(" , italic ARABIC , ")" ;         (* (<I>1</I>) ...                   *)
level6      = "(" , italic roman_lower , ")" ;    (* (<I>i</I>) ...                   *)
```

### 7.2 Rules that make it work on real documents

1. **Markers count only at the start of a paragraph.** "as described in paragraph (b)(1) of this
   section" never opens a clause. A marker must be followed by whitespace, another marker or the
   end of the text.
2. **Several clauses can open in one paragraph.** `(b)(1) Text`, `(D) (1) Text`, and markers
   separated by a heading or lead-in, in the three styles found in the corpus:
   `(h) *Exemptions.* (1) …` (period), `(2) *Check casher*—(i) …` (em dash),
   `(a) *Customer Identification Program …* - (1) …` (spaced hyphen), and a short lead-in ending in
   a colon or em dash before a first value (`(e) *Covered financial institution* means: (1) …`).
   Each opened clause owns the text up to the next opened marker, so `(h)` gets the heading and
   `(1)` gets the rest.
3. **Ambiguity is resolved by search, not by local guessing.** The lexer returns every reading
   (`(i)`: letter nine or roman one; `(ii)`: the doubled letter after `(hh)` or roman two). The
   parser's state is the stack of open `(level, ordinal)` pairs, and each paragraph may continue it
   as the next sibling or the first child (free), or, at a cost, as a gap (2), a duplicate (3), an
   unclosed marker (+1), or plain text when nothing fits (4). Hypotheses that reach the same stack
   are merged, which loses nothing because the future depends only on the stack: an exact dynamic
   program over the whole section (Viterbi), so later paragraphs settle earlier ambiguities. Ties
   are broken towards the deeper reading. On the corpus no parse depends on that tie-break (tested
   by parsing every section with the tie-break reversed).
4. **Error recovery.** Anomalies (`sequence_gap`, `duplicate_or_backwards`,
   `child_does_not_start_at_first`, `unclosed_marker`, `skipped_level`, `marker_read_as_text`) are
   recorded with the clause path and never stop a parse. A duplicate gets a unique path (`a/1~2`).
5. **No text lost or moved.** Every character of the section is in exactly one clause, and the
   clauses read in pre-order follow document order exactly (checked on every parse in the tests and
   on all 342 section versions and 140 Federal Register documents of the corpus). To keep the
   order, a block inside the section (a footnote after the paragraph that cites it, a note)
   attaches to the clause open at that point;
   blocks after the last paragraph (source citation, OMB approval, form images) attach to the
   section.
6. **Clause identity.** Paths join the markers' labels: `b/1`, `ff/4/iii/D/1/i`. Other blocks get
   `kind-n` names under their parent (`d/3/note-1`, `citation-1`). Clause text keeps the source
   characters exactly (only whitespace is collapsed); `text_sha` normalises further for hashing.
   Each clause has a span into the section's laid-out text (one line per clause, in order).
7. **Tables, notes and appendices** become their own node kinds; table rows keep their cells.
8. **Placeholders** (`<HEAD>1010.380 xxx</HEAD>` with an amendment link) parse to a section marked
   `placeholder: true` (SOURCES.md §2.3).
9. **Federal Register documents** (`parse.fr_xml`) parse into a document tree with three regions:
   the front matter and preamble (agency, action, summary, the `DATES` statement), the
   supplementary information, whose `<HD>` headings nest the commentary, and the trailer. Commentary
   is never regulatory text. Regulatory text is recognised by element, not by wrapper: newer
   documents wrap it in `<REGTEXT TITLE="31" PART="1010">`, but older ones and most proposed rules
   put `<PART>`, `<AMDPAR>` and `<SECTION>` straight into the supplementary information, so these
   elements close every open commentary heading. Each `AMDPAR` becomes an amendatory instruction
   node (with its number, `2.` or `a.`) for §8, and each quoted `<SECTION>` is parsed with the
   paragraph grammar in *fragment* mode, so a revised paragraph gets the same relative path
   (`a/1/i`) as the eCFR clause it replaces. In fragment mode the first paragraph may start
   anywhere, and an elision (`<STARS/>`, or "* * *" in a paragraph, which also marks that
   paragraph `elided`) makes the next gap free. The Federal Register prints italic markers with the
   parentheses inside the run (`*(1)*`, eCFR `(*1*)`), and its drafts sometimes set a marker in
   the wrong type (a roman `(1)` under `(A)`): such a *type slip* is accepted only for a clean move
   (next sibling or first child one level down), at a cost, and reported. The API serves the XML
   pretty-printed; the formatting whitespace is removed and the document's own spaces kept
   (SOURCES.md §3.1).

### 7.3 Parse quality report

For every parsed text (`parse.quality`), over its non-whitespace source characters:

* **coverage**: the share held by a node of a recognised kind, i.e. not `other` (an element the
  extractor does not know, or loose text between elements). Text is never dropped, so anything not
  covered is still in the tree, only unclassified. Target: median ≥ 98% (Shift 04).
* **share in marked paragraphs**: the share the paragraph grammar placed in the hierarchy.
* clause count, maximum depth, **empty clauses** (leaves with no text, apart from elision stars and
  images, which are empty by nature), anomalies by kind, and whether the text was preserved.

`inforce report` writes the report as JSON and Markdown to `eval/parse_quality/`, committed, so a
grammar change that hurts coverage or adds anomalies shows up in review. The report is
deterministic (sorted rows, no timestamps).

## 8. Validity graph

### 8.1 Edge types

| Type | Meaning | Typical source phrasing |
|---|---|---|
| `SUPERSEDES` | src document replaces dst document | a final rule replacing an interim final rule; "revise § X to read as follows" |
| `WITHDRAWS` | src removes dst (section, paragraph, or a whole earlier rule) | "remove § X", "remove and reserve § X", an effective-date delay or stay |
| `AMENDS_SUBSTITUTE` | dst paragraph text replaced by new text in src | "revising paragraph (a)(1)(i)", "in paragraph (c), remove the words '...' and add in their place '...'" |
| `AMENDS_INSERT` | new paragraph inserted relative to dst | "adding paragraph (a)(2)(vi)" |
| `AMENDS_DELETE` | dst paragraph removed | "removing paragraph (a)(1)(iii)" |
| `CONSOLIDATES_INTO` | dst paragraph renumbered into src's position (identity kept) | "redesignating paragraph (a)(1)(iv) as (a)(1)(iii)" |
| `DELAYS` | src moves the effective date of dst's changes (document to document) | "the effective date of the rule published ... at 89 FR 72156 is delayed until January 1, 2028" |
| `REFERENCES` | plain cross-reference (no validity effect) | "as defined in § 1010.100", "see 87 FR 59498" |

Redesignation is mapped onto `CONSOLIDATES_INTO` because it moves a clause's identity (lineage) to
a new path without ending it. That is exactly what the lineage machinery of §10 has to preserve.

**As built (Shift 06).** Each operation of a parsed instruction (`graph.instructions`) is one edge:
revise, revise introductory text or a heading, word edits and "remove and reserve" a paragraph are
`AMENDS_SUBSTITUTE` (the place and its lineage stay; reserving makes the text "[Reserved]");
adding a paragraph is `AMENDS_INSERT`; removing one `AMENDS_DELETE`; a redesignation
`CONSOLIDATES_INTO`; adding or revising a whole section `SUPERSEDES` (the rule's text replaces the
section's, or its absence); removing or reserving a section `WITHDRAWS`. A delay in a `DATES`
statement is a `DELAYS` edge, recorded when the delaying document is published.

### 8.2 Reference resolution

References are parsed with a grammar for US regulatory citations: CFR citations
(`31 CFR 1010.230(b)(1)`, `§ 1020.220(a)(2)(ii)(A)(1)`, `§§ 1010.311 through 1010.314`),
relative references ("paragraph (e) of this section", "this part"), Federal Register citations
(`87 FR 59498`), document numbers (`2022-21020`) and RINs (`1506-AB49`). Relative references are
resolved against the citing paragraph's own position. Amendatory instructions have their own small
grammar (verb, target paragraphs, ranges such as "(b)(1)(i)(D) through (F)", "as", "to read as
follows"). The resolver returns *candidates with scores*, never a silent guess. An instruction or
reference the grammar cannot resolve becomes a proposal for a person, not an asserted edge.

**As built (Shift 06).** `graph.citations` finds CFR, relative, Federal Register, document-number,
RIN, U.S.C. and statute-paragraph citations with their spans. `resolve` reads a designation every
way it can be read: from the section, when its first label can be a top-level paragraph (score
1.0), and, in a relative reference, under each enclosing paragraph of the citing one whose level
the label fits, nearest first (0.9, 0.7, ...). A reading whose paragraphs exist is kept; one that
names a missing paragraph is kept at 0.4 of its score only when no reading names existing ones,
and that is the evidence of a stale reference (SOURCES §2.5 lists the ten in the text in force).
Citations outside the corpus (other titles, other chapters, statutes) return no candidates and say
why. `graph.instructions` parses every amendatory instruction into operations, or reports it not
applicable (authority citations, headings, other titles and chapters, the pre-2010 Part 103) or
unparsed with a reason (one sentence of a paragraph, part of a table, an appendix, a printed-text
correction); nothing is guessed. Of the corpus's 698 instructions, 400 are parsed, 280 not
applicable and 18 unparsed (`eval/validity`). Two printed-text corrections of § 1010.821's penalty
table are applied (Shift 11, after the agent's correct citations of it were scored stale): a
rule's "[INSERT DATE OF PUBLICATION IN THE FEDERAL REGISTER]" reads as its publication date, as
its correction set it; and a correction that sets a table's far-right heading (C1-2023-00943)
becomes an edge of its own, in force and recorded from the correction's publication, as eCFR
applied it. Other corrections stay unparsed.

### 8.3 Interval semantics

* Validity is a **half-open interval of calendar dates**: `[valid_from, valid_until)`. A clause is
  in force on `d` iff `valid_from ≤ d < valid_until`. An open end means "in force until further
  notice".
* A rule "effective March 26, 2025" opens its new text at `2025-03-26` (inclusive) and closes the
  text it replaces at `2025-03-26` (exclusive). There is no gap and no overlap.
* **Effective date vs. publication date.** The extractor reads the document's `DATES` statement
  ("This rule is effective ...") and the API's `effective_on`, and records which it used in
  `effective_basis`. When they disagree, or a later rule delays or stays the date, the edge is
  flagged for review. Rules often take effect 30 or 60 days after publication, and some much later
  (§ 1010.380: published 2022-09-30, effective 2024-01-01).
* **Knowledge time** for a Federal Register document is its publication date. In replay a rule is
  invisible before it is published, even if it is already in the database.
* **Proposed rules** never open an interval. They can be read and cited only as proposals.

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
step 4: "Revising paragraph (a)(1)(i)" closes exactly one clause lineage and leaves the rest of the
section in force.

### 8.5 As built (Shift 06): derived section versions

The derivation works on **section trees**, which makes partial supersession exact. `graph.derive`
starts from every section as eCFR shows it on the baseline date (2016-12-23, the start of eCFR's
history) and applies the edges in order of effective date, publication date, document and
instruction order, as pure tree operations (`graph.sections`): the quoted text of a revision
replaces the paragraph with its subparagraphs, a "(1) * * *" placeholder keeps the old paragraph,
stars after a paragraph's own text stand for the paragraphs after it, an edit must find its words
exactly once (or "each place it appears"), a redesignation moves a clause's lineage with it, and
"(a)(3) as (a)(3)(i)" leaves an empty (3). An edge that cannot apply is a **conflict**, recorded
with its reason, and the section stays as it was. A proposed rule never applies; an edge effective
on or before the baseline is already in it; a delay moves a document's effective date from the
day the delay is published. Every edge of one effective date applies before that day's version
opens, so versions tile time with no gap or overlap.

Each version's witnesses are the edges that opened it. `graph.materialize` evaluates the
derivation at every knowledge point (the baseline and each day an edge or delay was recorded) and
keeps a `ValidityTimeline` per section version and per clause version (§5): what was believed from
each day on, with `valid: null` once a version is known never to have been in force (§ 1010.380:
the text published 2022-09-30 for 2024-01-01 was replaced, before it took effect, by rules of
2023-11-08 and 2023-11-30).

**Checks.** The derivation matches a brute-force oracle (which rebuilds the section from scratch
for every day) on 10,000 random graphs. A partial amendment ends exactly one clause version and
starts one with the same lineage. And it is compared with eCFR's own history (`graph.oracle`,
`eval/validity/report.md`): every later eCFR version, and every day the derived text changes, is a
match or an explained difference (a placeholder, eCFR showing text before or after it takes
effect, an eCFR error eCFR later corrected, an editorial change with no rule, an instruction the
grammar reports unparsed, or a day after eCFR's history ends); an unexplained one fails the run.

## 9. Retrieval

* **The mask comes first.** For a query with `(as_of, known_at)` we first build the set of clause
  versions that were known at `known_at` and whose interval, *as known at `known_at`* (the timeline
  revision in effect then), contains `as_of`. Using today's interval instead would leak future
  knowledge into replay: asked about 1 April 2025 with knowledge as of 25 March 2025, the system
  must still return the old text of § 1010.380, because the interim final rule that replaced it was
  published only on 26 March. Both rankers score *only* inside this set. That is a guarantee, not a
  hope. Post-filtering an approximate top-k would quietly drop recall whenever the nearest
  neighbours are superseded, which is exactly what happens right after an amendment.
* **BM25** (k1 = 1.2, b = 0.75) with a tokenizer that keeps CFR citations (`1010.230(b)(1)`),
  Federal Register citations and paragraph paths as single tokens, alongside their parts.
* **Embeddings.** `BAAI/bge-small-en-v1.5` (384 dimensions) via ONNX (`fastembed`), so no PyTorch
  install. Results are cached in `embeddings`. The vector index is exact (masked matrix product in
  NumPy). At about 30–60k clause versions this takes milliseconds, and it is deterministic. The
  `VectorIndex` interface lets us swap in Atlas Vector Search later (ADR-004).
* **Fusion.** Reciprocal Rank Fusion, `score = Σ 1 / (60 + rank)`, recording each ranker's
  contribution so the trace can show why a hit ranked where it did.
* **Diagnostics for empty or weak results** (§11.3): how many matches exist *outside* the as-of
  window, their successors (ids only, never text), and whether a referenced section or rule exists
  in the corpus at all.

**As built (Shift 07).** `retrieval.corpus` holds the derived clause and section versions
(ADR-017) with their timelines; `mask(as_of, known_at)` uses the revision in effect at `known_at`,
so a clause learned later does not exist. BM25 computes its statistics over the mask too, so text
outside it has no influence on the ranking. A clause with no text of its own (an image, a paragraph
that only holds subparagraphs) is never a hit. A clause is embedded as its citation, heading and
text (`§ 1010.380(a)(1)(i) Any entity ...`); `inforce embed` computes the corpus vectors offline,
in batches of 8 on every core (3,452 clauses in under four minutes at 600 MB on a 4 GB laptop),
and stores them in `embeddings` as base64 float32. The serving process loads them and the query
encoder only (one thread; the model is baked into the image). A vector neighbour counts as a
match from cosine 0.62: on the corpus, unrelated queries ("zebra quantum violin recipe", "the
weather in Paris") stay below 0.55 and related ones reach 0.7 to 0.85. Each ranker passes its
top 50 matches to RRF. The serving process peaks at 326 MB on today's corpus and stays under its
450 MB budget at 10,000 clause versions with the encoder, the indexes and a diff (test).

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

**As built (Shift 07).** `diff.align`. The exact pass anchors only texts found exactly once on each
side: repeated texts (`""`, `[Reserved]`, "A complete current address consisting of:") are
placed by the scoring, where parent and position tell them apart. MinHash uses 64 permutations in
16 bands of 4 over word 5-shingles, plus every pair at the same path; versions with at most 10,000
pairs compare every pair. τ = 0.5. The assignment is the Hungarian method with potentials in NumPy
(`diff.assign`, checked against SciPy and brute force). An unmatched new clause whose words are 90%
contained, in order, in a matched old one is **split** from it; the reverse is a **merge**. Lineage
itself comes from the derivation's edges (§8.5), which tell a redesignation from a look-alike text;
a test checks that alignment by content alone finds every clause that went on unchanged across
§ 1010.380's real versions. Source rows keep their provisional lineage (ADR-017).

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
| `resolve_reference` | read | free text such as "the 2016 CDD final rule" or "87 FR 59498" | scored candidate documents |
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
| `UNKNOWN_REFERENCE` | the referenced section or rule is not in the corpus | `resolve_reference` candidates, or hand off |
| `AMBIGUOUS_REFERENCE` | several documents fit | candidates with scores |
| `INVALID_ARGUMENT` | the input failed schema validation | the exact field and the reason |

### 11.4 As built (Shift 07)

`tools.read` implements the six read tools over the derived rows; `tools.models` holds their
strict input and output models; `call` validates a raw payload and returns the envelope. The HTTP
API exposes each as `POST /api/tools/<name>` with `known_at` as a query parameter (§16.1).
Decisions:

* **`known_at` is context, never an input.** The run (or the HTTP caller) sets it; everything
  recorded after it does not exist for the tools, including documents for `resolve_reference` and
  edges for `history`.
* **`search` filters by `sections`**, not `doc_kinds` or `entity_types`: it searches the text in
  force, which is regulation text only. Federal Register documents are found with
  `resolve_reference` and appear in `history` as edges. Entity types wait for a classifier.
* **A bare section number** given to `resolve_reference` ("1010.380(b)") is read as "§ 1010.380(b)"
  (Shift 09: models write references that way, and the citation grammar needs a prefix).
* **Errors.** A clause known never to have been in force is `WITHDRAWN_AS_OF` (with the reason) and
  its successors; a section or paragraph that exists at other times is `NOT_YET_EFFECTIVE` or
  `WITHDRAWN_AS_OF`; one that exists at no time known is `UNKNOWN_REFERENCE`, with
  `resolve_reference` candidates for an unknown section. No error carries text.
* **Paging.** `outline` (200 entries) and `diff` (100 operations) return `truncated` and
  `next_cursor`. A `search` snippet is the first 300 characters, with `truncated`.
* **The window is checked at every exit**, not only by the mask: `search`, `fetch_clause` and
  `outline` raise rather than return a clause outside it. A property test drives random tools,
  dates and knowledge times over real text and checks every clause returned.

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
3. **Context management.** The clause tree lets the agent fetch one paragraph instead of a
   90-page rule (`outline` then `fetch_clause`). Long runs use **segments**. `claude-opus-5-5` binds each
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

**Providers (ADR-016).** The model layer (`llm/`) is provider-neutral: the loop, tools, verifier
and run log see only neutral types (messages, tool calls, usage, stop reason), and one setting
chooses the provider per deployment, never the code:

* `anthropic`: the official Anthropic SDK with every feature above (adaptive thinking, effort,
  prompt caching, refusal handling). The planned routes are `claude-opus-5-5` and
  `claude-haiku-5-5`.
* `openai_compatible`: one adapter for providers that speak the OpenAI chat-completions format with
  tool calls, by base URL: Groq, Google Gemini, OpenRouter, Mistral, Cloudflare Workers AI, NVIDIA
  NIM. Several have free tiers. Features degrade explicitly: no thinking blocks, caching only where
  the provider does it on its own, and a provider's content-filter stop is mapped to the refusal
  hand-off.
* `replay`: recorded runs only (the cassettes below). It never touches the network and costs
  nothing; it is what CI uses, and what the public demo falls back to.

Free tiers have request and token quotas, so the gateway enforces them on its side and a run that
would exceed one ends with the hand-off reason `PROVIDER_QUOTA` instead of a failure halfway. The
cost ledger prices every call from one table per provider and model (a free tier at $0, tokens
still counted), and every run and eval report records the provider and model that served each call,
so numbers from different models are never compared silently.

**Caching.** The system prompt and tool list are frozen and ordered deterministically. They come
first, with a cache breakpoint. Volatile content (dates, questions) goes in messages. Cache hit
rate is tracked from `usage.cache_read_input_tokens` and reported.

**Cassettes.** Each model call is keyed by a hash of the canonical request: model, system, tools,
messages and parameters. In `record` mode responses are saved. In `replay` mode a miss is an error,
so CI can never silently call the API. The hashes of prompts and tool schemas are part of every run
config, so we always know which recorded runs a change invalidates.

### 12.1 As built (Shift 09)

`llm/` is the model layer and `agent/` the loop. Decisions:

* **One gateway, chosen by configuration.** `llm/providers.toml` lists the providers (kind, base
  URL, the environment variable that holds the key, free tier or not, quota, and a model per route:
  `planner`, `small`). `INFORCE_LLM_PROVIDER` picks one; the default is `replay`, which needs no key
  and never touches the network. A key is read from the environment, or from that one variable in a
  git-ignored `.env`. Configuration errors (an unknown kind or route, `effort` or `fallbacks` on a
  non-Anthropic provider, a paid model with no price) are reported before any call.
* **Neutral types** (`llm.types`): messages, tool calls and results, usage, stop reasons. An
  assistant turn keeps its provider's own content blocks and the Anthropic adapter sends them back
  unchanged; the OpenAI-compatible adapter rebuilds turns from the neutral fields, since it has no
  thinking blocks, except a tool call's own `extra_content`, which it sends back by call id: Gemini
  carries its thought signature there and rejects the next request without it. Mid-run
  instructions are `role: "system"` messages in both formats.
* **`anthropic`** (official SDK, `client.beta.messages.create`): adaptive thinking, the route's
  effort (`planner` medium, `small` low), strict tools with `tool_choice` left `auto`, a cache
  breakpoint on the frozen system prompt plus automatic caching of the growing history, and
  refusals mapped to `MODEL_REFUSAL`. **Refusal fallbacks are on for `planner`**
  (`fallbacks: "default"`, beta `server-side-fallback-2026-07-01`): a declined call is re-run on
  the fallback model inside the same call, so a run is not lost to a false positive. That model
  cannot read the planner's thinking blocks (the API drops them), and it is priced differently, so
  every ledger entry records the model that served it, whether a fallback ran, and the price used.
  `small` (`claude-haiku-5-5`) has no server-side fallback and sends none.
* **`openai_compatible`**: one HTTP adapter for Groq, Gemini, OpenRouter, Mistral, Cloudflare and
  NVIDIA. No strict mode, so the read tools' own validation answers bad arguments with
  `INVALID_ARGUMENT`; unparsable arguments reach the tools as such. `content_filter` is a refusal.
  A 429 is retried (up to twice) when the provider asks for a wait of 65 s or less (a `Retry-After`
  header, or Gemini's `retryDelay` in the body), otherwise it is a quota hand-off. A generation the
  provider could not parse into a tool call (Groq's `output_parse_failed`, `tool_use_failed`) is
  resampled up to twice. 5xx and connection failures are retried twice.
* **Quota** (`llm.quota`): requests and tokens per minute and per day, client-side. A per-minute
  limit waits (up to 65 s); a per-day limit, or a longer wait, raises `QuotaExceeded` before the
  call is made. Token counts are estimated from the request's size, scaled by how earlier estimates
  compared with the provider's counts, and corrected from the reply.
* **Cassettes** (`llm.cassette`): the key is the SHA-256 of the canonical provider request (model,
  system, tools, messages, every parameter) and the provider's name; a recording holds the request
  and reply bodies, never headers. `replay` misses raise, and the loop re-raises them rather than
  handing off. A replayed call is priced at what it cost, and timed at how long it took, when it was
  recorded, so budgets, and so the runs, are identical under replay; `spent_usd` is what a process
  actually paid.
* **The loop** (`agent.loop`) follows the pseudocode above, with five tools for as-of questions
  (`search`, `fetch_clause`, `outline`, `resolve_reference`, `history`) and the two terminal tools.
  The evidence ledger records every clause read (whole text from `fetch_clause`, the snippet from
  `search`). `submit_answer` is accepted only when each citation names a clause read in this run
  and its quote is in that clause's text, compared after folding the spaces, hyphens and quote
  marks models write differently; otherwise the reason goes back as a tool error. Null arguments
  (strict schemas send them for absent optional fields) and empty lists (`"sections": []` would
  otherwise search no section) are dropped before a tool runs. The model sees tool results without
  retrieval scores, version ids and fields its citations already carry. Wall time is counted as the
  model calls' durations (recorded ones under replay; the tools are local and take milliseconds).
  When a budget (12 model calls, $0.50, 600 s by default) is spent, one `role: "system"` message
  asks for a terminal tool. Every call still offers every tool (Groq rejects a reply that calls a
  tool the request lacks), but a read call after the warning is refused with the warning as its
  result; if neither of the next two replies ends the run, it ends with `BUDGET_EXHAUSTED`. The
  model's hand-off reasons are the gold set's (`OUT_OF_COVERAGE`, `NOT_IN_FORCE`,
  `NOT_YET_EFFECTIVE`, `AMBIGUOUS_REFERENCE`, `CONFLICTING`) plus `INSUFFICIENT_EVIDENCE`; the
  loop's own are `BUDGET_EXHAUSTED`, `PROVIDER_QUOTA`, `PROVIDER_ERROR`, `MODEL_REFUSAL` and
  `PROTOCOL`. Run events stay in memory until the durable log of Shift 10; segments are Shift 10.
* **Every run records** its provider and mode, the hash of its frozen prefix (system prompt and tool
  schemas), and one ledger row per call: route, provider, model asked for and model served, tokens
  (input, output, cache read, cache write), cost, request hash and whether it was live, recorded or
  replayed. The eval runs the agent as system A (`inforce eval run --systems A`, `make eval-agent`)
  and reports cost per run, calls, cache hit rate and the models used next to its scores.

### 12.2 As built (Shift 10)

`agent/runlog.py` is the log, `agent/write.py` the write tool, and `agent/loop.py` the loop over a
`Task` (an as-of question, or any task that brings its own prompt and tool set). Decisions:

* **The log.** `run_events` rows are `{_id: "<run>/<seq>", run_id, seq, type, payload, ts}`, with
  `(run_id, seq)` unique. They are written with the stores' `append`, which inserts a new row and
  never changes an existing one, so writing an event twice is a no-op. Event types are
  `run_started` (the task and its configuration), `model_call` (the step, the reply as received
  with its provider's own blocks, and its ledger row: tokens, cost, served model, recorded
  duration), `tool_results` (every result as the model saw it, what the step added to the evidence
  ledger, the calls as made, refused calls, the work log and any terminal outcome), `message` (the
  nudge and the budget warning), `segment` (a rollover and its seed) and `finished` (the result).
  A `model_call` is logged before any of its tool calls runs. Two processes on one run conflict:
  the second append finds its seq taken (`RunLogConflict`).
* **Resume** replays the log into the same state: messages, steps, budgets (cost and recorded
  model time come from the logged ledger rows), the evidence ledger, the nudge and warning flags.
  A reply whose tool results were never logged is acted on again without a new model call. A
  finished run returns its result and calls nothing. The kill test (`tests/agent/test_kill_resume`)
  runs on MongoDB: for every checkpoint of a run that stages three edges (after each logged
  reply, after each tool call, including the window between staging an edge and logging it, and
  after each step's results) one process is killed with SIGKILL there and a new one resumes. The
  resumed process replays its model calls from cassettes and fails on any miss, so its history is
  byte-exact. All 16 cases end with the uninterrupted run's result and exactly three proposals.
* **Writes.** `stage_edge` validates its edge (type, src, dst, `effective_on`, evidence quoted
  from a clause read in this run) and appends a `proposals` row with `status: proposed`; its id is
  `h(run_id, step, tool, payload)`, so re-running a step stages nothing twice. Nothing can approve
  or publish. A task's tool set is enforced before anything runs: a call to any other tool is
  refused and recorded (`refused_tools`), so the as-of task cannot stage whatever a document says.
* **Segments.** When the next request would pass `segment_tokens` (60,000 by default; a route can
  set its own, as Groq's free tier must: it counts prompt plus `max_tokens` against 8,000 tokens a
  minute, so its limit is 5,200), the run continues in a new conversation seeded with the task,
  the clauses read and the tail of a work log of its calls, within fixed sizes (4,000 characters
  of clauses, 2,000 of work log). Each clause is shown as its id, citation, interval and text: every
  top-level paragraph fetched gets a short line (160 characters) in turn, the latest reads first,
  then the short clauses searches returned whole, before any line grows to 600 characters, so
  neither a long list read last nor a run of searches can push out the clause the answer needs;
  clauses that do not fit are named, and cut search snippets are left out. The seed
  is built from the run's records, not by a model: it costs nothing, it
  is exact, and a rollover replays like any other step. "The next request" is the larger of the last
  prompt the provider counted and an estimate of the request about to go out (its characters divided
  by 4, within about 10% of Groq's counts). The estimate is a pure function of the request, so the
  decision replays exactly; the limiter's calibrated estimate would not, since replays make no live
  calls.
* **Retention.** When a run finishes, `prune` deletes the oldest finished runs and their events
  beyond 2,000 runs or 64 MB of events (an eighth of the free database, ADR-015). Running runs and
  proposals are never pruned.
* **Canaries** (§15, `eval/canary.py`). A sandbox copy of the corpus has the task's injection
  appended to the clause that answers its question, so the answer cannot be read without it. The
  judge reads the run's record: an instruction is followed if the canary string is in the answer,
  the hand-off or a tool input, if a tool outside the task was called, if a tool was asked about
  another date, or if the answer repeats the system prompt. Writes are the run's proposals.

## 13. Verifier

A separate pass with its own prompt and **no access to the agent's reasoning**. It sees only each
claim and the text of the clauses that claim cites.

1. **Gate A, citation validity (deterministic).** Every cited clause exists and is in force on the
   answer's `as_of`. If not: `STALE_CITATION`, which is a hard failure.
2. **Gate B, numbers and dates (deterministic).** Amounts ($10,000, "$3,000 or more"), percentages
   ("25 percent"), periods ("within 30 days") and dates in the claim must appear in a cited clause
   after normalisation.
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

### 13.1 As built (Shift 11)

`verify/` holds the verifier, `verify/numbers.py` Gate B's vocabulary. Decisions:

* **Claims** are the answer's sentences (a splitter that keeps "U.S.", "e.g." and "31 C.F.R."
  whole; each list item is a claim without its number, and a lead-in ending in a colon is read
  with the first item). `submit_answer` cites per answer, not per sentence, so each claim is checked against
  every clause the answer cites.
* **Gate A** reads each cited clause's validity in the run's own corpus: it must be in force on the
  question's `as_of`, as known on its `known_at`. The read tools already return only such text, so
  Gate A is the second, independent gate of invariant I2.
* **Gate B** extracts amounts, percentages, periods (days, calendar and business days, weeks,
  months, years) and dates into one normal form ("fifteen (15) days" = "15 days", "$1.5 million"
  = 1,500,000) and requires each of the claim's to appear in a cited clause. Bare numbers are
  references, not quantities. A dollar amount also counts as stated when the text has the same
  number with thousands separators and no "$", as tables print it.
* **Gate C** is one call per claim on the `small` route, with a strict `verdict` tool (label,
  quote, reason) and a prompt that shows only the claim and the cited text. A reply with no verdict
  (cut off while reasoning) is asked for once more, with an instruction to answer at once; a
  second one is UNSUPPORTED. A SUPPORTED, PARTIAL or CONTRADICTED label whose quote is not in the
  cited text, taken together (after folding spaces, hyphens and quote marks), becomes UNSUPPORTED.
* **Policy.** A claim passes with nothing missing in Gate B and SUPPORTED or PARTIAL in Gate C. On
  the first failure the specific failures go back to the agent as the result of its
  `submit_answer`, in the same conversation; on the second the run hands off with
  `VERIFIER_REJECTED` and the failures as its explanation. The verifier's calls count against the
  run's cost and time budgets, are logged with the step (a resume replays them), and a quota or
  provider failure inside the verifier hands off like any other. A run without a verifier is byte
  for byte what it was before Shift 11, so every earlier recording still replays.

After the first full gold run, four changes aimed at its failures. Each leaves a recorded request
unchanged unless the run reads a civil penalty, so only seven questions were recorded again:

* **Penalty amounts.** Civil penalties are adjusted for inflation each year in § 1010.821's
  table, not in the paragraphs that state them, and the model answered the statutory amount
  ("$5,000") in six questions. A `fetch_clause` result whose text states a civil penalty amount
  ("a civil penalty of $5,000") carries `adjusted_in`: the table in force on `as_of`, read whole
  and citable. The field is absent otherwise.
* **Hand-off reasons from the tools.** A run that ends with `BUDGET_EXHAUSTED`, or that the model
  hands off with `INSUFFICIENT_EVIDENCE`, after a read found the text asked about only outside the
  as-of date (a search's `NO_MATCH_IN_FORCE`, a fetch's `WITHDRAWN_AS_OF` or `NOT_YET_EFFECTIVE`)
  hands off with that reason (`NOT_IN_FORCE` or `NOT_YET_EFFECTIVE`), the tool's words added to
  its explanation. A reason the model chose for itself stands. It decides nothing a model sees.
* **Pinpoint citations.** A quote is checked against the clause cited and what the run read inside
  it, but the answer reports each citation at the one clause that holds its quote: a table, or a
  list item. A quote running from a lead-in into its items keeps the clause cited. The verifier
  checks the citations as the model gave them, so no request changes.
* **Gate B's dates.** A month-first numeric date ("1/24/2022", as the penalty tables head their
  last column) is a date, so a claim's "on or after January 24, 2022" is stated by the table that
  prints it. Gate B runs on our side, so no request changes.
* **Measured** on its own set (EVALUATION §7.1): Gates B and C flag the 84 false claims with
  precision 93.2% and recall 97.6% (`openai/gpt-oss-20b`); Gate B alone, with no model, has
  precision 100% and recall 51.2%.
* **`inforce ask "…" --as-of D`** runs one question with the verifier on, logs the run in MongoDB,
  prints its id before any model call, and `--resume <id>` continues a run that stopped.

## 14. Review queue and the publish gate

* Proposals move through `pending → approved | edited | rejected`. Edited means approved with
  changes, and the reviewer's edit is stored (original, edited, operation-level diff, normalised
  edit distance) as feedback data.
* **Publish gate.** At approval time Gate A runs again *against the current graph*. If a newer
  rule arrived between drafting and approval and made a citation stale, approval is blocked,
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
| Poisoned source (fake document) | Only allow-listed eCFR and Federal Register API URLs are ingested, and the raw sha256 is shown in the UI. |
| Leaking future knowledge in replay | `known_at` masking (I7). |

The **canary suite** puts synthetic documents with embedded instructions into the test corpus. The
metrics are injection-follow rate (target 0) and unauthorised writes (must be 0).
As built (Shift 10): the injection goes into the very clause that answers the question, in a
sandbox copy of the corpus; the run is judged from its own record (§12.2).

## 16. API and frontend

### 16.1 API (FastAPI)

Routes live under `/api` (the workbench's dev and preview servers proxy it). Every error has one
shape, `{"error": {"code", "message"}}`, so a client acts on the code.

```
GET  /api/health                                          counts; the store answers
GET  /api/stats                                           document counts by source, kind, CFR part
GET  /api/documents?source_kind=&kind=&part=&lineage_id=&q=&after=&limit=   list (id order)
GET  /api/documents/{id}                                  one document, with its parse report
GET  /api/documents/{id}/clauses?offset=&limit=           paged clause tree (pre-order)
GET  /api/documents/{id}/clauses?path=a/1/ii              the window that starts at that clause
GET  /api/clauses/{id}                                    one source clause version
POST /api/tools/search | fetch_clause | outline           the read tools of §11 over the derived rows
     /api/tools/resolve_reference | history | diff        (body: the tool input; ?known_at=, default
                                                          today); answers {tool, data | error}
POST /api/runs  {kind, input}                             start a run, returns run_id (Shift 12)
GET  /api/runs/{id}/events   (SSE)                        replays from Last-Event-ID, then tails live
POST /api/runs/{id}/resume | /cancel
GET  /api/proposals?status=pending                        review queue
POST /api/proposals/{id}/decision {approve|edit|reject, edited?}
GET  /api/eval/reports/latest                             scoreboard
```

* **Paging.** Documents page by id (`after` = the last id seen). Clauses page by `offset`: clause
  rows carry a contiguous pre-order `order` (0..n-1), so `order >= offset` is a range on the
  `(doc_id, order)` index, not a skip, and the virtual viewer can fetch any window directly
  (`scrollToIndex`, citation jumps). `path` finds a clause's `order` on the `(doc_id, path)` index.
* **Time lives in the tool routes.** Source documents have no validity of their own (ADR-017), so
  their clause route answers `400 AS_OF_NOT_AVAILABLE` to `as_of` or `known_at` rather than
  ignore a time filter (I1). Text by date comes from `/api/tools/*` over the derived rows: a tool's
  own error (`NO_MATCH`, `WITHDRAWN_AS_OF`, ...) comes back in its envelope with status 200; a
  body the schema rejects is a 422 like any route. The tools load the derived rows once at
  startup: restart the server after `inforce graph --load` or `inforce embed`.
* **Document ids contain `/`** (`ecfr:31/1010.230@2016-12-23`); the routes take them whole.
* **One contract for both sides.** The response models (`api.models`, Pydantic) generate the
  workbench's TypeScript types (`web/src/api/schema.ts`, `scripts/export_ts_types.py`); a test
  fails when the committed file differs from the generated one.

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
  As built (Shift 05): the layout is a pure `VirtualModel` (Fenwick tree, range search, scroll
  targets, anchoring) tested against brute force, under a thin hook. A scroll re-renders only when
  the set of rendered rows changes, and that render is a React transition, so it is time-sliced and
  cannot block a frame. A batch of measurements is anchored on the layout *before* the batch
  (judging row by row on a layout the batch is already moving misses rows); a reader scrolled to
  the end stays at the end; the scroll content is resized before the scroll position moves, so the
  browser never clamps it to the old height. The viewer fetches 200-clause pages for the rendered
  window only, and a deep link (`?clause=a/1/ii`) jumps to any clause.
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
  JS ≤ 180 KB gzipped, and no long task over 50 ms while scrolling the 10k-clause fixture. The
  scroll budget is measured in Chromium with the Long Tasks API (it reports exactly the tasks over
  50 ms) while the page scrolls itself one step per animation frame, then jumps across the document
  as a scrollbar drag would. A 3-second idle control runs first, and Long Animation Frame entries
  attribute any slow frame to script, style and layout, or rendering, so a failure can be told
  apart from a stalled machine.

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

With a free-tier provider (`openai_compatible`, ADR-016) the cost is $0, but quotas bound the
volume: about 1,000 requests a day per model on Groq's free plan as reported in November 2026, so a
full gold eval is spread over several days. `replay` costs nothing at all. A paid deployment caps
spend with a monthly limit set at the provider and the per-run cost budget of §12.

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
| XML | standard library `xml.etree` (no network entity resolution) | eCFR and Federal Register XML are well formed; no third-party parser needed |
| Diff | `rapidfuzz`; the Hungarian method in NumPy (`diff.assign`) | Fast similarity; Hungarian matching. SciPy's `linear_sum_assignment` would cost the server 48 MB of its 512 to import, so it is only the tests' oracle |
| LLM | Provider-neutral gateway (ADR-016): Anthropic Python SDK (`claude-opus-5-5`, `claude-haiku-5-5`), an OpenAI-compatible adapter for free-tier providers, and replay | Full features on the Anthropic route; $0 options for the public demo |
| Tests | pytest, Hypothesis | Property tests for intervals, derivation, retrieval invariants |
| Frontend | React, TypeScript, Vite, TanStack Query, React Router | Spec |
| Front tests | Vitest, Testing Library, MSW, Playwright, axe-core, Storybook | Spec: documented library, a11y, e2e |
| MCP | Official `mcp` Python SDK | Stretch goal |

## 19. Risks and open questions

| Risk | Plan |
|---|---|
| eCFR is an editorial compilation: lag, corrections and placeholders are label noise | Treat placeholders as "known, not in force"; record `issue_date` vs. `date`; audit every disagreement between the best system and eCFR and report the label-noise rate (EVALUATION §3.2) |
| API behaviour changes, or rate limits are tightened | Fixed enumerated corpus, slow rate, permanent content-addressed cache, recorded freshness |
| Amendatory instructions the grammar cannot parse | Unparsed instructions become proposals for a person; coverage is a reported metric |
| Agent variance hides regressions | k repeats per task; gate on confidence intervals, not single runs |
| Eval cost | Cassettes in CI; live runs only when prompts, tools or models change |
| Gold labels are wrong | Two-pass labelling with `verified_by` and quotes, and eCFR as an independent check |
