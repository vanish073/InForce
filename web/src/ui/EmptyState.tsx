import type { ReactNode } from "react";

import styles from "./EmptyState.module.css";

export interface EmptyStateProps {
  title: string;
  description?: ReactNode;
  action?: ReactNode;
  role?: "status" | "alert";
}

/** What a view shows when it has nothing to show, and why. */
export function EmptyState({ title, description, action, role = "status" }: EmptyStateProps) {
  return (
    <div className={styles.empty} role={role}>
      <p className={styles.title}>{title}</p>
      {description !== undefined && <p className={styles.description}>{description}</p>}
      {action}
    </div>
  );
}
