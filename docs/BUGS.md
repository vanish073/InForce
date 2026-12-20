# Bugs and findings, for learning

Everything that went wrong, or turned out to be different from what we assumed, from Shift 01 to
Shift 10: what happened, how it was found, what fixed it, and the lesson. It has four parts:

1. what the **sources** got wrong (the eCFR and the Federal Register: data, not our code);
2. what the **model providers** taught us (free tiers behave differently from their docs);
3. **our bugs**, shift by shift;
4. **process mistakes**: errors in how the work was done, caught before they shipped.

Most were found by a check that already existed: a test that compares with a brute-force oracle, a
property test, a replay that fails on any difference, or a real run. Where that is so, it says so,
because it is the main lesson.

---

## 1. The sources

Full details in [SOURCES.md](SOURCES.md) §2.2, §2.5 and §3.1. Policy throughout: **source text is
never corrected**. Each problem is recorded with its path, and the derivation follows the Federal
Register.

### eCFR compilation errors (found by the parser, Shift 03)
* **Unclosed markers.** § 1010.380 has `(<I>2</I> The reorganization …`: eCFR lost a closing
  parenthesis when converting the Federal Register's italic run `<E T="03">(2)</E>`. It occurs 8
  times, from 2024-01-01 to 2026-08-14. *Found* because the parser never drops text and reports
  every anomaly. *Fix:* the parser accepts the marker and reports `unclosed_marker`.
* **A paragraph kept after it was replaced.** On 2024-01-01, § 1010.380(a)(1) holds both the new
  `(ii)` and the 2022 `(ii)` that 88 FR 83499 had revised. eCFR kept both until 2024-08-06.
  *Lesson:* eCFR is not the law on some days, so it can be ground truth only with known exceptions
  (EVALUATION §3.2).

### eCFR's history differs from the law (found by the derivation check, Shift 06)
Rebuilding every section from the 2016 baseline and the Federal Register, then comparing with each
later eCFR version: 52 of 71 versions match exactly, and all 19 others are explained.
* **Text before it takes effect, or history rewritten.** eCFR's § 1010.821 version of 2019-10-04
  prints a penalty table "assessed on or after February 19, 2020". The table of 2019-10-10 is in
  no eCFR version at all.
* **Late.** Part 1031 takes effect 2025-12-01, but eCFR shows it from 2025-12-03.
* **Self-corrected errors with no rule behind them:** a stray ` />` after footnote markers
  (2020-09-03 to 2020-09-15), and "SARB" for "SAR" fixed silently in 2018.
* **Placeholders** ("1010.380 xxx") mean "known, not yet in force". This is the valid-time vs.
  knowledge-time split of ADR-002, and the ground truth must treat it that way.
* *Lesson:* never grade with a single source. The check fails the run on any disagreement it
  cannot explain.

### The Federal Register
* **The agency listing misses rules.** Listing FinCEN's documents by agency missed three rules that
  change Chapter X. *Fix:* the corpus lists documents by CFR part as well (Shift 06).
* **Filters silently ignored.** An API filter it does not know is ignored, not rejected, so a typo
  returns everything. *Fix:* the adapters check that each response really was filtered (Shift 02).
* **Pretty-printed XML** puts inline elements on their own lines (`(A)(⏎ 1⏎ )`). *Fix:* the
  parser removes exactly the indentation, then checks that no character was lost (Shift 04).
* **Drafting slips in quoted regulatory text:** roman markers where italic ones belong, a missing
  parenthesis, skipped and repeated markers. Each is reported, never fixed (SOURCES §3.1).

### The regulation itself
* **Ten cross-references point nowhere** in the text in force. Examples: § 1010.605 still cites
  (e)(1)(viii)–(x), removed in 2020; § 1031.320 cites (j)(1)(ii), but (j)(1) has no
  subparagraphs. *Found* by the citation resolver (Shift 06).

---

## 2. The model providers (Shifts 09 and 10)

What the free tiers do differs from what their pages say. Each item was found by a real run.

| Provider | What happened | What we do now |
|---|---|---|
| Groq | Some generations come back as HTTP 400 `output_parse_failed`: Groq could not parse them into a tool call (the failed text began with the model's reasoning). | Resample up to twice. |
| Groq | 8,000 tokens per minute counts the prompt **plus `max_tokens`**, before the call runs. Our limiter counted only tokens used, so it saw room that Groq did not. | Reserve `max_tokens` up front, then settle to the real count. |
| Groq | A single request over 8,000 tokens is HTTP 413 "Request too large". | A quota hand-off, and Groq's planner rolls over to a new segment at 5,000 tokens. |
| Groq | 200,000 tokens per day, refilling slowly: a handful of agent runs. | Record once, replay forever: the cassettes. |
| Gemini | It rejects the next request unless each tool call's thought signature (`extra_content`) is sent back. | Send a provider's own tool-call fields back, matched by call id. |
| Gemini | Errors come as a JSON **list**, not an object. Our parser assumed an object and crashed. | Accept both. |
| Gemini | The wait time is in the body (`retryDelay: "23s"`), not a `Retry-After` header. | Read either. |
| Gemini | 5 requests per minute and **20 per day** per model; `gemini-3.5-flash` is served as `gemini-3.6-flash`; the newest model answered 503 "busy" on each try. | Quotas in configuration; the ledger records the model that served each call. |
| All | Models quote with narrow no-break spaces (U+202F), non-breaking hyphens and curly quotes, so a correct quote failed our exact check. | Fold those characters on both sides before comparing. |
| All | A model sends `"sections": []` for "no filter"; our tool read it as "search no section" and found nothing. | An empty list counts as absent. |

*Lessons:* treat a provider's documentation as a hypothesis; log the provider's own error text
(we first dropped it and could not tell a per-minute limit from a per-day one); keep the paid and
free paths behind one interface, so the lesson lands in one adapter.

---

## 3. Our bugs, shift by shift

### Shift 01: domain core
* **Invisible characters changed content hashes.** A soft hyphen, zero-width space, word joiner or
  BOM made identical clauses hash differently. *Fix:* `normalize_text` removes them. *Lesson:*
  settle normalisation before storing anything, because every content id depends on it.
* **CI did not run on the first push** to the new repository. *Fix:* the workflow can be started
  by hand (`workflow_dispatch`), and every push is checked for a run.

### Shift 05: workbench
Found while making all 342 section versions render and a 10,000-clause document scroll without long
tasks:
* the row cache was hashed per row on every render;
* range renders blocked the main thread (now time-sliced transitions);
* a skeleton animation repainted every frame;
* scroll anchoring broke when a batch of rows landed above the viewport, and at the end of the list;
* deep links caused a request waterfall.

*Lesson:* measure with the browser's own instruments (Long Tasks API, long-animation-frame
attribution), not by feel. A slow laptop's whole-browser freezes are not app work, so CI measures
too.

### Shift 07: retrieval, read tools, diff
* **SciPy cost 48 MB to import for one function** (the Hungarian assignment), in a 512 MB
  container. *Fix:* our own NumPy implementation; SciPy stays in the tests as its oracle.
* **Embedding the corpus took 1.6 GB** with fastembed's default batches. *Fix:* batches of 8: 600
  MB, under four minutes.
* **Clauses with no text ranked first** on their citation alone; a hit could read "(image-3)".
  *Fix:* a clause without text is never a hit, and citations skip internal path segments.
* **The diff's exact pass paired repeated texts** such as "[Reserved]" across a section. *Fix:*
  only a text found exactly once on each side is an anchor.
* **Path validation rejected real paths** like `text-1`. *Found* by the property test, not by
  reading code.
* **FastAPI could not resolve a type** defined inside `create_app` (a forward reference). *Fix:*
  defined at module level.
* **The TypeScript exporter produced an empty interface for an enum.** *Fix:* enums become string
  unions.

### Shift 08: gold set and eval
* **The eval's vector cache was keyed under another file name** than the one the chunks were
  embedded into, so a run began embedding everything again. *Fix:* one name; the caches merged.
* **A YAML flow mapping split a fact at its comma.** *Fix:* facts are quoted. `check-gold` checks
  every fact against eCFR's text, which is how it was caught.

### Shift 09: gateway and agent loop
Each found by the first live runs, after every scripted test had passed:
* **A socket leaked on every call:** a new HTTP client per call, never closed. *Found* through
  pytest's unraisable-exception warnings, which fail the run.
* **`resolve_reference("1010.380")` found nothing:** the citation grammar needs "§" or "31 CFR",
  but models write the bare number.
* **A wall-time budget on the real clock would make replays diverge** (found by thinking through a
  slow Gemini run before recording anything): a replayed run, which takes milliseconds, would not
  stop where the recording did, and would run past its recordings. *Fix:*
  wall time counts each call's recorded duration. *Lesson:* anything a replay depends on must be
  in the recording.
* **The limiter's token estimate ran high** and refused a request the provider would have taken.
  *Fix:* calibrated from the provider's counts.
* **CI: the memory test failed at 452 MB against a 450 MB budget, but the server uses 405 MB.**
  The probe read `ru_maxrss`, which on Linux survives the fork-and-exec that starts a process, so
  it reported the *test runner's* peak whenever that was larger. Shift 09's new tests made pytest
  bigger and exposed it. *Found* by measuring before blaming anything: the Shift 08 code under the
  same test on CI read 423 MB, locally both read 405 MB, and a child of a 600 MB parent reported
  611 MB against its own 9 MB. *Fix:* the probe reads its own `VmHWM`; the budget did not change.
  *Lesson:* when a number moves, check that you are measuring the right thing before you optimise.
* **CI: an accessibility test failed with "Axe is already running."** Storybook's a11y add-on runs
  axe when a story renders, and axe allows one run at a time. *Fix:* wait for that run to finish,
  retrying on that one error only.

### Shift 10: durable runs and canaries
* **An append built on upsert would have failed on MongoDB** (caught by reading the store before
  using it). An upsert whose fields are all insert-only sends `$set: {}`, which MongoDB rejects,
  though the in-memory store would accept it. *Fix:* a real `append` (`$setOnInsert`), tested on
  both stores. *Lesson:* the in-memory twin is only as good as the contract tests that run on both.
* **A new segment started one request too late.** The rollover check looked at the *last* call's
  prompt, but the next request also carries the new tool results, and ten search hits add about a
  thousand tokens. A prompt just under Groq's limit became one over it, and the limiter refused it
  (`a request of ~8043 tokens exceeds 8000 per minute`). *Found* by a canary run recorded live.
  *Fix:* the check uses the request about to be sent: the larger of the last counted prompt and an
  estimate of the next request (characters / 4), with Groq's limit at 5,200 to cover the estimate's
  10% error. *Lesson:* the estimate had to be a pure function of the request. The limiter's
  calibrated estimate was more accurate, but it exists only for live calls, so a replay would have
  decided differently from its recording.
* **One space broke a committed report.** Rewriting the loop serialised every tool result
  compactly, so a rejected answer went to the model as `{"error":"…"}` instead of `{"error": "…"}`.
  One character in the request changed its hash, and Shift 09's gold sample no longer replayed on
  `main`. *Found* by replaying the previous shift's recordings before shipping; every unit test
  passed. *Fix:* the terminal tools keep their original form, and a test pins the exact bytes of
  each form. *Lesson:* what goes over the wire is a contract with every recording, so a refactor
  must not change it, and the previous shift's replays belong in the release check.

### Shift 11: verifier and as-of answers
* **Gate B rejected correct amounts from tables.** It recognised money only with a "$", and the
  § 1010.821 penalty table prints "5,000 9,250". Ten true penalty answers failed. *Found* by running
  Gate B alone (no model, so free and instant) over the true claims before recording anything.
  *Fix:* a dollar amount also counts as stated when the text has the same number with thousands
  separators; the separators are required, so a section number like 1010 never matches.
* **The test set labelled two true claims false.** To make wrong claims, the generator swapped
  "covered financial institution" for "covered casino". But a casino *is* a financial institution
  under these rules, so the swapped claims were true, and the verifier was right to pass them.
  *Found* by reading the verifier's "misses" instead of reporting the recall. *Fix:* swaps only
  between kinds of institution that do not include each other. *Lesson:* "known by construction"
  is only as good as the construction; read the disagreements.
* **The generator produced nonsense negations.** "Is not a United States person" became "is not
  not", and "No later than April 25" became "yes later than". *Found* by printing samples of every
  kind before using them. *Fix:* existing negations are undone first; "No" is flipped only as an
  answer ("No;", "No,").
* **Gold facts are often fragments** ("90 calendar days.", "$8,708."), meaningless as claims on
  their own. *Fix:* each test claim is the gold question with its answer, and Gate B checks the
  answer part, so a date in the question that the clause need not repeat cannot fail it.
* **`inforce ask` leaked its MongoDB connection.** *Found* by the end-to-end test of the command,
  because pytest turns an unclosed client into an error. *Fix:* the store is closed on every exit.

The first 16 gold questions of the full run (recorded on Groq, 2026-12-03 to 12-04) succeeded 7
times. Every failure was ours. They were *found* by replaying the recordings and reading each
failed run's messages before recording the other 64, and all were fixed before the run began again:

* **A list took one call per item.** `fetch_clause` returned one paragraph, so the model read
  (c)(1)(ii)(A), then (B), then (C), and four runs spent their 12 calls before answering. Two more
  calls failed because `path` was refused next to `clause_id`, which models pass naturally. *Fix:*
  one call returns the clause, the lead-ins of the paragraphs around it and all its subparagraphs
  (each with its own id and interval, up to 3,000 characters, the rest named in `more`); `path`
  with a `clause_id` reads that paragraph of the same section.
* **The last call was spent on another search.** After the budget warning the model still asked
  for a tool it could not use in time. *Fix:* the call after the warning offers only
  `submit_answer` and `hand_off`.
* **One nudge per run.** A second plain-text answer, however late, ended the run as `PROTOCOL`.
  *Fix:* a nudge answers one reply; only two in a row end the run (also on resume).
* **The verifier judged a clause without its lead-in.** "(d)(1) … owns 25 percent or more" does
  not say "beneficial owner"; the lead-in of (d) does. *Fix:* each cited clause is shown with its
  lead-ins and subparagraphs, as the agent read it.
* **The verifier rejected the question's own date** ("As of September 2, 2025, …"), which no
  clause states, and **a bare "Yes."**, which states nothing. *Fix:* Gate B accepts the as-of
  date; "Yes." and "No." belong to the sentence after them.
* **Quotes through a list, and hyphens.** Models join a list's items with "; " and write
  "legal-entity customer" (with U+2011) for "legal entity customer". *Fix:* a quote may be pieces
  of the text, each long enough, and hyphens fold to spaces.
* **The scorer missed right answers.** "More than 20 full‑time employees" (U+2011) did not match
  the gold "full time". *Fix:* facts match with case, odd spaces and hyphens folded; the words
  must still be the gold's ("no later than" for the gold "not later than" still fails, and the
  prompt now asks for the regulation's exact words).

*Lesson:* look at the first results of a long run before paying for the rest of it.

The restarted run (2026-12-07) then stopped making progress: two hourly attempts ran 30 minutes
each and saved nothing.

* **The last-call fix above broke the last call.** Offering only `submit_answer` and `hand_off`
  after the warning made Groq reject the reply (HTTP 400, "attempted to call tool 'fetch_clause'
  which was not in request.tools"): models call the tools they used before, and Groq checks tool
  names before returning anything. Every question that reached its budget failed there, saved no
  cassette, and failed again on every resume. *Found* by wrapping the provider calls of one real
  attempt in a trace. *Fix:* every call offers every tool; after the warning a read call is
  refused with the warning as its result, and the run has two calls, not one, to finish.
* **Failed calls kept their quota reservations.** The client-side limiter reserved each call's
  prompt and 2,048 reply tokens and released them only on success, so the failures above alone
  filled its 200,000 tokens a day. *Fix:* a failed call returns its reservation (a provider that
  did count it says so with its own 429).
* **A provider failure was scored, not paused.** With `--stop-on-quota` a quota hand-off paused
  the batch, but any other provider error became a `PROVIDER_ERROR` result with no cassette
  behind it, so the batch could have finished "done" and missed on replay. *Fix:* it pauses too
  (exit 4), and a reply Groq cannot parse on any of its three samples becomes a plain-text reply
  (the agent nudges) instead of an error that would stop the batch on the same request each time.

*Lesson:* a fix that restricts what a model may do must be tested against the real provider, not
only a scripted one; and a resumable batch must never turn an error into a result.

The first three questions on the fixed code (replayed 2026-12-08) showed two more false rejections
by the verifier, both in one correct answer (boi-disclosure-limits):

* **A sentence that only cites was checked as a claim.** "(See § 1010.955(b)(5)(i) and (ii))."
  states nothing a clause can support, so Gate C called it UNSUPPORTED. *Fix:* a sentence made
  only of references ("§", "31 CFR", paragraph designators, "see", "and") is not a claim. Gate C
  asks about each claim separately, so dropping one changes no other request.
* **A quote of two sentences failed the quote check.** The small model quoted two sentences of
  the clause that are not next to each other, joined by a full stop or a line break; only "...",
  "…" and ";" were allowed as jumps. *Fix:* a sentence end or a line break is a jump too, and each
  piece must still be in the text. The verifier evaluation is unchanged (precision 93.2%, recall
  97.6%), so it hides no wrong claims there.

The next four questions (2026-12-08) showed why runs spent their budget: on Groq the conversation
rolls over every two or three fetches, and the model kept fetching the same clauses.

* **The seed dropped the clause the answer needed.** A rollover repeats the latest reads with their
  text and names the rest. But a fetch adds every item of the list it returns, and a search adds
  ten snippets, so one long list or one search filled the seed, and § 1010.950(a), read first,
  was only named. The model fetched it again, which rolled the conversation over again, and so on:
  1010.950(a) and 1010.955(b) three times each in one run. A re-read also did not count as recent.
  *Found* by printing rollovers next to fetches in the replayed runs. *Fix:* every top-level
  paragraph read gets a short line before any gets a long one; a re-read moves a clause to the
  end (the same way on replay); cut search snippets stay out.
* **An answer written as text was lost.** On its last call gpt-oss wrote submit_answer's arguments
  as plain JSON instead of calling it, and the run ended `BUDGET_EXHAUSTED`. *Fix:* a reply that is
  only a terminal call's arguments (an answer with citations, or a hand-off reason) is taken as
  that call, before it is logged, so the replay and the next request see an ordinary tool call.

Both change requests only after a run's first rollover (or its text answer), so those calls were
recorded again; the seven finished questions kept their earlier calls.

* **Search hits still crowded fetched clauses out of the seed.** A short clause a search returns
  whole counts as read, and each is its own paragraph, so three searches put thirty paragraphs
  ahead of the second item of a section the model had fetched. In handoff-ambiguous-2016-rule,
  § 1010.230(b)(1), fetched at step 11, was only named after the next rollover; with the budget
  spent, the model handed off saying it had no text to quote. *Found* by printing the last seed of
  a failed run. *Fix:* clauses fetch_clause read take their turns first; search hits get the room
  left. This too changes only requests after a rollover.

* **A numbered list's lead-in was a claim of its own.** Claims are an answer's sentences, and the
  splitter joined lines first, so "requires covered financial institutions to:\n1. Establish …"
  became "… to: 1." and "Establish …"; Gate C labelled the first UNSUPPORTED (incomplete), and the
  answer was rejected. *Found* in handoff-ambiguous-2016-rule's final verification (2026-12-09).
  *Fix:* each list item (a number, a letter or a bullet at the start of a line) starts a claim
  without its marker, and a lead-in ending in a colon is read with the first item. No text in the
  verifier set splits differently, so its recorded measurement stands.

* **A verdict cut off mid-reasoning counted as a rejection.** The checking model has 1,024 tokens
  per reply, and in 4 of 224 recorded checks it spent them all reasoning and never called the
  verdict tool. Gate C took that as UNSUPPORTED, so a correct, word-for-word answer was rejected
  twice and handed off (boi-large-operating-company, 2026-12-10). *Found* by reading the raw
  replies behind "the verifier gave no verdict". *Fix:* a reply with no verdict is asked for once
  more, with an instruction to answer at once; a second silence still counts as UNSUPPORTED. Sent
  live twice for each of the four, the second request returned a verdict every time. The first
  request is unchanged, so no other recording is affected.

* **A quote across two cited clauses failed the quote check.** Gate C's model labelled a claim
  SUPPORTED, quoting § 1010.380(d)(4)(i) and then (d)(4)(ii) word for word, but the check looked for
  the quote in one cited clause at a time and overruled it, so a correct answer was rejected twice
  (pair-boi-us-person-exemption, 2026-12-12). *Found* by printing the full verdicts behind the
  rejection. *Fix:* each piece of a quote is checked against all the cited text together; every
  piece must still be copied from it.

* **A quote from a section's table was "not in its text".** The answer check reads a section's
  subparagraphs by citation ("31 CFR 1010.821(…"), but a table's citation is its section's, with
  no suffix. So a word-for-word quote of § 1010.821's penalty table, cited to the section the model
  had fetched, was rejected; the model searched for other wording until its budget ran out
  (pair-penalty-nonwillful-2023, 2026-12-13). *Found* by testing the rejected quote against the
  fetched text in the recorded request. *Fix:* each subparagraph a fetch returns records the clause
  it was fetched with, and that clause's quotes may come from it. Replaying the 36 other finished
  questions with the fix changed none of them.

* **Markdown emphasis hid a fact from the scorer.** An answer stating "**non‑financed transfer** to
  a transferee entity or transferee trust" failed its fact: the asterisks interrupt the gold's
  words, which a reader sees without them (rre-reportable-transfer, 2026-12-16). *Found* by reading
  the failed answer against its gold value. *Fix:* the scorer removes emphasis and code marks
  before matching facts; the words must still be the gold's. Scoring reads recorded runs, so no
  call was recorded again; re-scoring the 61 finished questions changed only this one.

* **A drafting placeholder made a correct citation "stale".** Rule 2021-01919 printed "[INSERT
  DATE OF PUBLICATION IN THE FEDERAL REGISTER]" in § 1010.821's penalty table; its correction
  (C1-2021-01919) set "January 28, 2021", but our parser does not apply that correction's
  instruction, so the derived table kept the placeholder until 2022. The derivation check listed it
  as explained ("unparsed instructions"), which hid it until the agent cited the table for
  2022-01-23 and the scorer, comparing with eCFR, called it stale (pair-penalty-msb-2022, after
  the 14/n change; 2026-12-17). *Fix:* the placeholder is filled with the publication date when a
  rule's text is derived; the check now reads the version as "eCFR corrected later". *Lesson:* an
  explained difference can still be a defect; the one clause changed also shifted search scores
  (term statistics are corpus-wide), so five more questions were recorded again.

* **The same table, a second correction.** Rule 2023-00943 headed the table's last column "… on
  or after 1/19/2022"; C1-2023-00943 (2023-02-03) corrected it to 1/19/2023, as eCFR printed from
  that day. The derived table kept the misprint for good, so the agent's correct $9,966 citation
  for 2024-01-24 scored stale (pair-penalty-msb-2024; 2026-12-18). The check had again filed it as
  "unparsed instructions". *Fix:* a correction that sets a table's far-right heading is parsed, and
  its fix becomes an edge of its own, in force and recorded from the correction's publication, so
  the derived text matches eCFR on both sides of 2023-02-03. Applying it from the start would have
  broken the 2023-01-19 half of pair-penalty-nonwillful-2023, where eCFR still shows the misprint.
  *Lesson:* the first fix should have been followed by a look at every "unparsed instructions"
  entry for the same section. The new table version shifted search scores again: 16 more
  questions are recorded again.

* **Gate B could not read the date a penalty table prints.** The § 1010.821 tables head their last
  column "… assessed on or after 1/24/2022"; Gate B knew "January 24, 2022" and "2022-01-24" but
  not "1/24/2022", so a correct "$14,489 for penalties assessed on or after January 24, 2022" was
  rejected as stating a date no cited clause states, and the agent spent its budget and handed
  off (pair-penalty-nonwillful-2023; 2026-12-20). *Fix:* month-first numeric dates are dates.
  Gate B runs on our side, not the model's, so no recording was invalidated: on replay the first
  answer is accepted where it had been rejected.

The mypy check of the tests also failed on two tests added in this shift (a list passed where the
fake adapter's parameter was invariant, and an interleave test comparing string ids to integers);
both are fixed, and `make typecheck` now runs before each commit here.

---

## 4. Process mistakes (caught before they shipped)

* **Wrong numbers in docs.** Shift 08's first draft gave R's citation count as 216 (the report
  says 225), and quoted its overall success rate (61%) as if it were the as-of questions' rate
  (60%). Both were caught by rereading the report before committing. *Lesson:* copy numbers from
  the report, never from memory.
* **A test that checked the wrong thing.** A canary test planted a quote with a hyphen ("legal-
  entity") that the regulation does not have, so it failed for the test's own reason. Another
  used the single letter "C" as a canary, which occurs in any text. *Lesson:* when a new test
  fails, suspect the test first and check against the data.
* **A test clock off by two.** The wall-time test assumed one clock read per call; there are two.
* **Run ids differed between a recording and its replays.** The run id is part of each proposal's
  id, which the model sees, so the replays missed. That was correct behaviour, and the test was
  fixed.
* **Recordings deleted that were still needed.** Clearing a cassette directory to re-record lost
  calls that had not changed. The committed ones came back from git; the rest had to be recorded
  again, against a daily token limit. *Lesson:* re-record only what a change invalidates; the
  cassettes say which.
* **A config change invalidated recordings.** Lowering Groq's segment limit changed every run whose
  prompt passed 5,000 tokens. The cassettes caught it as misses on replay, never as a silent
  difference, and the affected runs were found by reading each recording's prompt size.
* **Escapes turned into characters.** Writing a file turned `"‐"` escapes into the literal
  characters. The linter caught it.
* **A reformatter broke text replacements** in scripts that edited code by exact match. *Lesson:*
  format after editing, not between edits.
* **Unrelated files edited by accident** (comment widths in three tests). Reverted before commit;
  the diff is read before every commit.

---

## What the checks caught, and how

| Check | What it caught |
|---|---|
| Never drop text; report every anomaly (parser) | eCFR's compilation errors |
| Derivation vs. eCFR, failing on anything unexplained | eCFR's history errors; missing rules |
| Property tests against brute-force oracles | path validation; timeline and interval logic |
| Gold labels checked against eCFR's text | a YAML fact split at its comma |
| Memory budget test | SciPy's import cost; later, measuring the wrong process |
| Cassettes: a replay miss is an error | config changes that alter requests; mismatched run ids; a one-character change to a tool result |
| Kill at every checkpoint, resume, compare | proves resume and idempotent writes (no bug found) |
| Real runs with free models | every provider finding in part 2, and five agent bugs |
