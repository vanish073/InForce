import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";

import { type DocumentQuery, api } from "./client";

export const queries = {
  stats: () => queryOptions({ queryKey: ["stats"], queryFn: ({ signal }) => api.stats(signal), staleTime: 5 * 60_000 }),
  documents: (query: DocumentQuery) =>
    infiniteQueryOptions({
      queryKey: ["documents", query],
      queryFn: ({ pageParam, signal }) => api.documents(query, pageParam, signal),
      initialPageParam: undefined as string | undefined,
      getNextPageParam: (last) => last.next_after ?? undefined,
    }),
  document: (id: string) =>
    queryOptions({ queryKey: ["document", id], queryFn: ({ signal }) => api.document(id, signal) }),
  /** The clause window that starts at `path` (its first item is the clause). */
  clauseAtPath: (id: string, path: string) =>
    queryOptions({
      queryKey: ["clauseAtPath", id, path],
      queryFn: ({ signal }) => api.clauseAtPath(id, path, signal),
      staleTime: Infinity,
    }),
  clausePage: (id: string, page: number) =>
    queryOptions({
      queryKey: ["clauses", id, page],
      queryFn: ({ signal }) => api.clausePage(id, page, signal),
      staleTime: Infinity, // a document's clauses never change once loaded
    }),
};
