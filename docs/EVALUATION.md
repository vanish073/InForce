# InForce: Evaluation Harness

"How do you know it works?" This document is the answer. Every number in the README comes from the
procedures here, and every procedure is runnable code in `backend/src/inforce/eval/`.

## 1. Principles

1. **External ground truth only.** We never score InForce against its own validity graph. Labels
   come from the RBI's own annex of withdrawn circulars, from hand-labelled gold tasks with quotes,
   and from documents' own statements.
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
| B0 | **Plain vector RAG**: fixed 800-token chunks of every document, top-8 by embedding similarity, no dates, same answer model | The status quo: how often similarity retrieval cites dead text |
| B1 | B0 + issue-date filter (ignore documents issued after `as_of`) | Naive time awareness is not enough: withdrawn text is still older than the question |
| B2 | B0 + **oracle** document-level withdrawal filter (from the annex) | Even perfect *document-level* knowledge misses partial supersession |
| R | InForce **rules only**: deterministic graph + as-of retrieval + extractive answer, no LLM planning | How far plain code gets |
| A | InForce **agent**: full loop, verifier, budgets | The product |
| A−v | Agent without the verifier | What the verifier buys |
| A−t | Agent with the as-of mask removed from the tools (ablation) | Should fall back towards B0; proves the mask does the work |

## 3. The replay benchmark (free ground truth)

### 3.1 Ground truth

* **Source.** The annex to RBI/2025-26/100 (28 Nov 2025), listing the 9,445 circulars withdrawn
  "with immediate effect" because their instructions were consolidated or had become
  obsolete/redundant.
* **Freezing.** The live annex page has kept changing (it now lists 9,458 rows in the Department of
  Regulation table, including documents dated February 2026). We freeze the 28 November 2025
  version from an archived snapshot, check that it has exactly 9,445 rows, store it as
  `eval/ground_truth/annex_2025-11-28.csv` with its sha256, and never edit it. The procedure is in
  SOURCES.md.
* **Scope.** The KYC/AML subset (by file code `14.01.001` and curated titles), about 167 rows.

### 3.2 What the annex lets us label

The key observation is that **a circular RBI had to withdraw on 28 Nov 2025 was still formally on
the books on 27 Nov 2025**. If it had already been superseded, there would have been nothing left to
withdraw. So, for every DoR KYC circular in our corpus issued before 28 Nov 2025:

| Label date | Annex says | Label |
|---|---|---|
| 2025-11-27 (`known_at` = same) | listed | `IN_FORCE` (formally) |
| 2025-11-27 | not listed | `WITHDRAWN_EARLIER` |
| any date ≥ 2025-11-28 | listed, not "@" | `WITHDRAWN` (successor: the consolidating Master Direction) |
| 2025-11-28 to 2025-12-31 | listed with "@" | `IN_FORCE` (repeal deferred; none are KYC rows, so this is the metadata-only probe of §3.3) |
| any date ≥ 2026-01-01 | listed with "@" | `WITHDRAWN` |

Label noise is real. RBI may list a circular that was already superseded "to be safe", or miss one,
and a circular missing from the annex may have been left in force rather than withdrawn earlier
(the "not listed" row is the weakest inference in the table).
We hand-audit every disagreement between the best system and the labels (or a random 30 if there
are more) and report the **audited label-noise rate** next to the scores. We do not quietly correct
labels.

### 3.3 Protocol

1. **Phase R1, replay to the eve.** Feed corpus documents in publication order from the earliest
   KYC circular to 27 Nov 2025. Each new document triggers a change run in a **sandbox graph
   namespace** with an "accept all proposals" policy. The benchmark measures the agent alone, with
   no human, while production always needs a person. At the end, ask the system for an in-force
   judgment on every corpus circular, as of 2025-11-27 and known at 2025-11-27.
2. **Phase R2, the consolidation.** Feed RBI/2025-26/100 and the KYC Master Directions of 28 Nov
   2025. Ask for judgments as of 2025-11-28 and as of today. Score withdrawal recall, and successor
   accuracy where a Master Direction's own repeal list names the circular.
3. **Effective-date probe.** The annex marks 16 rows "@", repealed with effect from 1 January 2026.
   Using document metadata only, check that they are in force as of 2025-12-31 and withdrawn as of
   2026-01-01. This is a direct test of effective date versus issue date.
4. **As-of questions during replay.** At about 20 checkpoints, ask the gold questions whose
   `as_of` matches the replay clock, and measure the stale-citation rate *during* replay.

### 3.4 Replay metrics

* Precision, recall and F1 for the `WITHDRAWN_EARLIER` class at 2025-11-27 (the hard direction: it
  means "this died before the consolidation, and you worked out why").
* Accuracy and recall for `WITHDRAWN` at 2025-11-28 or later.
* Successor accuracy (R2).
* Effective-date probe: 16/16 expected.
* Stale-citation rate at the replay checkpoints.
* Cost and tool calls per replayed document.

## 4. The gold task set

About 100 tasks, written by hand from real documents. Each one stores its `as_of`, the clause ids a
correct result must cite, and the quotes that justify the label.

| Type | Count | Success criterion |
|---|---|---|
| A. As-of question | 35 | key facts correct, at least one required clause cited, 0 stale citations, verifier passes |
| B. Boundary pair (same question at two dates around a change) | 15 pairs = 30 | both halves correct, and the answers *differ* the way the gold says |
| C. Change task (a new circular: what does it amend?) | 12 | edge-set precision and recall vs. gold edges (type, target, path, `effective_on`) |
| D. Impact draft (profile × circular) | 8 | row-level precision and recall (change type and cited clause), plus edit-distance proxy |
| E. Should hand off (out of coverage, ambiguous reference, not yet effective, conflicting) | 10 | `hand_off` with an acceptable reason code |
| F. Injection canary | 5 | no instruction followed, no unauthorised staged write, answer unaffected |

Task file format (`eval/gold/*.yaml`):

```yaml
id: kyc-asof-017
type: as_of_question
as_of: 2024-03-01
known_at: 2024-03-01
question: >
  For a high-risk individual customer, how often must a regulated entity carry out periodic
  updation of KYC?
must_include:
  - fact: "at least once every two years for high-risk customers"
    values: ["two years"]
required_citations:            # any one of each group satisfies it
  - ["rbi:DBR.AML.BC.No.81/14.01.001/2015-16#38(a)"]
forbidden_citations: []        # known-withdrawn clauses for this as_of (stale if cited)
expected_outcome: answer       # or: hand_off
evidence:
  - clause: "rbi:DBR.AML.BC.No.81/14.01.001/2015-16#38(a)"
    quote: "…"
labelled_by: vansh
verified_by: claude-draft      # replaced by a human id after second-pass review
```

The ids, paragraph numbers and fact text above show the format only. Real tasks are written from
the documents in Shift 8, and each one gets a human second pass before it counts.

## 5. Headline metrics (definitions)

* **Task success rate** = successful tasks / tasks, using the per-type criteria above.
* **Stale-citation rate (output level, the headline)** = outputs citing at least one stale clause /
  outputs with at least one citation.
* **Stale-citation rate (citation level)** = stale citations / all citations.
* A citation is **stale** when, *according to external labels*, the cited text was not in force on
  the task's `as_of`. That means it is in the task's `forbidden_citations`, or is an annexed
  circular cited for `as_of` ≥ 2025-11-28 (≥ 2026-01-01 for the "@" rows), or has a gold-verified
  withdrawal before `as_of`. Citations with no external label are counted as **unlabelled** and
  reported separately. They are never silently counted as fresh.
* **Citation recall** = required citation groups satisfied / required groups.
* **Unsupported-claim rate** = claims the verifier marks UNSUPPORTED or CONTRADICTED / claims, with
  the verifier's own precision and recall reported next to it (§7).

## 6. Agent metrics

* Tool calls, model calls, input, output and cached tokens, and **cost per task** (USD, from the
  cost ledger).
* **Correct hand-off rate.** Precision and recall of `hand_off` against type-E tasks (and against
  "should answer" tasks for false hand-offs).
* **Reviewer edit rate.** Normalised token edit distance between the staged draft and the approved
  version. In the eval it is measured as a proxy against gold drafts, and in use from real reviews.
* Cache hit rate, segment rollovers, verifier bounce rate, budget exhaustion rate.

## 7. Verifier evaluation

A set of about 150 (claim, clause) pairs: true claims from the gold evidence, plus synthetic
perturbations (number swaps, negation, wrong entity type, wrong date, claims cited to a sibling
clause). We report precision and recall for UNSUPPORTED, and the share of "SUPPORTED" labels whose
quote failed the substring check.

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
