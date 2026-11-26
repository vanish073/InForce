import { usePrefetchQuery, useQuery } from "@tanstack/react-query";
import { useCallback } from "react";
import { Link, useParams, useSearchParams } from "react-router";

import { queries } from "../../api/queries";
import type { Document } from "../../api/schema";
import { Chip, EmptyState, Skeleton } from "../../ui";
import { ClauseViewer } from "./ClauseViewer";
import styles from "./DocumentPage.module.css";
import { describeError } from "./errors";
import { kindLabel, kindTone } from "./labels";

function Facts({ doc }: { doc: Document }) {
  const facts: [string, string][] = [];
  if (doc.ecfr) {
    facts.push(["In eCFR from", doc.ecfr.version_date]);
    facts.push(["Published", doc.ecfr.issue_dates.join(", ")]);
    facts.push(["Part", doc.ecfr.subpart ? `${doc.ecfr.part}, subpart ${doc.ecfr.subpart}` : doc.ecfr.part]);
  }
  if (doc.fr) {
    if (doc.published_on) facts.push(["Published", doc.published_on]);
    facts.push(["Effective", doc.fr.effective_on ?? "not stated in the API"]);
    if (doc.fr.rin) facts.push(["RIN", doc.fr.rin.replace(/^RIN\s*/, "")]);
    if (doc.cfr_refs.length > 0) facts.push(["CFR parts", doc.cfr_refs.map((r) => r.part).join(", ")]);
  }
  return (
    <dl className={styles.facts}>
      {facts.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function NoText({ doc }: { doc: Document }) {
  if (doc.parse_status === "failed") {
    return <EmptyState role="alert" title="This text could not be parsed" description={doc.parse.error ?? undefined} />;
  }
  let reason = "The source has no text for this document.";
  if (doc.ecfr?.reserved_range) reason = "This is a range of reserved sections: eCFR holds no text for it.";
  else if (doc.ecfr?.removed) reason = `This section was removed on ${doc.ecfr.version_date}.`;
  else if (doc.fr) reason = "The Federal Register API has no full-text XML for this document.";
  return <EmptyState title="No text" description={reason} />;
}

export function DocumentPage() {
  const docId = useParams()["*"] ?? "";
  const [params, setParams] = useSearchParams();
  const clausePath = params.get("clause");
  const document = useQuery(queries.document(docId));
  // Start the first clause page and a deep link's path lookup together with the document, not
  // after it: the viewer then finds both in the cache (one round trip instead of three).
  usePrefetchQuery(queries.clausePage(docId, 0));
  useQuery({ ...queries.clauseAtPath(docId, clausePath ?? ""), enabled: clausePath !== null });
  const onPathChange = useCallback(
    (path: string | null) => {
      const next = new URLSearchParams(params);
      if (path === null) next.delete("clause");
      else next.set("clause", path);
      setParams(next, { replace: true });
    },
    [params, setParams],
  );

  if (document.isPending) {
    return (
      <div aria-busy="true" aria-label="Loading document" style={{ padding: "1rem" }}>
        <Skeleton height="2.5rem" />
      </div>
    );
  }
  if (document.isError) {
    return <EmptyState role="alert" title="Document not available" description={describeError(document.error)} action={<Link to="/documents">All documents</Link>} />;
  }
  const doc = document.data;
  const anomalies = doc.parse.anomalies;
  return (
    <article className={styles.page} aria-labelledby="document-title">
      <header className={styles.header}>
        <nav className={styles.crumbs} aria-label="Breadcrumb">
          <Link to="/documents">Documents</Link>
        </nav>
        <p className={styles.citation}>{doc.citation ?? doc.id}</p>
        <h1 id="document-title" className={styles.title}>{doc.title || doc.id}</h1>
        <div className={styles.chips}>
          <Chip tone={kindTone(doc.kind)}>{kindLabel(doc.kind)}</Chip>
          {doc.kind === "proposed_rule" && <Chip tone="warning">Never in force</Chip>}
          {doc.placeholder && <Chip tone="warning">Placeholder</Chip>}
        </div>
        <Facts doc={doc} />
        {doc.placeholder && (
          <p className={styles.notice}>
            eCFR shows a placeholder for this section on this date: the section is known but not yet in force.
          </p>
        )}
        {anomalies.length > 0 && (
          <details className={styles.anomalies}>
            <summary>{anomalies.length === 1 ? "1 parse anomaly" : `${anomalies.length} parse anomalies`} (source text kept as is)</summary>
            <ul>
              {anomalies.map((a) => (
                <li key={`${a.kind}:${a.path}:${a.block}`}>
                  <code>{a.path}</code> — {a.detail}
                </li>
              ))}
            </ul>
          </details>
        )}
      </header>
      <div className={styles.body}>
        {doc.parse_status === "parsed" ? (
          <ClauseViewer key={doc.id} docId={doc.id} initialPath={clausePath} onPathChange={onPathChange} />
        ) : (
          <NoText doc={doc} />
        )}
      </div>
    </article>
  );
}
