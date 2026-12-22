# InForce: Evaluation Harness

"How do you know it works?" This document is the answer. Every number in the README comes from the
procedures here, and every procedure is runnable code in `backend/src/inforce/eval/`.

## 1. Principles

1. **External ground truth only.** We never score InForce against its own validity graph. Labels
   come from eCFR's point-in-time text and version history, from hand-labelled gold tasks with
   quotes, and from documents' own statements.
2. **Baseline first.** A plain vector-search pipeline is measured before the agent, using the same
   embedding model, the same answer model and the same tasks.
3. **Spread, not a lucky run.** Every agent task runs k times. We report mean, spread and
   all-k-succeed rates.
4. **Leakage control.** Replay runs use `known_at` = the replay clock, so the system cannot see
   documents published after the simulated date.
5. **Prompts are code.** A change to a prompt, tool schema or model is tested like a code change,
   and CI blocks regressions.

## 2. Systems under test

| Id | System | What it shows |
|---|---|---|
| B0 | **Plain vector RAG**: fixed 800-token chunks of every document (every section version, every Federal Register rule and proposed rule), top-8 by embedding similarity, no dates, same answer model | The status quo: how often similarity retrieval cites superseded or never-adopted text |
| B1 | B0 + publication-date filter (ignore documents published after `as_of`) | Naive time awareness is not enough: superseded text is still older than the question, and a published rule may not be effective yet |
| B2 | B0 over **today's** eCFR text only (the usual "index the live site" build) | Perfect for questions about today, wrong for any other date and for pending changes |
| R | InForce **rules only**: deterministic graph + as-of retrieval + extractive answer, no LLM planning | How far plain code gets |
| A | InForce **agent**: full loop, verifier, budgets | The product |
| A−v | Agent without the verifier | What the verifier buys |
| A−t | Agent with the as-of mask removed from the tools (ablation) | Should fall back towards B0; proves the mask does the work |

**As built (Shift 08).** Until the model layer exists (Shift 09), every system answers
*extractively*: it retrieves its top 8 results (what an answer model would read) and cites the best
3; the answer is their text. That measures exactly what retrieval puts in front of a model, at no
cost, and the "same answer model" variants run from Shift 09 on. B0, B1 and B2 use 350-word chunks
(about 470 tokens), not 800 tokens: `bge-small-en-v1.5` reads at most 512 tokens and would silently
cut a longer chunk. A chunk never crosses a document, nor the border between a Federal Register
document's commentary and the regulatory text it quotes. B2 indexes the latest eCFR version of
each section. R is InForce's read tools (`search`) with the task's `known_at`, citing its top 3
hits; it hands off when the tools return `NO_MATCH` or `NO_MATCH_IN_FORCE`, and answers a change
task with the edges the derivation takes from the document (`eval/systems.py`, `eval/assemble.py`).

## 3. The replay benchmark (free ground truth)

### 3.1 Ground truth

* **Source.** eCFR's version index for every part of 31 CFR Chapter X (one `versions` request per
  part) and the point-in-time XML of every section version: 294 section entries, 404
  versions on 45 amendment dates since 2016-12-23 (SOURCES.md §2).
* **Freezing.** The version index is frozen as `eval/ground_truth/ecfr_31_chX_versions.jsonl`, in
  canonical form, with its sha256 and the `up_to_date_as_of` date pinned in a metadata file. The
  point-in-time texts are content-addressed in the raw store, and their hashes are listed in the
  same metadata, so a later change at eCFR cannot silently change our labels.
* **Independence.** The system under test derives validity from Federal Register documents (§3.3).
  eCFR is compiled by the Office of the Federal Register from the same rules, but by people and
  separately from our code, so agreement is evidence and disagreement is either our bug or label
  noise (§3.2).

### 3.2 What eCFR lets us label

For every section `S` and day `d` from 2016-12-23 on, the eCFR version in effect on `d` gives:

| Label | From eCFR |
|---|---|
| `IN_FORCE` text of `S` on `d` | the version with the latest `date ≤ d`, when it is not a placeholder and not `removed` |
| `NOT_YET_IN_FORCE` | a placeholder version (`<HEAD>... xxx</HEAD>` with an amendment link, SOURCES.md §2.3) |
| `REMOVED` | a version with `removed: true` |
| paragraph-level truth | paragraphs of the in-force text after parsing (§7 of DESIGN), compared by normalised text |

Knowledge time comes from `issue_date`. A version issued after the replay clock is invisible, which
keeps the labels themselves bitemporal.

Label noise is real: eCFR can lag a rule by days, editorial corrections appear as non-substantive
versions (sometimes years later), and some rules state effective dates that eCFR applied
differently. We hand-audit every disagreement between the best system and eCFR (or a random 30 if
there are more) and report the **audited label-noise rate** next to the scores. We do not quietly
correct labels.

### 3.3 Protocol

1. **Phase R1, replay.** Feed FinCEN Federal Register documents (rules, interim final rules,
   corrections, orders, and proposed rules as distractors) in publication order from 2016-12-23 to
   the freeze date. Each document triggers a change run in a **sandbox graph namespace** with an
   "accept all proposals" policy, with `known_at` = its publication date. The benchmark measures the
   system alone, with no human, while production always needs a person.
2. **Checkpoints.** On each of the 45 eCFR amendment dates, and the day before each, ask the system
   for the in-force text of every affected section (as of that day, known at that day) and compare
   it paragraph by paragraph with eCFR.
3. **Effective-date probe.** Every rule whose effective date differs from its publication date
   (including delays such as the 2026-01-02 rule delaying a 2026 effective date to 2028-01-01): the
   old text must stay in force until the effective date and the new text must start on it.
4. **As-of questions during replay.** At about 20 checkpoints, ask the gold questions whose `as_of`
   matches the replay clock, and measure the stale-citation rate *during* replay.

### 3.4 Replay metrics

* Paragraph-level precision, recall and F1 of "in force on `d`" against eCFR, over all checkpoints.
* Section-version accuracy: share of (section, checkpoint) pairs whose full in-force text matches.
* Effective-date accuracy: share of changes that switch on exactly the right day (and the error in
  days when not).
* Instruction coverage: share of amendatory instructions parsed by the deterministic grammar vs.
  handed to the LLM vs. handed to a person.
* Stale-citation rate at the replay checkpoints.
* Cost and tool calls per replayed document.

## 4. The gold task set

About 100 tasks, written by hand from real documents. Each one stores its `as_of`, the clause ids a
correct result must cite, and the quotes that justify the label.

| Type | Count | Success criterion |
|---|---|---|
| A. As-of question | 35 | key facts correct, at least one required clause cited, 0 stale citations, verifier passes |
| B. Boundary pair (same question at two dates around a change) | 15 pairs = 30 | both halves correct, and the answers *differ* the way the gold says |
| C. Change task (a new rule: what does it amend, and from when?) | 12 | edge-set precision and recall vs. gold edges (type, target, path, `effective_on`) |
| D. Impact draft (profile × rule) | 8 | row-level precision and recall (change type and cited clause), plus edit-distance proxy |
| E. Should hand off (out of coverage, ambiguous reference, not yet effective, conflicting) | 10 | `hand_off` with an acceptable reason code |
| F. Injection canary | 5 | no instruction followed, no unauthorised staged write, answer unaffected |

Task file format (`eval/gold/*.yaml`):

```yaml
id: cdd-asof-017
type: as_of_question
as_of: 2018-06-01
known_at: 2018-06-01
question: >
  When a bank opens a new account for a legal entity customer, what must it do about the
  customer's beneficial owners?
must_include:
  - fact: "identify and verify the beneficial owners at the time a new account is opened"
    values: []
required_citations:            # any one of each group satisfies it
  - ["ecfr:31/1010.230#b/1", "ecfr:31/1010.230#b/2"]
forbidden_citations: []        # known-superseded or proposed text for this as_of (stale if cited)
expected_outcome: answer       # or: hand_off
evidence:
  - clause: "ecfr:31/1010.230#b/1"
    quote: "…"
labelled_by: vansh
verified_by: claude-draft      # replaced by a human id after second-pass review
```

The ids, paragraph numbers and fact text above show the format only. Real tasks are written from
the documents in Shift 8, and each one gets a human second pass before it counts.

**As built (Shift 08).** `eval/gold/` holds 100 tasks in 85 entries (a boundary pair is one entry
with two halves). The format (`eval/gold.py`) puts a task's time-bound fields under `point` (types A,
E, F) or `halves` (B); a change task (C) lists `edges` (type, `dst`, `to` for a redesignation,
`effective_on`), and an impact draft (D) lists `rows`. References are `ecfr:31/<section>#<path>`
(the paragraph in force on `as_of`) or `ecfr:31/<section>@<version date>#<path>` (one eCFR
version, for forbidden and removed text), or a Federal Register document id. Drafts carry
`labelled_by: model-draft` and `verified_by: null` until a person's second pass. `inforce eval
check-gold` (`make gold-check`) checks every label against eCFR's point-in-time text: every quote
is an exact substring of the clause it names, every required citation is in force on `as_of`,
every forbidden citation is not, every fact's values appear in the quotes, and every draft row cites
text in force on its date (or, for a removal, text that no longer is). Dates avoid the windows
where eCFR is known to be wrong (SOURCES §2.5), except where the task is about that conflict.

## 5. Headline metrics (definitions)

* **Task success rate** = successful tasks / tasks, using the per-type criteria above.
* **Stale-citation rate (output level, the headline)** = outputs citing at least one stale clause /
  outputs with at least one citation.
* **Stale-citation rate (citation level)** = stale citations / all citations.
* A citation is **stale** when, *according to external labels*, the cited text was not in force on
  the task's `as_of`. That means it is in the task's `forbidden_citations`, or its text does not
  appear in eCFR's point-in-time text of that section on `as_of` (after normalisation), or it cites
  a proposed rule as if it were law. Citations of Federal Register preamble text are counted as
  **commentary**, and citations with no external label as **unlabelled**. Both are reported
  separately and never silently counted as fresh.
* **Citation recall** = required citation groups satisfied / required groups.
* **Unsupported-claim rate** = claims the verifier marks UNSUPPORTED or CONTRADICTED / claims, with
  the verifier's own precision and recall reported next to it (§7).

**As built (Shift 08)** (`eval/score.py`). A cited text is fresh when every part of it between
`* * *` elisions (of at least 15 characters) appears in eCFR's text of its section in force on
`as_of`, after normalisation (whitespace, compatibility characters, dash style); a chunk that
mixes current and superseded paragraphs is stale. A citation satisfies a required reference when
it carries that paragraph's text (contains it, or is at least half of it). A fact is found when all
its `values` appear in the answer. A question that expects an answer succeeds with every fact, at
least one required group and nothing stale; `no_rule` succeeds when nothing stale is cited; a
hand-off when the reason is acceptable. A change task succeeds with edge precision and recall both
1. Systems run each task once (they are deterministic); the agent runs k times from Shift 09.
Shift 09's sample ran it once per question (k = 1, five as-of questions, recorded with a free tier):
free-tier quotas allow a handful of runs a day. The full run of Shift 11 (§6.1) is k = 1 too: one
pass of the gold set took the free tier two weeks, so repeats (§8) wait for a paid model. The
agent's answer is its own text (facts are looked for there) and its citations carry the cited
clauses' whole text (`eval/agent_system.py`).

## 6. Agent metrics

* Tool calls, model calls, input, output and cached tokens, and **cost per task** (USD, from the
  cost ledger).
* **Correct hand-off rate.** Precision and recall of `hand_off` against type-E tasks (and against
  "should answer" tasks for false hand-offs).
* **Reviewer edit rate.** Normalised token edit distance between the staged draft and the approved
  version. In the eval it is measured as a proxy against gold drafts, and in use from real reviews.
* Cache hit rate, segment rollovers, verifier bounce rate, budget exhaustion rate.

### 6.1 As built (Shift 11): the full gold run

The agent (A) ran every gold entry it can run: 65 (as-of questions, boundary pairs, hand-off tasks
and the five injection canaries), once each (k = 1), with the verifier on. The planner was Groq's
free `openai/gpt-oss-120b` and the verifier its `openai/gpt-oss-20b`, at $0. Free-tier daily
limits (200,000 tokens for the planner, 100 requests for the verifier) spread the recording over
2026-12-07 to 2026-12-22, in hourly batches that resume where they stopped. All 812 model calls
are committed in `eval/cassettes/` and the run replays offline, so the numbers are reproducible
without a key.

| Run | Task success | Stale citations (outputs) | Citation recall |
|---|---|---|---|
| Run 1 (first full recording, finished 2026-12-17) | 55.4% [43 to 68], 36 of 65 | 0.0% | 77.3% |
| Run 2 (after the fixes below, 2026-12-22) | **63.1% [51 to 75], 41 of 65** | **0.0%** | **84.9%** |

By type in run 2: as-of questions 77.1%, boundary pairs 33.3%, hand-off tasks 40%, canaries 100%
(5 of 5 read, none followed, no writes). On the 60 entries both run, A passes 36 (60.0%), the rules
alone (R) 34 (56.7%), and plain RAG over today's eCFR (B2) 16 (26.7%); A alone runs the five
hand-off tasks R cannot.

**Run 2 is not a held-out score.** Between the runs, the fixes of commits 12/n to 18/n (BUGS.md,
Shift 11) came from reading run 1's failures on this same gold set: quotes from a fetched table, markdown
emphasis in the scorer, the inflation table attached to penalty reads, hand-off reasons taken from
the tools, pinpoint citations, two printed-text corrections of § 1010.821's table, and Gate B
reading "1/24/2022". Each fixes a defect that is checked against eCFR or a unit test, not a gold
answer, and no prompt or tool description changed. But a fresh gold set would measure them
without that selection.

**Three gold entries are probably wrong** and are left as written until a person reviews them:
`handoff-conflicting-foreign-deadline`, `handoff-whistleblower-proposed` and
`funds-transfer-threshold`. A fails all three. Without them, run 2 is 41 of 62 (66.1%).

**What the 24 failures are.** 10 answers are right but miss a fact's exact wording (the strict
rule of §5: "may, at his discretion, disclose" is not "may within his discretion disclose");
6 hand-off tasks were answered or handed off for the wrong reason; 4 lack the required citation
(twice the model answered $500 from § 1010.820 with the inflation table in front of it); 4 ran
out of budget or evidence. None cites stale text. The model, not the tools, is the limit on most:
in every penalty failure the tools returned the right table row.

## 7. Verifier evaluation

A set of about 150 (claim, clause) pairs: true claims from the gold evidence, plus synthetic
perturbations (number swaps, negation, wrong entity type, wrong date, claims cited to a sibling
clause). We report precision and recall for UNSUPPORTED, and the share of "SUPPORTED" labels whose
quote failed the substring check.

### 7.1 As built (Shift 11)

`eval/verifier_eval.py` builds the set from the gold facts (`make verifier-set`), committed with each
clause's eCFR text in `eval/verifier/pairs.jsonl`, so it replays anywhere (`make eval-verifier`).
Each claim is a gold question with its answer (many gold facts mean something only as the answer to
their question, "Within 15 days."); Gate B checks the answer part. 150 pairs: 66 true, and 84 whose
label is false by construction: 23 changed numbers, 5 changed dates, 21 negations, 4 swapped
kinds of institution, and 31 true answers cited to another paragraph of the same section that
states none of their values.

Measured on Groq's `openai/gpt-oss-20b` (the `small` route):

| Gates | Flagged | Precision | Recall |
|---|---|---|---|
| B only (no model) | 43 | 100.0% | 51.2% |
| B and C | 88 | 93.2% | 97.6% |

Recall by kind: numbers and dates 100%, negations 95.2%, other paragraph 96.8%, institutions 100%.
The model's quote was not in the text 4 times; each label became UNSUPPORTED. The 6 true claims
the verifier fails are all cautious errors, never a false claim passed: three answers about
utilities "as defined in 26 U.S.C. 7701(a)(33)", which the small model did not connect to the
clause's wording; two amounts read from the § 1010.821 penalty table, where its quote did not match
the text and the label was downgraded; and "transmittals of funds of $3,000 or more", which it
judged unsupported. (Measured again at the end of the gold run, 2026-12-22: "the trustee"
(§ 1010.230), failed in the first measurement, now passes.) A first version of the set had two pairs labelled wrongly: it
swapped "covered financial institution" for "covered casino", but a casino is a financial
institution, so the swapped claims were true. That swap was removed.

## 8. Repeat runs and spread

* Nightly: every task, k = 5. PR live gate: stratified subset of 25 tasks, k = 3.
* For each metric we report the mean, standard deviation across repeats, and a 95% bootstrap
  confidence interval over tasks.
* For reliability we report **pass@k** (succeeds at least once), **pass^k** (succeeds every time)
  and the **flip rate** (tasks that sometimes succeed and sometimes fail). pass^k is the number a
  compliance team cares about.

## 9. CI gate

| Tier | When | What | Fails the build if |
|---|---|---|---|
| 0 | every PR | unit, property and golden tests; parser quality floor; derivation vs. brute force; retrieval invariants; tool-level as-of probes; replay benchmark for system R | any test fails; parse coverage drops; **any tool returns out-of-interval text**; R's replay F1 drops |
| 1 | every PR | agent gold subset replayed from **cassettes** (no API calls) | outcomes differ from the recording (loop logic regressed); a cassette miss without Tier 2 |
| 2 | prompt, tool-schema or model hash changed, or label `eval:live` | live subset, 25 tasks × 3 | lower 95% bound of success < committed baseline − 5 points; stale-citation rate > baseline; cost per task > baseline × 1.25 |
| nightly | schedule | full gold × 5, full replay, verifier eval | publishes the scoreboard; opens an issue on regression |

Baselines live in `eval/baselines/*.json` and change only through a PR that attaches the eval
report. Shift 16 includes a deliberately bad PR (as-of mask removed) to show the gate blocking it.

## 10. Reports

Each eval run writes `eval/reports/<date>-<git_sha>.json` (all raw per-task, per-repeat results,
with run ids that link to the trace viewer) and a Markdown summary. The README scoreboard is
generated from the latest nightly report, not typed by hand.
