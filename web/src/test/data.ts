import type { Clause, Document, DocumentSummary } from "../api/schema";

export function summary(overrides: Partial<DocumentSummary> = {}): DocumentSummary {
  return {
    id: "ecfr:31/1010.230@2016-12-23", source_kind: "ecfr_section_version", kind: "section",
    citation: "31 CFR 1010.230", title: "§ 1010.230 Beneficial ownership requirements for legal entity customers.",
    published_on: "2016-12-30", effective_from: "2016-12-23", effective_basis: "ecfr_version_date",
    version_label: "2016-12-23", lineage_id: "ecfr:31/1010.230", parse_status: "parsed", placeholder: false,
    clause_count: 3, anomaly_count: 0, ...overrides,
  };
}

export function document(overrides: Partial<Document> = {}): Document {
  return {
    ...summary(),
    cfr_refs: [{ title: "31", part: "1010", section: "1010.230" }],
    source: { url: null, sha256: null, content_type: null },
    ecfr: { part: "1010", subpart: "B", version_date: "2016-12-23", issue_dates: ["2016-12-30"], substantive: true,
      removed: false, reserved_range: false, heading: "Beneficial ownership requirements for legal entity customers." },
    fr: null,
    parse: { status: "parsed", error: null, placeholder: false, text_preserved: true, quality: null, anomalies: [] },
    ...overrides,
  };
}

export function clause(order: number, overrides: Partial<Clause> = {}): Clause {
  return {
    id: `cv_${order}`, doc_id: "ecfr:31/1010.230@2016-12-23", lineage_id: `cl_${order}`, path: order === 0 ? "" : `p${order}`,
    kind: order === 0 ? "section" : "paragraph", marker: order === 0 ? null : `(${String.fromCharCode(96 + order)})`,
    heading: null, level: order === 0 ? null : 1, ordinal: order === 0 ? null : order,
    text: order === 0 ? "§ 1010.230 Beneficial ownership requirements." : `Paragraph ${order} text.`,
    text_sha: String(order), parent_id: order === 0 ? null : "cv_0", order, depth: order === 0 ? 0 : 1,
    span: { char_start: 0, char_end: 0 }, attrs: {}, ...overrides,
  };
}
