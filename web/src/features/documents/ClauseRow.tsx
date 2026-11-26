import { type CSSProperties, memo } from "react";

import type { Clause } from "../../api/schema";
import { Chip, Skeleton } from "../../ui";
import styles from "./ClauseRow.module.css";
import { CLAUSE_KIND_LABELS } from "./labels";

const MAX_INDENT = 12;
const STRUCTURAL = new Set(["preamble", "supplementary", "regtext", "part", "subpart", "chapter", "heading", "section"]);

function isTable(rows: unknown): rows is string[][] {
  return Array.isArray(rows) && rows.every((row) => Array.isArray(row) && row.every((cell) => typeof cell === "string"));
}

/** The heading at the start of the text, set in italics; the text itself is unchanged. */
function Text({ clause }: { clause: Clause }) {
  const { heading, text } = clause;
  if (heading && text.startsWith(heading)) {
    return (
      <>
        <span className={styles.heading}>{heading}</span>
        {text.slice(heading.length)}
      </>
    );
  }
  return <>{text}</>;
}

export interface ClauseRowProps {
  clause: Clause | undefined;
  highlighted: boolean;
}

export const ClauseRow = memo(function ClauseRow({ clause, highlighted }: ClauseRowProps) {
  if (clause === undefined) {
    return (
      <div className={styles.placeholderRow}>
        <Skeleton width="70%" />
        <span className="visually-hidden">Loading clause</span>
      </div>
    );
  }
  const isRoot = clause.path === "";
  const kindLabel = CLAUSE_KIND_LABELS[clause.kind];
  const classes = [styles.row, highlighted ? styles.highlight : "", isRoot ? styles.root : "",
    !isRoot && STRUCTURAL.has(clause.kind) ? styles.structural : ""].filter(Boolean).join(" ");
  const rows = clause.attrs.rows;
  return (
    <div
      className={classes}
      style={{ "--depth": Math.min(clause.depth, MAX_INDENT) } as CSSProperties}
      data-path={clause.path}
      aria-current={highlighted ? "location" : undefined}
    >
      <span className={styles.marker}>{clause.marker ?? ""}</span>
      <div className={styles.body}>
        {(kindLabel !== undefined && !isRoot) || clause.attrs.elided === true ? (
          <span className={styles.chips}>
            {kindLabel !== undefined && !isRoot && <Chip>{kindLabel}</Chip>}
            {clause.attrs.elided === true && <Chip tone="warning">Partial</Chip>}
          </span>
        ) : null}
        {clause.text ? <Text clause={clause} /> : clause.kind === "elision" ? <span className={styles.empty}>* * *</span> : null}
        {clause.kind === "table" && isTable(rows) && rows.length > 0 && (
          <table className={styles.table}>
            <tbody>
              {rows.map((row, r) => (
                <tr key={r}>
                  {row.map((cell, c) => (
                    <td key={c}>{cell}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
});
