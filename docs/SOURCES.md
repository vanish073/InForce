# Sources: what we know about the data

Facts here were checked against the live APIs on **2026-11-13**, unless marked *to verify*. Every
later shift that learns something about the sources adds it here, with the date.

## 0. Why not the RBI corpus (history)

Shifts 01 and 02 first targeted the Reserve Bank of India's 28 November 2025 consolidation (9,445
circulars withdrawn, RBI/2025-26/100). On 2026-11-13 the terms-of-use review found that RBI's
Disclaimer page says: *"Except as set forth below, caching and links to, and the framing of this
Web Site or any of the contents are prohibited"*, and that hyper-linking to an internal page needs
*"a specific request for, and secure permission from RBI"*. InForce needs a permanent local store
and source links, so we switched to sources whose terms allow both (ADR-011). What we learned about
the RBI annex is kept in git history (`shift-01`).

## 1. Licence and access terms

* **Public domain.** The Code of Federal Regulations and the Federal Register are works of the
  United States Government, which are not subject to copyright (17 U.S.C. §105). We may store,
  index, quote and link them. We still attribute the source on every citation.
* **APIs only.** Both sites answer scripted requests to their HTML pages with a CAPTCHA page that
  says: *"Due to aggressive automated scraping of FederalRegister.gov and eCFR.gov, programmatic
  access to these sites is limited to access to our extensive developer APIs."* InForce therefore
  fetches **only** API endpoints (and the full-text XML URLs that the Federal Register API itself
  returns). It never fetches HTML pages.
* **robots.txt (ecfr.gov)** disallows, among others, `/api/versioner/v1/full/`, under the comment
  "Don't index developer tool links". We read this as aimed at search-engine indexing, not at API
  clients, because the same site directs programmatic users to these APIs. We are not an indexer:
  we fetch a fixed, enumerated set (about 1,000 requests in total), slowly, once, and cache it.
* **Politeness.** At most one request per 1.5 s per host, conditional GETs, exponential backoff on
  429 and 5xx, an honest `User-Agent` with the project URL, no re-fetch unless asked.
* **Reliability (observed 2026-11-13).** eCFR connections sometimes fail for about half a minute
  (`ConnectError`, about 1.8 s connect time when it works; DNS returns NAT64 IPv6 addresses on our
  network). The fetcher retries up to 8 times with backoff capped at 60 s, and the ingest records a
  text that still fails, carries on, and retries it on the next run.
* *To verify:* published rate limits for either API (none found yet). The full ingest (about 500
  requests at one per 1.5 s) completed without a single 429.

## 2. eCFR (the regulation text, point in time)

* **Corpus: 31 CFR Chapter X**, the Bank Secrecy Act regulations administered by FinCEN (Financial
  Crimes Enforcement Network). Parts, with the labels returned by the structure endpoint:

  | Part | Label |
  |---|---|
  | 1010 | General Provisions |
  | 1020 | Rules for Banks |
  | 1021 | Rules for Casinos and Card Clubs |
  | 1022 | Rules for Money Services Businesses |
  | 1023 | Rules for Brokers or Dealers in Securities |
  | 1024 | Rules for Mutual Funds |
  | 1025 | Rules for Insurance Companies |
  | 1026 | Rules for Futures Commission Merchants and Introducing Brokers in Commodities |
  | 1027 | Rules for Dealers in Precious Metals, Precious Stones, or Jewels |
  | 1028 | Rules for Operators of Credit Card Systems |
  | 1029 | Rules for Loan or Finance Companies |
  | 1030 | Rules for Housing Government Sponsored Enterprises |
  | 1031 | Rules for Persons Involved in Real Estate Closings and Settlements |
  | 1032 | "XXX" (a placeholder: no versions yet, see §2.3) |
  | 1060 | Provisions Relating to the Comprehensive Iran Sanctions, Accountability, and Divestment Act |

* **Size (2026-11-13; eCFR title 31 up to date as of 2026-11-10):** **294 section entries** (280
  sections and 14 reserved ranges such as `1022.610-1022.670`) with **404 versions** in total,
  changed on **45 distinct amendment dates**, and **357 distinct (section, date) pairs** (the rest
  are re-issues of the same date, mostly non-substantive). The earliest version date is 2016-12-23.
  One section was removed (§ 1010.655, on 2020-08-10). Part 1010 is the most active, with 55
  substantive versions after 2017-01-03.

### 2.1 Endpoints

| Endpoint | Returns | Notes |
|---|---|---|
| `/api/versioner/v1/titles.json` | per-title `latest_amended_on`, `up_to_date_as_of` | freshness check |
| `/api/versioner/v1/versions/title-31.json?part=P` | every version of every section in part P: `date`, `amendment_date`, `issue_date`, `identifier`, `substantive`, `removed` | the ground-truth index |
| `/api/versioner/v1/structure/{date}/title-31.json` | the hierarchy (chapters, parts, subparts, sections) on a date | about 1.8 MB for title 31 |
| `/api/versioner/v1/full/{date}/title-31.xml?part=P&section=S` | the XML text of a section as it stood on `date` | **requires `Accept-Encoding` permitting compression** (otherwise HTTP 406) |

* **Pitfall: `chapter=X` is silently ignored** by the versions endpoint. It returns all of title 31
  (10,325 versions, paginated 1,000 per page). The adapter queries part by part and checks that
  every returned row belongs to the requested part.

### 2.2 The XML

A section is a `<DIV8 N="1010.230" TYPE="SECTION">` with a `<HEAD>` and a flat run of `<P>`
elements. Paragraph markers are inline at the start of each `<P>`: `(a)`, `(1)`, `(i)`, `(A)`, and
italic `(<I>1</I>)`. The nesting is not in the markup, so the parser infers it (DESIGN §7), and the
`(i)` letter-or-roman ambiguity is real.

**Parsing the whole corpus (2026-11-13, Shift 03; unchanged on 2026-11-15 after the Shift 04
parser changes).** All 342 section versions with text parse;
8 are placeholders. No text is lost or moved in any of them. Exactly 9 anomalies remain, all in
§ 1010.380, and all are **eCFR compilation errors**: the official Federal Register text is correct.

* **Unclosed markers** (8 occurrences, versions 2024-01-01 to 2026-08-14, still present in the
  current text): eCFR has `(<I>2</I> The reorganization, …` and `(<I>3</I> As a grantor …`. The
  final rule (87 FR 59498, 2022-09-30) has `<E T="03">(2)</E>`, an italic run that includes both
  parentheses; eCFR's conversion lost the closing one. The parser accepts the marker, keeps its
  place in the tree, and reports `unclosed_marker`.
* **A paragraph that should have been replaced** (version 2024-01-01 only): (a)(1) has
  `(ii)(A) … (B) …` and then a second `(ii) Any entity that becomes a foreign reporting company …`.
  The second is the 2022 text. 88 FR 83499 (2023-11-30, effective 2024-01-01) says "revise
  paragraphs (a)(1)(i) and (ii)", which replaces it, but eCFR kept both until its 2024-08-06
  version. Reported as `duplicate_or_backwards` (path `a/1/ii~2`). For the replay benchmark this
  is a documented eCFR label error: a system that follows the Federal Register correctly will
  disagree with eCFR on § 1010.380(a)(1)(ii) from 2024-01-01 to 2024-08-05 (EVALUATION §3.2).

Policy: source text is never corrected. Clause text stays exactly as eCFR serves it (the verifier
checks quotes as exact substrings), and every anomaly is recorded with its clause path.

Heading separators between an italic heading and the next marker, counted over the corpus: a
space after a period or colon, an em dash (126), and a spaced hyphen ` - ` (14). One lead-in style
(`… means: (1)`, `…—(1)` without italics) occurs in exactly two paragraphs.

### 2.3 Placeholders: known, not yet in force

Before a new section takes effect, eCFR shows a placeholder. On 2023-06-01, § 1010.380 was:

```xml
<HEAD>1010.380 xxx</HEAD>
<XREF ID="20220930" REFID="25">Link to an amendment published at 87 FR 59591, Sept. 30, 2022.</XREF>
```

The real text appears on 2024-01-01, the rule's effective date. So an eCFR version dated D whose
section is a placeholder means "known on D, not in force". The ground-truth builder must treat it
that way (it is exactly the valid-time vs. knowledge-time split of ADR-002).

### 2.4 Version fields (observed meaning, *to verify against the API documentation*)

* `date` / `amendment_date`: the day the version takes effect in eCFR (valid time).
* `issue_date`: the day eCFR published that version (knowledge time). § 1010.100 has two versions
  dated 2016-12-23, issued 2016-12-30 and 2023-04-10. The second is non-substantive
  (`substantive: false`), an editorial correction recorded years later.
* `removed: true`: the section was removed on that date.
* **Reserved ranges.** Runs of reserved sections are one entry whose identifier is a range
  (`1022.610-1022.670`, name "§§ 1022.610-1022.670 [Reserved]"). All 14 are dated 2016-12-23. They
  hold no text, so the corpus fetches none for them (the full-text endpoint takes one section).
* `date` always equals `amendment_date`, and `issue_date` is never before `date` (checked on every
  parse; a violation stops the pipeline).

### 2.5 eCFR's history, checked against the Federal Register (2026-11-26, Shift 06)

The derivation rebuilds every section from the 2016-12-23 baseline and the Federal Register alone,
and is then compared with each later eCFR version (`eval/validity/report.md`). Of 71 eCFR versions
after the baseline, 52 read exactly as derived. The other 19 are all explained, and so are the 31
of 32 days where only the derived text changes that eCFR does not match; they show how eCFR's
history differs from the law:

* **Placeholders** (8): § 1010.380 on 2022-09-30, 2023-11-08 and 2023-11-30, and §§ 1010.660,
  1010.661, 1010.663, 1010.664 and 1010.955 on their publication dates (§ 2.3).
* **Text before it takes effect, or history rewritten**: eCFR's § 1010.821 version of 2019-10-04
  prints the penalty table "assessed on or after February 19, 2020"; the table of October 10, 2019
  (2019-22094) is in no eCFR version at all.
* **Late**: part 1031 (residential real estate, 2024-19198) takes effect 2025-12-01; eCFR shows it
  from 2025-12-03.
* **eCFR errors it corrected itself, with no rule**: § 1010.380(a)(1)(ii) compiled twice on
  2024-01-01 until 2024-08-06 (§ 2.2); a stray ` />` after footnote markers in §§ 1010.410 and
  1020.410 from 2020-09-03 until 2020-09-15.
* **Editorial changes with no rule** (2018-06-19, §§ 1022.320, 1022.380, 1023.320, 1025.320): eCFR
  fixed its own codification of the 2016 SAR-form rule ("SARB" for "SAR", "with the FinCEN",
  a leftover "by the Securities and Futures Industry").
* **Corrections the grammar does not apply** (3, § 1010.821): column headings and printed-text
  corrections of penalty tables (2019-21156, C1-2021-01919, C1-2023-00943).
* **Typography**: XML before 2018 writes " -" where later XML and the Federal Register write "—";
  the comparison treats them alike.
* **Future** (28): the investment adviser rule (2024-19260) was delayed to 2028-01-01 by 2025-24184,
  so eCFR cannot show it yet.

The resolver also finds **cross-references in the regulation that point nowhere** (10, in the
text in force): § 1010.605(c)(2)(ii)–(iv) and (f)(1) still cite (e)(1)(viii)–(x), and
§§ 1010.610 and 1010.620 cite § 1010.605(e)(1)(vii), all removed or renumbered by 2020-20325;
§ 1010.380(c)(2)(xix)(A) cites "(c)(1)(xix)(A)"; § 1031.320(e)(2)(iii)(F) cites (j)(1)(ii), and
(j)(1) has no subparagraphs.

## 3. Federal Register (the amending documents)

* `/api/v1/documents.json` with `conditions[agencies][]=financial-crimes-enforcement-network`.
  Counts on 2026-11-13: **78 rules** (`RULE`, of which 54 published since 2016-01-01), **68
  proposed rules** (`PRORULE`), **178 notices**.
* **The agency tag alone misses rules that change Chapter X** (found 2026-11-26, Shift 06, when
  the derivation disagreed with eCFR on 2020-11-16). The API tags some only "Treasury
  Department": 2020-20325 (CIP, AML programs and beneficial ownership for banks lacking a federal
  functional regulator, 85 FR 57129; it removes and redesignates paragraphs in §§ 1010.205,
  1010.605, 1020.100, 1020.210 and 1020.220), 2018-05550 (a Treasury-wide penalty adjustment that
  revises table 1 of § 1010.821) and 2025-06353 ("Eliminating Unnecessary Regulations", which
  removes and reserves § 1010.820). So the listing is the union of the FinCEN listing and, for
  each Chapter X part, `conditions[cfr][title]=31&conditions[cfr][part]=<part>`, for rules and
  proposed rules; a document listed twice must be identical in both listings. With the parts
  listed, the corpus has **150** Federal Register documents (2026-11-26: the three above, and one
  proposed rule published on 2026-11-19).
* Useful fields: `document_number`, `citation` (e.g. `90 FR 13688`), `publication_date`,
  `effective_on`, `action` ("Final rule.", "Interim final rule; request for comments.", "Order."),
  `cfr_references` (title and part), `full_text_xml_url`, `correction_of`.
* **Full-text XML** (URL returned by the API, e.g.
  `https://www.federalregister.gov/documents/full_text/xml/2025/03/26/2025-05199.xml`) holds the
  amendatory instructions: `<REGTEXT TITLE="31" PART="1010">` blocks of `<AMDPAR>` paragraphs such
  as *"2. Section 1010.380 is amended by: a. Revising paragraph (a)(1)(i) and (ii); b. Removing
  paragraph (a)(1)(iii); c. Redesignating paragraph (a)(1)(iv) as (a)(1)(iii); d. Adding paragraph
  (a)(2)(vi)"*, and a `<DATES>`/`<EFFDATE>` statement ("This rule is effective March 26, 2025.").
* Titles are sometimes missing a separator where the printed title had a line break or dash
  ("Bank Secrecy Act RegulationsSpecial Currency ..."). We keep the API's text unchanged.
* Six documents from 1997–1999 have no full-text XML in the API (`full_text_xml_url` is null).
  They predate eCFR's history window, so they are listed in the manifest without text.
* "Rules" include orders (special measures, geographic targeting orders) with their own effective
  periods. Proposed rules are never in force: they are the decoys a plain retriever will cite.
* **Kinds** (`documents.kind`, from `type`, `correction_of` and `action`; 2026-11-15): 56 rules, 2
  interim final rules, 13 orders, 7 corrections and 68 proposed rules. Corrections are the three
  `C1-` documents (no `action`; `correction_of` links the corrected document), three "Correcting
  amendment(s)." and one "Final rule; correction.". "Proposed rule; correction." stays a proposed
  rule: it is never in force.

### 3.1 The full-text XML (observed 2026-11-15, Shift 04, on all 140 documents with XML)

* **Root and regions.** `<RULE>` or `<PRORULE>`, holding `<PREAMB>` (masthead: `<AGENCY>`,
  `<SUBAGY>`, `<CFR>`, `<DEPDOC>`, `<RIN>`, `<SUBJECT>`; then `<AGY>`, `<ACT>`, `<SUM>`,
  `<DATES>` or `<EFFDATE>`, `<ADD>`, `<FURINF>`), `<SUPLINF>` (commentary under
  `<HD SOURCE="HD1|HD2|…">` headings, the list of subjects, the regulatory text, the signature),
  and the trailer (`<FRDOC>`, `<BILCOD>`). Page breaks are `<PRTPAGE P="13689"/>`.
* **Regulatory text has no single wrapper.** 53 documents have `<AMDPAR>` inside
  `<REGTEXT TITLE="31" PART="…">`; 35 put `<PART>`, `<AMDPAR>` and `<SECTION>` straight into
  `<SUPLINF>` (older rules and most proposed rules); 2 have `<REGTEXT>` holding sections without
  any `<AMDPAR>`; 50 have no regulatory text at all (orders, notices of proposed rulemaking that
  only ask questions, extensions). The parser therefore recognises regulatory text by element.
* **Elisions.** 235 `<STARS/>` elements, plus "* * *" inside paragraphs (`(a) * * *`,
  `(2) <E T="03">Exempt person.</E> * * *`): an amendment quotes only the paragraphs it changes.
* **Italic markers** are printed with the parentheses inside the run, `<E T="03">(1)</E>` (129
  occurrences), where eCFR prints `(<I>1</I>)`.
* **Pretty-printed.** The API indents every element on its own line, inline elements included, so
  `(A)(<E T="03">1</E>)` arrives as `(A)(⏎ 1⏎ )`. The indent step is 4 in 139 documents (base 12
  in 120, 16 in 19) and 2 in one (base 6). The parser removes exactly that whitespace and keeps the
  document's own spaces, then checks that no character was lost.
* **Empty paragraphs.** 47 `<P>` elements hold nothing, or only an em space (`<P> </P>` under
  "SUPPLEMENTARY INFORMATION:", `<P/>` under a contact heading). They are kept as empty text
  clauses and counted in the quality report.
* **Drafting slips in quoted regulatory text** (the source is never corrected; each one is
  reported with its path in `eval/parse_quality/report.md`):
  * a fifth-level marker set in roman type, `(1)` under `(A)` where only an italic `(1)` fits: 14
    times, in `fr:2015-21318` (§ 1031.320) and `fr:2026-06271` (§ 1010.930). Reported as
    `marker_not_italic`; the parser keeps them at level 5;
  * a plain marker set in italics, `(b)` and `(ii)`: twice (`fr:2026-17871`, `fr:2026-06271`),
    `marker_unexpectedly_italic`;
  * `(G Date of transaction;`, missing its closing parenthesis (`fr:2023-23449`, § 1010.662): the
    paragraph stays text inside (F), so the following (H) shows as a `sequence_gap`;
  * `(iii)` followed by `(vi)` in § 1023.410 as quoted by `fr:E8-25550`: a `sequence_gap`;
  * `(A)` directly under a `(1)` whose `(i)` and `(ii)` are inline in its running text (twice in
    `fr:2026-06963`): `skipped_level`;
  * a repeated `(i)` in § 1010.955 as quoted by `fr:2022-27031`: `duplicate_or_backwards`.

## 4. A worked example: beneficial ownership reporting, § 1010.380

eCFR versions of § 1010.380 (date, substantive): 2022-09-30 (placeholder), 2023-11-08, 2023-11-30,
2024-01-01 (text in force), 2024-01-01 (non-substantive, issued 2024-01-03), 2024-08-06,
2024-09-04, 2024-10-18, 2025-03-26, 2026-08-14.

Federal Register rules titled "beneficial ownership information reporting" (publication date,
effective date, citation):

| Published | Effective | Citation | Title (shortened) |
|---|---|---|---|
| 2022-09-30 | 2024-01-01 | 87 FR 59498 | Beneficial Ownership Information Reporting Requirements |
| 2023-11-08 | 2024-01-01 | 88 FR 76995 | Use of FinCEN Identifiers for Reporting Beneficial Ownership Information |
| 2023-11-30 | 2024-01-01 | 88 FR 83499 | Beneficial Ownership Information Reporting Deadline Extension |
| 2024-10-18 | (none given) | 89 FR 83782 | Update to the Public Utility Exemption |
| 2025-03-26 | 2025-03-26 | 90 FR 13688 | BOI Reporting Requirement Revision and Deadline Extension (interim final rule) |
| 2026-08-14 | 2026-08-14 | 91 FR 52508 | Beneficial Ownership Information Reporting Requirement Revision (final rule) |

Ten versions in four years, effective dates that differ from publication dates, an interim rule
later replaced by a final rule: this one section already contains most of what the validity graph
has to get right.

Another case: a final rule published 2026-01-02, "Delaying the Effective Date of the Anti-Money
Laundering/Countering the Financing of Terrorism ..." (CFR parts 1010 and 1032), has
`effective_on` 2028-01-01, and Part 1032 is still the "XXX" placeholder. That is a real
"not yet effective" case.
