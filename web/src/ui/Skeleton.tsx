import styles from "./Skeleton.module.css";

/** A placeholder bar for content that is still loading. Hidden from assistive technology. */
export function Skeleton({ width = "100%", height = "1em" }: { width?: string; height?: string }) {
  return <span className={styles.skeleton} style={{ width, height }} aria-hidden="true" />;
}
