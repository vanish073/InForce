import type { ClausePage, Counts, Document, DocumentList, ErrorBody } from "./schema";

/** An error from the API (its `code`), or a network failure (`NETWORK_ERROR`). */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

type Params = Record<string, string | number | undefined>;

function isErrorBody(value: unknown): value is ErrorBody {
  if (typeof value !== "object" || value === null || !("error" in value)) return false;
  const { error } = value;
  return typeof error === "object" && error !== null && "code" in error && "message" in error;
}

export async function getJson<T>(path: string, params: Params = {}, signal?: AbortSignal): Promise<T> {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") query.set(key, String(value));
  }
  const url = `/api${path}${query.size > 0 ? `?${query.toString()}` : ""}`;
  let response: Response;
  try {
    response = await fetch(url, { headers: { Accept: "application/json" }, ...(signal ? { signal } : {}) });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError(0, "NETWORK_ERROR", "The API could not be reached.");
  }
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    if (isErrorBody(body)) throw new ApiError(response.status, body.error.code, body.error.message);
    throw new ApiError(response.status, `HTTP_${response.status}`, response.statusText || "Request failed");
  }
  return body as T;
}

/** A document id in a URL path. Ids contain "/" and ":", which the API's routes accept as is. */
export function documentPath(id: string): string {
  return id.split("/").map(encodeURIComponent).join("/");
}

export interface DocumentQuery {
  q?: string;
  source_kind?: string;
  kind?: string;
  part?: string;
  lineage_id?: string;
}

export const CLAUSE_PAGE_SIZE = 200;

export const api = {
  documents: (query: DocumentQuery, after?: string, signal?: AbortSignal) =>
    getJson<DocumentList>("/documents", { ...query, after, limit: 50 }, signal),
  document: (id: string, signal?: AbortSignal) => getJson<Document>(`/documents/${documentPath(id)}`, {}, signal),
  clausePage: (id: string, page: number, signal?: AbortSignal) =>
    getJson<ClausePage>(
      `/documents/${documentPath(id)}/clauses`,
      { offset: page * CLAUSE_PAGE_SIZE, limit: CLAUSE_PAGE_SIZE },
      signal,
    ),
  /** The window that starts at the clause with this path: its first item is that clause. */
  clauseAtPath: (id: string, path: string, signal?: AbortSignal) =>
    getJson<ClausePage>(`/documents/${documentPath(id)}/clauses`, { path, limit: 1 }, signal),
  stats: (signal?: AbortSignal) => getJson<Counts>("/stats", {}, signal),
};
