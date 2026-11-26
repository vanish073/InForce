import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { type SubmitEvent, useId } from "react";
import { Link, useSearchParams } from "react-router";

import type { DocumentQuery } from "../../api/client";
import { queries } from "../../api/queries";
import { Button, Chip, EmptyState, Skeleton } from "../../ui";
import styles from "./DocumentListPage.module.css";
import { KIND_LABELS, SOURCE_LABELS, kindLabel, kindTone } from "./labels";
import { describeError } from "./errors";

const FILTERS = ["q", "source_kind", "kind", "part"] as const;

function readQuery(params: URLSearchParams): DocumentQuery {
  const query: DocumentQuery = {};
  for (const key of FILTERS) {
    const value = params.get(key);
    if (value) query[key] = value;
  }
  return query;
}

export function DocumentListPage() {
  const [params, setParams] = useSearchParams();
  const query = readQuery(params);
  const stats = useQuery(queries.stats());
  const documents = useInfiniteQuery(queries.documents(query));
  const ids = { q: useId(), source: useId(), kind: useId(), part: useId() };

  function setFilter(key: (typeof FILTERS)[number], value: string): void {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next);
  }

  function onSearch(event: SubmitEvent<HTMLFormElement>): void {
    event.preventDefault();
    const value = new FormData(event.currentTarget).get("q");
    setFilter("q", typeof value === "string" ? value.trim() : "");
  }

  const items = documents.data?.pages.flatMap((page) => page.items) ?? [];
  const total = documents.data?.pages[0]?.total;
  const parts = Object.keys(stats.data?.by_part ?? {});

  return (
    <div className={styles.page}>
      <h1>Documents</h1>
      <div className={styles.filters}>
        <form role="search" onSubmit={onSearch} className={`${styles.field ?? ""} ${styles.search ?? ""}`}>
          <label htmlFor={ids.q}>Search id, citation or title</label>
          <input id={ids.q} name="q" type="search" defaultValue={query.q ?? ""} key={query.q ?? ""} placeholder="1010.380, beneficial ownership…" />
        </form>
        <div className={styles.field}>
          <label htmlFor={ids.source}>Source</label>
          <select id={ids.source} value={query.source_kind ?? ""} onChange={(e) => { setFilter("source_kind", e.target.value); }}>
            <option value="">All sources</option>
            {Object.entries(SOURCE_LABELS).map(([value, label]) => (
              <option key={value} value={value}>{label}</option>
            ))}
          </select>
        </div>
        <div className={styles.field}>
          <label htmlFor={ids.kind}>Kind</label>
          <select id={ids.kind} value={query.kind ?? ""} onChange={(e) => { setFilter("kind", e.target.value); }}>
            <option value="">All kinds</option>
            {Object.entries(KIND_LABELS).map(([value, label]) => (
              <option key={value} value={value}>{label}</option>
            ))}
          </select>
        </div>
        <div className={styles.field}>
          <label htmlFor={ids.part}>CFR part</label>
          <select id={ids.part} value={query.part ?? ""} onChange={(e) => { setFilter("part", e.target.value); }}>
            <option value="">All parts</option>
            {parts.map((part) => (
              <option key={part} value={part}>Part {part}</option>
            ))}
          </select>
        </div>
      </div>

      {documents.isPending && (
        <div aria-busy="true" aria-label="Loading documents">
          <Skeleton height="3rem" />
        </div>
      )}
      {documents.isError && (
        <EmptyState role="alert" title="Documents could not be loaded" description={describeError(documents.error)} />
      )}
      {documents.isSuccess && (
        <>
          <p className={styles.summary} aria-live="polite">
            {total === 1 ? "1 document" : `${total ?? 0} documents`}
          </p>
          {items.length === 0 ? (
            <EmptyState title="No documents match" description="Try a different search or clear the filters." />
          ) : (
            <ul className={styles.list}>
              {items.map((doc) => (
                <li key={doc.id} className={styles.item}>
                  <span className={styles.citation}>{doc.citation ?? doc.id}</span>
                  <Link className={styles.title} to={`/documents/${doc.id}`}>
                    {doc.title || doc.id}
                  </Link>
                  <span className={styles.meta}>
                    <Chip tone={kindTone(doc.kind)}>{kindLabel(doc.kind)}</Chip>
                    {doc.version_label && doc.source_kind === "ecfr_section_version" && <span>from {doc.version_label}</span>}
                    {doc.placeholder && <Chip tone="warning">Placeholder</Chip>}
                    {doc.parse_status === "no_text" && <Chip>No text</Chip>}
                    {doc.anomaly_count > 0 && (
                      <Chip tone="danger">{doc.anomaly_count === 1 ? "1 anomaly" : `${doc.anomaly_count} anomalies`}</Chip>
                    )}
                  </span>
                </li>
              ))}
            </ul>
          )}
          {documents.hasNextPage && (
            <Button className={styles.more} onClick={() => void documents.fetchNextPage()} disabled={documents.isFetchingNextPage}>
              {documents.isFetchingNextPage ? "Loading…" : "Load more"}
            </Button>
          )}
        </>
      )}
    </div>
  );
}
