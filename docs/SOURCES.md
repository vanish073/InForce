# Sources: what we know about the data

Facts here were checked against the RBI website on **2026-11-13**, unless marked *to verify*. Every
later shift that learns something about the sources adds it here, with the date.

## 1. The consolidation notice

* **Title:** Consolidation of Regulations – Withdrawal of circulars
* **Reference:** RBI/2025-26/100, DOR.RRC.REC.302/33-01-010/2025-26, dated **November 28, 2025**
* **Page (verified):** `https://www.rbi.org.in/Scripts/BS_CircularIndexDisplay.aspx?Id=13170`, the
  circular-index entry with the full text. The notification-page form
  `NotificationUser.aspx?Id=13170&Mode=0` probably shows the same text (*to verify*, Shift 02).
* **Operative text (paraphrased closely):**
  * Para 1: refers to the press release of 28 Nov 2025 announcing **244 Master Directions**
    consolidating instructions administered by the **Department of Regulation (DoR)**.
  * Para 2: the 244 Master Directions cover instructions issued by DoR and the departments since
    merged into it. Instructions considered obsolete were not carried over.
  * Para 3: **9445 circulars listed in the Annex**, "either circulars whose instructions have been
    consolidated or circulars which have become obsolete / redundant", are **withdrawn with
    immediate effect** and repealed.
  * Para 4 (savings): actions taken or initiated under the repealed instructions continue to be
    governed by them.
* Press coverage gives a different headline count: 238 Master Directions across 11 types of
  regulated entity, plus separate Master Directions on Digital Banking Channels Authorisation. The
  numbers as reported do not reconcile cleanly with 244 (238 + 7 would be 245), so the exact
  breakdown is *to verify* against the press release text in Shift 02. We quote only the notice's
  own figure, 244, until then.

## 2. The annex (withdrawn circulars)

* **Page:** `https://www.rbi.org.in/Scripts/NotificationUserWithdrawnCircular.aspx` (HTML, about
  3.6 MB).
* It holds **three tables**:
  1. "Circulars withdrawn as per recommendations of RRA 2.0": a separate, earlier exercise (about
     714 rows; columns: date, subject, department).
  2. **"Circulars Withdrawn by the Department of Regulation"**: columns `S No.`, `Circular Number`,
     `Circular Name/Title`, `Date`. **Currently 9,458 rows.**
  3. "Circulars Withdrawn by the Department of Supervision": about 628 rows.
* **The page is cumulative, not a frozen snapshot.** The DoR table now starts with 9 rows dated
  **13 February 2026** (amendment directions of 2026). It also includes 2025 Master Directions
  issued on 28 November 2025 that were withdrawn later (for example the four "Prudential Norms on
  Declaration of Dividends" directions). 9,458 − 9 − 4 = 9,445 matches the notice's count, but that
  reconstruction is *unverified*.
  → **Ground truth must come from an archived 28 Nov 2025 snapshot** (Wayback Machine, or the PDF
  annex if RBI published one), checked to total exactly 9,445. We record the snapshot URL, timestamp
  and sha256. *Shift 02.*
* **Deferred repeals.** 16 DoR rows are marked "@", with the note "@-circulars shall be repealed
  with effect from January 01, 2026". None are KYC circulars. We use them as an effective-date test
  on metadata only.
* The annex does **not** say which Master Direction absorbs each circular. Successor mapping must
  come from each Master Direction's own list of repealed circulars, where it has one (*to verify*,
  Shift 02).
* About 3,000 annex rows link to the circular's page, which helps reference resolution.

## 3. The KYC corpus

* A title keyword filter (KYC, Know Your Customer, AML, money laundering, PMLA, CFT, terrorism) on
  the DoR table finds **167 rows**, dated 2001–2025. Most are from 2009–2015. Final curation, by file
  code `14.01.001` plus manual review, happens in Shift 02.
* Spine of the corpus (all present in the annex):
  * *Master Direction – Know Your Customer (KYC) Direction, 2016*, DBR.AML.BC.No.81/14.01.001/2015-16,
    with republished versions listed as "Updated as on 09-08-2019" and "Updated as on 06-11-2024".
  * Amendments, for example DBR.AML.BC.No.1/14.01.001/2016-17 (8 Jul 2016, CKYCR and FPIs),
    DOR.AML.BC.No.66/14.01.001/2019-20 (20 Apr 2020, internal ML/TF risk assessment),
    DOR.AML.REC.13/14.01.001/2023-24 (4 May 2023, wire transfers),
    DOR.AML.REC.49/14.01.001/2024-25 (6 Nov 2024).
  * 2025: DOR.AML.REC.30/14.01.001/2025-26 (12 Jun 2025, *KYC (Amendment) Directions, 2025*),
    DOR.AML.REC.31/14.01.001/2025-26 (12 Jun 2025, *Updation / Periodic Updation of KYC – Revised
    Instructions*), DOR.AML.REC.46/14.01.001/2025-26 (14 Aug 2025, *KYC (2nd Amendment) Directions,
    2025*).
* Successors: the November 2025 KYC Master Directions, issued entity-wise (*exact titles and count to
  verify*, Shift 02).

## 4. Crawling policy and terms

* `https://www.rbi.org.in/robots.txt` answers **HTTP 418** with an "Unauthorised Access" HTML page,
  whatever the user agent. `website.rbi.org.in/*` redirects to the home page. Notification and annex
  pages on `www.rbi.org.in/Scripts/…` return HTTP 200.
* RFC 9309 treats a 4xx on robots.txt as "no restrictions", but because the response looks like bot
  protection we act conservatively. We use a fixed, enumerated corpus (about 250 URLs), at most 1
  request per 3 s, conditional GETs, a permanent cache, no re-crawl unless asked, and a
  manual-download fallback into the same content-addressed store.
* **Terms of use:** *to review and record here before the first bulk fetch* (Shift 02). We
  reproduce RBI text only to cite it, always with the source link, and the product says it is not
  legal advice.

## 5. Other references

* *Reserve Bank of India (Regulation of Payment Aggregators) Directions, 2025*, 15 Sep 2025 (DPSS).
  Out of the primary scope, but relevant to the payment-aggregator profile (*to verify* how it
  points to the KYC directions).
