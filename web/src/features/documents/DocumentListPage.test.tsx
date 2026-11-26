import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { summary } from "../../test/data";
import { renderRoute, stubApi } from "../../test/render";

const STATS = { documents: 2, by_source_kind: {}, by_kind: {}, by_part: { "1010": 2, "1020": 1 } };
const ITEMS = [
  summary({ anomaly_count: 3 }),
  summary({ id: "fr:2024-02565", source_kind: "fr_document", kind: "proposed_rule", citation: "89 FR 12345",
    title: "A proposal", version_label: "89 FR 12345" }),
];

function api(items = ITEMS) {
  return stubApi((url) => {
    if (url.pathname === "/api/stats") return { body: STATS };
    if (url.pathname === "/api/documents") return { body: { items, total: items.length, next_after: null } };
    return undefined;
  });
}

describe("DocumentListPage", () => {
  it("lists documents with their kind and flags, linking to each", async () => {
    api();
    renderRoute("/documents");
    expect(await screen.findByText("2 documents")).toBeInTheDocument();
    const rows = screen.getAllByRole("listitem");
    expect(within(rows[0] as HTMLElement).getByRole("link")).toHaveAttribute("href", "/documents/ecfr:31/1010.230@2016-12-23");
    expect(within(rows[0] as HTMLElement).getByText("3 anomalies")).toBeInTheDocument();
    expect(within(rows[0] as HTMLElement).getByText("from 2016-12-23")).toBeInTheDocument();
    expect(within(rows[1] as HTMLElement).getByText("Proposed rule")).toBeInTheDocument();
  });

  it("keeps filters in the URL and sends them to the API", async () => {
    const calls = api();
    const { router } = renderRoute("/documents");
    await screen.findByText("2 documents");
    await userEvent.selectOptions(screen.getByLabelText("Kind"), "proposed_rule");
    await userEvent.selectOptions(screen.getByLabelText("CFR part"), "1020");
    await userEvent.type(screen.getByLabelText("Search id, citation or title"), "beneficial{Enter}");
    expect(router.state.location.search).toBe("?kind=proposed_rule&part=1020&q=beneficial");
    await screen.findByText("2 documents");
    const last = calls.filter((u) => u.pathname === "/api/documents").at(-1);
    expect(Object.fromEntries(last?.searchParams ?? [])).toMatchObject({ kind: "proposed_rule", part: "1020", q: "beneficial" });
  });

  it("says when nothing matches", async () => {
    api([]);
    renderRoute("/documents?q=zzz");
    expect(await screen.findByText("No documents match")).toBeInTheDocument();
    expect(screen.getByLabelText("Search id, citation or title")).toHaveValue("zzz");
  });

  it("shows an API failure as an alert with its reason", async () => {
    stubApi((url) => (url.pathname === "/api/documents" ? { status: 500, body: { error: { code: "STORE_UNAVAILABLE", message: "down" } } } : undefined));
    renderRoute("/documents");
    expect(await screen.findByRole("alert")).toHaveTextContent("down (STORE_UNAVAILABLE)");
  });
});
