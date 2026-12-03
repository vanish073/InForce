# Customer discovery kit (M3)

The aim is to show InForce to **five people who read regulations for work** and learn whether the
problem it solves is real for them, and what they would need from it. It is not a sales pitch.
Listen more than you talk; the demo is there to start a conversation about their work.

Who to talk to: a BSA/AML or compliance analyst at a bank, credit union or money services
business; a compliance officer or manager; a regulatory lawyer or paralegal; an auditor or
examiner who tests compliance programs; someone who builds compliance software. Aim for at least
three different roles among the five.

Each session: 30 minutes. 10 on their work, 10 on the demo, 10 on what they would change. Ask
permission before taking notes, and never record anything they say about their employer's
customers or cases.

---

## 1. Interview script

### Their work (before showing anything)

1. Walk me through the last time you needed to know what a regulation said. What were you trying
   to find out, and how did you find it?
2. How often does it matter *which version* of a rule applied: on a past date, or before and after
   a change? Can you remember a recent case?
3. When a rule changes (a final rule, an interim final rule, a correction), how do you learn about
   it, and how do you work out what it changes for you?
4. Where do you look things up today: eCFR, the Federal Register, a vendor service, internal
   memos, colleagues? What do you trust, and why?
5. Have you ever relied on text that turned out to be out of date? What happened?
6. When someone (a colleague, a tool) gives you an answer about a rule, what do you need to see
   before you rely on it?

### After the demo

7. What did you expect it to do that it did not?
8. Was the citation and its "in force from … to …" line enough to trust the answer? What else would
   you check?
9. The agent sometimes hands off instead of answering. Is that useful or annoying? When?
10. If this existed for the rules you work with, where would it fit in your week? What would it
    replace?
11. Which rules or questions would you try first? Which would you never trust it with?
12. Who else should I talk to?

Avoid leading questions ("Wouldn't it be useful if …"). Ask for stories about what they did, not
opinions about what they might do.

---

## 2. Demo steps (about 10 minutes)

Prepare beforehand: the corpus loaded into MongoDB (`make mongo-up`, `make load`, `make
graph-load`, `make embed`), the workbench running (`make serve` and `make web-dev`, or the deployed
URL), and a terminal in `backend/` for `inforce ask`. Rehearse once; if a live model is not
available, use a recorded run (`--llm-provider replay`, or `make eval-agent`) and say so.

1. **The problem, in one example.** Ask: "On 3 June 2024, by when did a company that already
   existed have to file its beneficial ownership report?" Then ask the same question about
   2 June 2025. The answers differ ("January 1, 2025" and then "April 25, 2025") because a rule
   changed in March 2025.

   ```bash
   inforce ask "By when must a company that existed before January 1, 2024 file its initial beneficial ownership information report?" --as-of 2024-06-03
   inforce ask "By when must a company that existed before January 1, 2024 file its initial beneficial ownership information report?" --as-of 2025-06-02
   ```

2. **The evidence.** Show the cited paragraph, its "in force from … to …" dates, and the verbatim
   quote. Open the same section in the workbench and show its versions.
3. **Why it can be trusted.** In one sentence each: the search only returns text in force on the
   asked date; every number and date in the answer is checked against the cited text; a second
   model checks each claim and must quote its support.
4. **What it does not do.** It hands off when unsure, it never changes anything itself, and it
   covers FinCEN's rules in 31 CFR Chapter X only.
5. **Stop and ask** questions 7 to 12.

---

## 3. Notes template (one per session)

Copy this for each interview. Write what they said, in their words where possible, not what you
hoped to hear.

```markdown
## Session N: <role>, <type of organisation> (no names), <date>

**Their job, in one line:**

**How they look up rules today:**

**A real case where the version or date mattered (their story):**

**What they need before relying on an answer:**

**Reactions during the demo (quotes):**

**What they expected that was missing:**

**Where it would fit in their week / what it would replace:**

**Would not trust it with:**

**Referrals:**

**My takeaways (separate from what they said):**
1.
2.
3.
```

---

## 4. After five sessions

Summarise across the five, in `docs/customer-discovery-findings.md`:

* Is "which version applied on a date" a problem they have, how often, and what it costs them?
* What did every participant need to see before trusting an answer?
* The three most common requests, and the three most common doubts.
* What should change in the roadmap (Shifts 12–17) as a result, and what should not.
