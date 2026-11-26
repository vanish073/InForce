import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { clause } from "../../test/data";
import { ClauseRow } from "./ClauseRow";

describe("ClauseRow", () => {
  it("shows the marker and the text, with the heading set apart but kept in the text", () => {
    const { container } = render(
      <ClauseRow clause={clause(1, { heading: "In general", text: "In general. Covered institutions shall…" })} highlighted={false} />,
    );
    expect(screen.getByText("(a)")).toBeInTheDocument();
    expect(screen.getByText("In general").tagName).toBe("SPAN");
    expect(container.querySelector("[data-path='p1']")).toHaveTextContent("In general. Covered institutions shall…");
  });

  it("labels clauses that are not paragraphs, and partial ones", () => {
    render(<ClauseRow clause={clause(2, { kind: "note", attrs: { elided: true }, text: "Note text" })} highlighted={false} />);
    expect(screen.getByText("Note")).toBeInTheDocument();
    expect(screen.getByText("Partial")).toBeInTheDocument();
  });

  it("renders a table's rows", () => {
    render(
      <ClauseRow
        clause={clause(3, { kind: "table", text: "Table 1", attrs: { rows: [["Citation", "Penalty"], ["31 U.S.C. 5321", "$1,000"]] } })}
        highlighted={false}
      />,
    );
    expect(screen.getByRole("table")).toHaveTextContent("31 U.S.C. 5321$1,000");
  });

  it("marks the highlighted clause as the current location", () => {
    const { container } = render(<ClauseRow clause={clause(1)} highlighted />);
    expect(container.querySelector("[aria-current='location']")).not.toBeNull();
  });

  it("shows a placeholder while the clause loads", () => {
    render(<ClauseRow clause={undefined} highlighted={false} />);
    expect(screen.getByText("Loading clause")).toBeInTheDocument();
  });
});
