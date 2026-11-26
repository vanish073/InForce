import type { Page, Route } from "@playwright/test";

import type { Clause, ClausePage, Document, DocumentList, DocumentSummary } from "../src/api/schema";

/** A deterministic synthetic document: `total` clauses with varied depth and text length. */
export const SYNTHETIC_ID = "test:synthetic@10000";

const WORDS = "the covered financial institution shall maintain records of each transfer and report any suspicious activity within thirty calendar days of initial detection".split(" ");

function random(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return state / 4294967296;
  };
}

const MARKERS = [
  (n: number) => String.fromCharCode(97 + (n % 26)),
  (n: number) => String(n + 1),
  (n: number) => ["i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"][n % 10] ?? "i",
  (n: number) => String.fromCharCode(65 + (n % 26)),
];

export function syntheticClause(docId: string, order: number): Clause {
  const next = random(order * 7919 + 17);
  if (order === 0) {
    return {
      id: `cv_${order}`, doc_id: docId, lineage_id: "cl_0", path: "", kind: "section", marker: null,
      heading: null, level: null, ordinal: null, text: "§ 9999.1 A synthetic section of 10,000 clauses.",
      text_sha: "0", parent_id: null, order, depth: 0, span: { char_start: 0, char_end: 0 }, attrs: {},
    };
  }
  const depth = 1 + (order % 4);
  const words = 4 + Math.floor(next() * (next() < 0.1 ? 220 : 45)); // a few very long paragraphs
  const text = Array.from({ length: words }, (_, i) => WORDS[(order + i) % WORDS.length]).join(" ");
  const marker = MARKERS[depth - 1]?.(order) ?? "a";
  return {
    id: `cv_${order}`, doc_id: docId, lineage_id: `cl_${order}`, path: `p${order}`, kind: "paragraph",
    marker: `(${marker})`, heading: null, level: depth, ordinal: 1, text: `${text}.`, text_sha: String(order),
    parent_id: "cv_0", order, depth, span: { char_start: 0, char_end: 0 }, attrs: {},
  };
}

export function syntheticDocument(id: string, total: number): Document {
  return {
    id, source_kind: "ecfr_section_version", kind: "section", citation: "31 CFR 9999.1",
    title: "§ 9999.1 Synthetic section", published_on: "2026-01-01", effective_from: "2026-01-01",
    effective_basis: "ecfr_version_date", version_label: "2026-01-01", lineage_id: "test:synthetic",
    parse_status: "parsed", placeholder: false, clause_count: total, anomaly_count: 0,
    cfr_refs: [{ title: "31", part: "9999", section: "9999.1" }],
    source: { url: null, sha256: null, content_type: null },
    ecfr: { part: "9999", subpart: null, version_date: "2026-01-01", issue_dates: ["2026-01-01"], substantive: true,
      removed: false, reserved_range: false, heading: "Synthetic section" },
    fr: null,
    parse: { status: "parsed", error: null, placeholder: false, text_preserved: true, quality: null, anomalies: [] },
  };
}

function summary(doc: Document): DocumentSummary {
  const { id, source_kind, kind, citation, title, published_on, effective_from, effective_basis, version_label,
    lineage_id, parse_status, placeholder, clause_count, anomaly_count } = doc;
  return { id, source_kind, kind, citation, title, published_on, effective_from, effective_basis, version_label,
    lineage_id, parse_status, placeholder, clause_count, anomaly_count };
}

export interface MockApi {
  requests: string[];
}

/** Serve `/api/*` for the given documents (id → clause count). Unknown ids answer 404. */
export async function mockApi(page: Page, documents: Record<string, number>): Promise<MockApi> {
  const state: MockApi = { requests: [] };
  const docs = Object.fromEntries(Object.entries(documents).map(([id, total]) => [id, syntheticDocument(id, total)]));
  const json = (route: Route, body: unknown, status = 200) =>
    route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
  const notFound = (route: Route, code: string) =>
    json(route, { error: { code, message: "not found" } }, 404);

  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    state.requests.push(url.pathname + url.search);
    const path = url.pathname.replace(/^\/api/, "");
    if (path === "/stats") {
      return json(route, { documents: Object.keys(docs).length, by_source_kind: {}, by_kind: {}, by_part: { "9999": 1 } });
    }
    if (path === "/documents") {
      const items = Object.values(docs).map(summary);
      const body: DocumentList = { items, total: items.length, next_after: null };
      return json(route, body);
    }
    const clauses = /^\/documents\/(.+)\/clauses$/.exec(path);
    if (clauses?.[1] !== undefined) {
      const id = decodeURIComponent(clauses[1]);
      const doc = docs[id];
      if (!doc) return notFound(route, "DOCUMENT_NOT_FOUND");
      const total = doc.clause_count;
      let offset = Number(url.searchParams.get("offset") ?? 0);
      const limit = Number(url.searchParams.get("limit") ?? 200);
      const wanted = url.searchParams.get("path");
      if (wanted !== null) {
        const order = wanted === "" ? 0 : Number(wanted.replace(/^p/, ""));
        if (!Number.isInteger(order) || order < 0 || order >= total) return notFound(route, "CLAUSE_NOT_FOUND");
        offset = order;
      }
      const end = Math.min(total, offset + limit);
      const items = Array.from({ length: Math.max(0, end - offset) }, (_, i) => syntheticClause(id, offset + i));
      const body: ClausePage = { doc_id: id, items, total, offset, next_offset: end < total ? end : null };
      return json(route, body);
    }
    const one = /^\/documents\/(.+)$/.exec(path);
    if (one?.[1] !== undefined) {
      const doc = docs[decodeURIComponent(one[1])];
      return doc ? json(route, doc) : notFound(route, "DOCUMENT_NOT_FOUND");
    }
    return notFound(route, "NOT_FOUND");
  });
  return state;
}
