import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { Button, Chip, EmptyState, Kbd, Skeleton } from ".";

describe("ui", () => {
  it("Button is a plain button by default and fires clicks", async () => {
    const onClick = vi.fn();
    render(<Button onClick={onClick}>Load more</Button>);
    const button = screen.getByRole("button", { name: "Load more" });
    expect(button).toHaveAttribute("type", "button"); // never submits a form by accident
    await userEvent.click(button);
    expect(onClick).toHaveBeenCalledOnce();
  });

  it("a disabled Button ignores clicks", async () => {
    const onClick = vi.fn();
    render(<Button disabled onClick={onClick}>Go</Button>);
    await userEvent.click(screen.getByRole("button", { name: "Go" }));
    expect(onClick).not.toHaveBeenCalled();
  });

  it("Chip says its meaning in text", () => {
    render(<Chip tone="warning">Never in force</Chip>);
    expect(screen.getByText("Never in force")).toBeInTheDocument();
  });

  it("EmptyState is a status by default and an alert for errors", () => {
    const { rerender } = render(<EmptyState title="No documents match" description="Try again." />);
    expect(screen.getByRole("status")).toHaveTextContent("No documents matchTry again.");
    rerender(<EmptyState role="alert" title="Failed" />);
    expect(screen.getByRole("alert")).toHaveTextContent("Failed");
  });

  it("Kbd and Skeleton", () => {
    const { container } = render(
      <>
        <Kbd>/</Kbd>
        <Skeleton width="50%" />
      </>,
    );
    expect(container.querySelector("kbd")).toHaveTextContent("/");
    expect(container.querySelector("[aria-hidden=true]")).toHaveStyle({ width: "50%" });
  });
});
