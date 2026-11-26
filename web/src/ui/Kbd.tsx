import styles from "./Kbd.module.css";

/** A keyboard key, as in "press <Kbd>/</Kbd> to search". */
export function Kbd({ children }: { children: string }) {
  return <kbd className={styles.kbd}>{children}</kbd>;
}
