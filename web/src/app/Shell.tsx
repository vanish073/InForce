import { Link, NavLink, Outlet } from "react-router";

import styles from "./Shell.module.css";

export function Shell() {
  return (
    <div className={styles.shell}>
      <a className={styles.skip} href="#main">Skip to content</a>
      <header className={styles.bar}>
        <Link to="/" className={styles.brand}>InForce</Link>
        <nav className={styles.nav} aria-label="Main">
          <NavLink to="/documents">Documents</NavLink>
        </nav>
      </header>
      <main id="main" className={styles.main} tabIndex={-1}>
        <Outlet />
      </main>
    </div>
  );
}
