import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterEach } from "vitest";

// findBy* waits up to 5 s (default 1 s): enough for a slow machine, still quick to fail.
configure({ asyncUtilTimeout: 5000 });

afterEach(() => {
  cleanup();
});
