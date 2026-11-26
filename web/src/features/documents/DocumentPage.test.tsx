import { screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { Document, EcfrDetails } from "../../api/schema";
import { clause, document } from "../../test/data";
import { renderRoute, stubApi } from "../../test/render";

const json = (body: unknown) =>
  Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));

const ECFR: EcfrDetails = {
  part: "1010", subpart: "B", version_date: "2016-12-23", issue_dates: ["2016-12-30"], substantive: true,
  removed: false, reserved_range: false, heading: null,
};

function api(doc: Document) {
  return stubApi((url) => {
    const path = decodeURIComponent(url.pathname);
    if (path === `/api/documents/${doc.id}`) return { body: doc };
    if (path === `/api/documents/${doc.id}/clauses`) {
      const items = doc.clause_count > 0 ? [0, 1, 2].map((i) => clause(i, { doc_id: doc.id })) : [];
      return { body: { doc_id: doc.id, items, total: items.length, offset: 0, next_offset: null } };
    }
    return undefined;
  });
}

describe("DocumentPage", () => {
  it("shows the document's facts and its clause tree", async () => {
    const doc = document();
    api(doc);
    renderRoute(`/documents/${doc.id}`);
    expect(await screen.findByRole("heading", { level: 1 })).toHaveTextContent("§ 1010.230 Beneficial ownership");
    expect(screen.getByText("In eCFR from").nextSibling).toHaveTextContent("2016-12-23");
    expect(await screen.findByText("Paragraph 1 text.")).toBeInTheDocument();
    expect(screen.getByText("3 clauses")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Clauses" })).toBeInTheDocument();
  });

  it("explains why a section has no text", async () => {
    const removed = document({ id: "ecfr:31/1010.655@2020-08-10", parse_status: "no_text", clause_count: 0 });
    api({ ...removed, ecfr: { ...ECFR, version_date: "2020-08-10", removed: true } });
    renderRoute(`/documents/${removed.id}`);
    expect(await screen.findByText("This section was removed on 2020-08-10.")).toBeInTheDocument();
  });

  it("explains a reserved range and a Federal Register document without XML", async () => {
    const reserved = document({ id: "ecfr:31/1022.610-1022.670@2016-12-23", parse_status: "no_text", clause_count: 0 });
    api({ ...reserved, ecfr: { ...ECFR, reserved_range: true } });
    const view = renderRoute(`/documents/${reserved.id}`);
    expect(await screen.findByText(/range of reserved sections/)).toBeInTheDocument();
    view.unmount();
    const old = document({ id: "fr:97-16396", source_kind: "fr_document", kind: "proposed_rule", parse_status: "no_text",
      clause_count: 0, ecfr: null, fr: { document_number: "97-16396", type: "Proposed Rule", action: null, effective_on: null,
        correction_of: null, dates_statement: null, action_statement: null, rin: null, regtext_parts: [],
        amendatory_instructions: null, quoted_sections: [], first_page: null, last_page: null } });
    api(old);
    renderRoute(`/documents/${old.id}`);
    expect(await screen.findByText(/no full-text XML/)).toBeInTheDocument();
    expect(screen.getByText("Never in force")).toBeInTheDocument();
  });

  it("flags a placeholder and lists parse anomalies", async () => {
    const doc = document({ placeholder: true, anomaly_count: 1 });
    api({ ...doc, parse: { ...doc.parse, anomalies: [{ kind: "unclosed_marker", block: 4, path: "d/1/i/C/2", detail: "(2: closing parenthesis missing" }] } });
    renderRoute(`/documents/${doc.id}`);
    expect(await screen.findByText(/known but not yet in force/)).toBeInTheDocument();
    expect(screen.getByText("1 parse anomaly (source text kept as is)")).toBeInTheDocument();
    expect(screen.getByText("d/1/i/C/2")).toBeInTheDocument();
  });

  it("shows a missing document as an alert", async () => {
    stubApi(() => undefined);
    renderRoute("/documents/fr:nope");
    expect(await screen.findByRole("alert")).toHaveTextContent("Document not available");
  });
});

describe("DocumentPage requests", () => {
  it("asks for the first clause page and a deep link's clause without waiting for the document", async () => {
    const id = "ecfr:31/1010.230@2016-12-23";
    const requested: string[] = [];
    vi.stubGlobal("fetch", (input: string) => {
      const url = new URL(input, "http://localhost");
      requested.push(decodeURIComponent(url.pathname) + url.search);
      if (url.pathname.endsWith("/clauses")) return json({ doc_id: id, items: [], total: 0, offset: 0, next_offset: null });
      return new Promise<Response>(() => undefined); // the document never arrives
    });
    renderRoute(`/documents/${id}?clause=b/1`);
    await vi.waitFor(() => {
      expect(requested).toEqual(expect.arrayContaining([
        `/api/documents/${id}`,
        `/api/documents/${id}/clauses?offset=0&limit=200`,
        `/api/documents/${id}/clauses?path=b%2F1&limit=1`,
      ]));
    });
    expect(screen.getByLabelText("Loading document")).toBeInTheDocument();
  });
});
