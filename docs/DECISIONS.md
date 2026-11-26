# Architecture Decision Records

Short records of decisions that shape the system. Each states the context, the decision, and what
it costs us. New decisions are appended. Superseded ones are marked, not deleted (which seems
fitting for this project).

---

### ADR-001: Subject area is KYC / AML / CFT (RBI)
*Status: superseded by ADR-011 (Shift 02). The subject area stays KYC/AML; the source changed.*

**Context.** M1 needs one subject area with about 200 documents, and the replay benchmark needs
free ground truth from the 28 Nov 2025 annex. The annex covers instructions administered by the
Department of Regulation. Payments circulars (DPSS) mostly sit outside it.
**Decision.** KYC/AML/CFT: about 167 annexed circulars, the 2016 KYC Master Direction with its
versions and amendments, and the November 2025 KYC Master Directions.
**Cost.** Payment-aggregator profiles reach KYC obligations only through cross-references. That is a
good test of "who it affects", but it needs care.

### ADR-002: Validity is a half-open date interval with bitemporal knowledge time
*Status: accepted (Shift 01)*

**Decision.** `[valid_from, valid_until)` on calendar dates. A rule "effective on D" opens its
text at D. Every edge and clause version also carries `recorded_at`. Reads take
`(as_of, known_at)`.
**Why.** Half-open intervals make "replaced on D, new text from D" exact, with no gap and no
overlap. Knowledge time makes replay leak-free and allows audits of "what did we know then?".
**Cost.** Every read takes two dates. The API defaults `known_at` to now. Tools require `as_of`
explicitly.

### ADR-003: Hand-written agent loop, no framework
*Status: accepted (Shift 01)*

**Decision.** A plain Python state machine over the Anthropic SDK's Messages API with tool use.
**Why.** The spec asks for it. More importantly, durable resume, append-only segments, budgets and
cassettes need full control of every request.
**Cost.** We own retries, parallel tool-call handling and stop-reason edge cases, so they get
tests.

### ADR-004: Exact, pre-filtered vector search in process
*Status: accepted (Shift 01)*

**Decision.** Embeddings are stored in MongoDB (cache) and scored with a masked NumPy matrix
product. There is no approximate index.
**Why.** As-of filtering must happen *before* ranking. Post-filtering an approximate top-k loses
recall exactly when the nearest neighbours are withdrawn, which is the failure we exist to prevent.
At about 60k vectors × 384 dimensions, exact search takes milliseconds and is deterministic for the
eval.
**Cost.** It does not scale to millions of clauses. The `VectorIndex` interface keeps Atlas Vector
Search (with pre-filter) as a drop-in option.

### ADR-005: The domain core is standard library only
*Status: accepted (Shift 01)*

**Decision.** `inforce.domain` uses only `dataclasses`, `datetime`, `enum` and `hashlib`. Pydantic
appears only at the boundaries (tools, API).
**Why.** The core rules (intervals, visibility, ids) are the most important code to get right. Pure
code is fast to test exhaustively, has no I/O, and ties us to no framework.

### ADR-006: Deterministic first; the LLM handles the residue and the judgment
*Status: accepted (Shift 01)*

**Decision.** Parsing, reference resolution, high-precision relation extraction, interval derivation
and diff are code. The LLM plans investigations, handles phrasings the rules miss (as proposals, not
assertions) and drafts obligations.
**Why.** It keeps the project from being "an LLM wrapper", makes failures attributable, and gives
every LLM component a deterministic ablation to beat.

### ADR-007: Append-only conversation segments
*Status: accepted (Shift 01)*

**Context.** Current Claude models bind thinking blocks to the exact conversation prefix. Editing
earlier turns (including deleting old tool results) is rejected on enforced accounts.
**Decision.** Inside a segment, history is strictly append-only, and the system prompt and tool list
are frozen. Context management starts a new segment seeded with the task, the evidence ledger and a
summary. Mid-run instructions (budget warnings) are appended as messages.
**Cost.** The first request of each segment pays full input price.

### ADR-008: Cassettes make the agent eval deterministic in CI
*Status: accepted (Shift 01)*

**Decision.** Model calls are recorded, keyed by a hash of the canonical request. CI replays them,
and a miss is an error. Live evaluation runs only when the hash of prompts, tool schemas or model
config changes, or on demand and nightly.
**Why.** Every PR gets a free, deterministic check of loop logic, and live money is spent only when
behaviour could have changed.

### ADR-009: MongoDB as a single-node replica set
*Status: accepted (Shift 01)*

**Decision.** Local and CI Mongo run with `--replSet rs0`.
**Why.** Change streams for live SSE tails, and multi-document transactions for atomic approval
(proposal, edge and re-derived intervals).

### ADR-010: Only staged writes; approval is a human HTTP action
*Status: accepted (Shift 01)*

**Decision.** The agent's tool registry contains no capability to approve, publish or change asserted
edges. Approval needs an authenticated reviewer request, and the publish gate re-checks citation
validity against the current graph.
**Why.** Injection resistance by construction rather than by prompt.

### ADR-011: Source is US FinCEN rules (31 CFR Chapter X) via eCFR and the Federal Register
*Status: accepted (Shift 02)*

**Context.** RBI's terms of use prohibit caching and deep links without written permission
(SOURCES.md §0). InForce needs a permanent local store, quotes and source links.
**Decision.** Use the Bank Secrecy Act regulations, 31 CFR Chapter X (294 section entries), with eCFR's
point-in-time text as the regulation and the Federal Register's FinCEN rules and proposed rules as
the amending documents. Both are US Government works in the public domain.
**Why.** The terms are clean, both are official APIs, and the data is a better fit for the problem:
eCFR gives daily point-in-time text since late 2016, which is an **external** ground truth for
as-of validity at section level, independent of our graph (I5). Federal Register amendatory
instructions ("Revising paragraph (a)(1)(i)", "Redesignating ... as ...") are structured enough
for a deterministic grammar, with a residue for the LLM. Effective dates often differ from
publication dates, and proposed rules make natural decoys. The KYC/AML subject is unchanged, and
"who does this affect" maps onto parts by institution type (1020 banks, 1022 money services
businesses, and so on).
**Cost.** eCFR is an editorial compilation, so its lag and corrections are label noise to audit.
History starts at 2016-12-23. Part-level filtering is needed because the `chapter` filter is
ignored (SOURCES.md §2.1).

### ADR-012: API-only, enumerated fetching
*Status: accepted (Shift 02)*

**Decision.** The fetcher has a hard allow-list of API URL patterns (eCFR versioner, Federal
Register `api/v1` and its full-text XML URLs). HTML pages are never fetched. The corpus is an
enumerated set derived from API listings, fetched once into the content-addressed store, at most one
request per 1.5 s per host, with conditional GETs and backoff.
**Why.** Both sites state that programmatic access is limited to their developer APIs. A fixed set
keeps the load small and the corpus reproducible.


### ADR-013: One store contract, two implementations; MongoDB tests always run in CI
*Status: accepted (Shift 04)*

**Context.** The loader must be idempotent against MongoDB, but the development machine cannot
always run Docker, and the fast test suite should stay offline.
**Decision.** The loader writes through a small store contract (`store.base.Store`: upsert with
insert-only fields, replace a document's clauses, delete documents, snapshot). `MongoStore` is the
real implementation; `MemoryStore` has the same semantics, including the unique indexes from
`store.schema`. Every store and loader test is parametrised over both. The MongoDB variants run
when `INFORCE_TEST_MONGODB_URI` is set; CI starts MongoDB from `docker-compose.yml` and sets it, so
in CI they always run (`make test-mongo` locally).
**Why.** The same tests check both stores, so the in-memory twin cannot drift from the real
database unnoticed, and the idempotency claim is proven on the real thing on every push.
**Cost.** A second implementation to maintain, kept deliberately small (no query language beyond
field equality).

### ADR-014: Workbench toolchain: pinned, dated dependencies and a generated API contract
*Status: accepted (Shift 05)*

**Decision.** The workbench uses React 19, React Router 8 (data mode), TanStack Query 5, Vite 8 and
Vitest 5, with TypeScript pinned to **6.0**. Dependencies are added with
`npm install --before=<date>`, so nothing published in the last two weeks is pulled in
(`npm view` ignores `--before`; check publish times with `npm view <pkg> time`), and `npm ci`
installs exactly the lockfile. The TypeScript types of the API (`web/src/api/schema.ts`) are
generated from the FastAPI OpenAPI schema, and a backend test fails when they differ.
**Why.** TypeScript 7 is the native compiler and ships no JavaScript API, which typescript-eslint
(type-aware lint, `<6.1`) and Storybook's docgen need. A date cutoff is a cheap guard against a
freshly compromised release. A generated contract cannot drift from the server.
**Cost.** Upgrading TypeScript waits for the lint tooling. The cutoff date moves forward by hand.

### ADR-015: Deploy as one container on free plans (Render + MongoDB Atlas M0)
*Status: accepted (2026-11-26, after Shift 05)*

**Decision.** The API serves the built workbench (`inforce serve --static-dir`), so the deployment
is one container from one `Dockerfile`: no CORS, one service, one health check. The free target is
a Render web service (`render.yaml` Blueprint, Docker runtime, `plan: free`) with a MongoDB Atlas M0
cluster. The app connects as a read-only database user; data is loaded from a developer machine
with a separate read-write user. CI builds the image and runs it as Render would (`PORT=10000`,
512 MB) with a browser smoke test.
**Why.** Both free plans fit with room to spare (about 40 MB of the 512 MB database, about 60 MB of
the 512 MB container). Atlas M0 is a real replica set, so ADR-009 holds in production. Hugging Face
Docker Spaces now need a paid plan, and other free container hosts ask for a card hold.
**Cost.** Render's free service sleeps after 15 idle minutes (about a minute to wake), and it has
no fixed outbound IPs, so Atlas must accept connections from any address; the read-only user, a
long random password, TLS and redacted error messages limit what that exposes. Write features
stay undeployed until authentication exists (ADR-010).

### ADR-016: A provider-neutral model layer: paid API, free-tier providers, or replay
*Status: accepted (2026-11-26, before Shift 09)*

**Context.** The agent's model calls are the only part of InForce that cannot run on a free plan
as designed: the Anthropic API is billed per use, separately from any consumer subscription. Several
providers offer capable models on free tiers with OpenAI-compatible APIs, and the cassettes of
ADR-008 already make recorded runs replayable at no cost.
**Decision.** The `llm/` gateway exposes neutral types to the rest of the system and has three
adapters, chosen per deployment by configuration: `anthropic` (official SDK, the full feature
set), `openai_compatible` (one adapter for every provider that speaks that format, free tiers
included) and `replay` (recorded runs only). The choice of what the public demo runs is deferred to
the owner; all three are built and tested.
**Why.** The project can then be shown entirely for free (a free tier, or replay), or with a small
capped budget on the planned models, without code changes. Measuring each provider honestly is part
of the evaluation story: reports name the provider and model behind every number.
**Cost.** The neutral types are the intersection of the providers: Anthropic-only features
(thinking blocks, explicit cache breakpoints, refusal categories) are used when that adapter is
active and degrade explicitly elsewhere. Free-tier quotas and terms change without notice, so they
are configuration, not code, and the replay fallback keeps the demo working when a quota runs out.

### ADR-017: The in-force text is derived rows; source rows stay sources
*Status: accepted (2026-11-26, Shift 06)*

**Context.** DESIGN §5 planned to write each clause's validity onto its `clause_versions` row. Those
rows are the sources: eCFR's point-in-time snapshots and the Federal Register documents. The
derivation shows that eCFR's snapshots are not the law on some days (SOURCES §2.5): it shows text
before or after it takes effect, keeps compilation errors for months, and in one case rewrote its
history (§ 1010.821, 2019-10-04). And a word edit ("remove 'SARC' and add 'SAR'") produces text that
no source prints until eCFR codifies it, if it ever does correctly.
**Decision.** The derivation writes its own rows: `section_versions` (a section over an interval,
its clauses in order) and `derived_clauses` (a clause version: one lineage, one path, one text, over
the versions it appears in unchanged), each with a bitemporal `ValidityTimeline` and witnesses, and
the `edges` it applied. Source rows are never modified, and their `validity` stays empty.
**Why.** The answer to "what did § X say on day D, as known on day K" must come from the Federal
Register as the law has it, with every step explained by an edge; eCFR stays what it is, an
independent check (`eval/validity`). Keeping sources untouched also keeps quotes verifiable
against what was actually published, and `inforce load` (which mirrors the catalog) cannot delete
derived rows.
**Cost.** Unchanged clauses exist twice (as a source row and a derived row), about 3,500 derived
clause rows and 2.6 MB for the current corpus, well inside the free database (ADR-015). Read tools
(Shift 07) read derived rows; the workbench keeps showing sources until then.

