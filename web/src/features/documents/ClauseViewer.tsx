import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { type SubmitEvent, useCallback, useEffect, useId, useRef, useState } from "react";

import { ApiError, CLAUSE_PAGE_SIZE } from "../../api/client";
import { queries } from "../../api/queries";
import type { Clause, ClausePage } from "../../api/schema";
import type { Range } from "../../lib/virtualModel";
import { Button, EmptyState, Skeleton, VirtualList, type VirtualListHandle } from "../../ui";
import { ClauseRow } from "./ClauseRow";
import styles from "./ClauseViewer.module.css";
import { describeError } from "./errors";

const ESTIMATED_ROW = 48;

function pagesFor(range: Range): number[] {
  if (range.end <= range.start) return [0];
  const first = Math.floor(range.start / CLAUSE_PAGE_SIZE);
  const last = Math.floor((range.end - 1) / CLAUSE_PAGE_SIZE);
  return Array.from({ length: last - first + 1 }, (_, i) => first + i);
}

export interface ClauseViewerProps {
  docId: string;
  /** Jump to this clause path once the tree is loaded (a deep link). */
  initialPath?: string | null;
  onPathChange?: (path: string | null) => void;
}

/** A document's clause tree as one virtual list, loaded a page at a time as it scrolls. */
export function ClauseViewer({ docId, initialPath = null, onPathChange }: ClauseViewerProps) {
  const queryClient = useQueryClient();
  const listRef = useRef<VirtualListHandle>(null);
  const [range, setRange] = useState<Range>({ start: 0, end: 0 });
  const [highlight, setHighlight] = useState<number | null>(null);
  const [jumpError, setJumpError] = useState<string | null>(null);
  const inputId = useId();
  const first = useQuery(queries.clausePage(docId, 0));
  const total = first.data?.total ?? 0;

  // Fetch the pages under the rendered rows. Rows read them from this render's results (one map,
  // built once), not from the cache: a cache read hashes the query key, and doing that for every
  // row showed up in the scroll profile. A page outside the results (the list's range can be a
  // render ahead of ours) falls back to the cache.
  const pages = pagesFor(range);
  const results = useQueries({ queries: pages.map((page) => queries.clausePage(docId, page)) });
  const loaded = new Map(pages.map((page, i) => [page, results[i]?.data]));
  const clauseAt = (index: number): Clause | undefined => {
    const page = Math.floor(index / CLAUSE_PAGE_SIZE);
    const data = loaded.has(page)
      ? loaded.get(page)
      : queryClient.getQueryData<ClausePage>(queries.clausePage(docId, page).queryKey);
    return data?.items[index - page * CLAUSE_PAGE_SIZE];
  };

  const jumpTo = useCallback(
    async (path: string): Promise<void> => {
      setJumpError(null);
      try {
        const page = await queryClient.query(queries.clauseAtPath(docId, path));
        const target = page.items[0];
        if (!target) return;
        setHighlight(target.order);
        listRef.current?.scrollToIndex(target.order, { align: "start" });
        onPathChange?.(path);
      } catch (error) {
        setJumpError(error instanceof ApiError && error.code === "CLAUSE_NOT_FOUND" ? `No clause “${path}” in this document.` : describeError(error));
      }
    },
    [docId, onPathChange, queryClient],
  );

  const jumped = useRef<string | null>(null);
  useEffect(() => {
    if (first.isSuccess && initialPath !== null && jumped.current !== initialPath) {
      jumped.current = initialPath;
      void jumpTo(initialPath);
    }
  }, [first.isSuccess, initialPath, jumpTo]);

  function onJump(event: SubmitEvent<HTMLFormElement>): void {
    event.preventDefault();
    const value = new FormData(event.currentTarget).get("path");
    if (typeof value === "string" && value.trim()) void jumpTo(value.trim());
  }

  const onRangeChange = useCallback((next: Range) => {
    setRange(next);
  }, []);

  if (first.isPending) {
    return (
      <div aria-busy="true" aria-label="Loading clauses" style={{ padding: "1rem" }}>
        <Skeleton height="2rem" />
      </div>
    );
  }
  if (first.isError) {
    return <EmptyState role="alert" title="Clauses could not be loaded" description={describeError(first.error)} />;
  }
  if (total === 0) {
    return <EmptyState title="No clauses" description="This document has no text to show." />;
  }
  return (
    <div className={styles.viewer}>
      <div className={styles.toolbar}>
        <form className={styles.jump} onSubmit={onJump}>
          <label htmlFor={inputId}>
            Go to clause path
            <input id={inputId} name="path" placeholder="a/1/ii" defaultValue={initialPath ?? ""} autoComplete="off" spellCheck={false} />
          </label>
          <Button type="submit" size="sm">Go</Button>
        </form>
        <p className={styles.status} aria-live="polite">
          {jumpError ? <span className={styles.error}>{jumpError}</span> : `${total.toLocaleString("en-US")} clauses`}
        </p>
      </div>
      <VirtualList
        ref={listRef}
        className={styles.list}
        count={total}
        estimateSize={ESTIMATED_ROW}
        onRangeChange={onRangeChange}
        aria-label="Clauses"
        renderRow={(index) => <ClauseRow clause={clauseAt(index)} highlighted={highlight === index} />}
      />
    </div>
  );
}
