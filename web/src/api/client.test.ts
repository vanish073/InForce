import { describe, expect, it, vi } from "vitest";

import { ApiError, documentPath, getJson } from "./client";

describe("getJson", () => {
  it("builds the query string, skipping empty values", async () => {
    const fetchMock = vi.fn<(url: string) => Promise<Response>>(() => Promise.resolve(new Response("{}", { status: 200 })));
    vi.stubGlobal("fetch", fetchMock);
    await getJson("/documents", { q: "1010", kind: undefined, part: "", limit: 50 });
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/documents?q=1010&limit=50");
  });

  it("turns an error body into an ApiError with its code", async () => {
    vi.stubGlobal("fetch", () =>
      Promise.resolve(new Response(JSON.stringify({ error: { code: "DOCUMENT_NOT_FOUND", message: "no document" } }), { status: 404 })),
    );
    const error = await getJson("/documents/x").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 404, code: "DOCUMENT_NOT_FOUND", message: "no document" });
  });

  it("reports a response without an error body by its status", async () => {
    vi.stubGlobal("fetch", () => Promise.resolve(new Response("<html>", { status: 502, statusText: "Bad Gateway" })));
    await expect(getJson("/health")).rejects.toMatchObject({ code: "HTTP_502" });
  });

  it("reports an unreachable API as NETWORK_ERROR", async () => {
    vi.stubGlobal("fetch", () => Promise.reject(new TypeError("Failed to fetch")));
    await expect(getJson("/health")).rejects.toMatchObject({ status: 0, code: "NETWORK_ERROR" });
  });
});

describe("documentPath", () => {
  it("keeps the slashes of a document id and encodes the rest", () => {
    expect(documentPath("ecfr:31/1010.230@2016-12-23")).toBe("ecfr%3A31/1010.230%402016-12-23");
    expect(documentPath("fr:2025-05199")).toBe("fr%3A2025-05199");
  });
});
