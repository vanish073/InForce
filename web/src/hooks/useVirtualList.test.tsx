/* eslint-disable react-hooks/globals -- the test harness records what the hook returns on each
   render (its API and a render count); that is the point of the probe, not app code. */
import { act, render, screen } from "@testing-library/react";
import { useCallback, useRef } from "react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { type VirtualList, useVirtualList } from "./useVirtualList";

// jsdom has no layout: give the scroller a 100px viewport and a writable scrollTop, and replace
// ResizeObserver with one the test drives by hand.
const VIEWPORT = 100;
const scrollTops = new WeakMap<Element, number>();
const descriptors = {
  clientHeight: Object.getOwnPropertyDescriptor(HTMLElement.prototype, "clientHeight"),
  scrollTop: Object.getOwnPropertyDescriptor(Element.prototype, "scrollTop"),
};

class FakeResizeObserver {
  static instances: FakeResizeObserver[] = [];
  readonly observed = new Set<Element>();
  constructor(private readonly callback: ResizeObserverCallback) {
    FakeResizeObserver.instances.push(this);
  }
  observe(element: Element): void {
    this.observed.add(element);
  }
  unobserve(element: Element): void {
    this.observed.delete(element);
  }
  disconnect(): void {
    this.observed.clear();
  }
  resize(sizes: Map<Element, number>): void {
    const entries = [...sizes].map(([target, blockSize]) => ({
      target,
      borderBoxSize: [{ blockSize, inlineSize: 300 }],
    })) as unknown as ResizeObserverEntry[];
    this.callback(entries, this);
  }
}

function rowObserver(): FakeResizeObserver {
  const found = FakeResizeObserver.instances.find((o) =>
    [...o.observed].some((e) => e instanceof HTMLElement && e.dataset.index !== undefined),
  );
  if (!found) throw new Error("no row observer");
  return found;
}

beforeEach(() => {
  FakeResizeObserver.instances = [];
  globalThis.ResizeObserver = FakeResizeObserver;
  Object.defineProperty(HTMLElement.prototype, "clientHeight", {
    configurable: true,
    get(this: HTMLElement) {
      return this.dataset.testid === "scroller" ? VIEWPORT : 0;
    },
  });
  Object.defineProperty(Element.prototype, "scrollTop", {
    configurable: true,
    get(this: Element) {
      return scrollTops.get(this) ?? 0;
    },
    set(this: Element, value: number) {
      scrollTops.set(this, Math.max(0, value));
    },
  });
});

afterEach(() => {
  if (descriptors.clientHeight) Object.defineProperty(HTMLElement.prototype, "clientHeight", descriptors.clientHeight);
  if (descriptors.scrollTop) Object.defineProperty(Element.prototype, "scrollTop", descriptors.scrollTop);
});

let api: VirtualList;
let renders = 0;

function List({ count }: { count: number }) {
  const ref = useRef<HTMLDivElement>(null);
  const getScrollElement = useCallback(() => ref.current, []);
  const list = useVirtualList({ count, estimateSize: 20, overscan: 2, getScrollElement });
  api = list;
  renders += 1;
  const { items, totalSize, attachSizer, measureElement } = list;
  return (
    <div ref={ref} data-testid="scroller">
      <div ref={attachSizer} data-testid="sizer" style={{ height: totalSize }}>
        {items.map((item) => (
          <div key={item.index} data-index={item.index} data-start={item.start} ref={measureElement}>
            row {item.index}
          </div>
        ))}
      </div>
    </div>
  );
}

function renderedRows(): number[] {
  return screen.queryAllByText(/^row \d+$/).map((el) => Number(el.dataset.index));
}

function row(index: number): HTMLElement {
  return screen.getByText(`row ${index}`);
}

function scrollTo(top: number): void {
  const scroller = screen.getByTestId("scroller");
  act(() => {
    scroller.scrollTop = top;
    scroller.dispatchEvent(new Event("scroll"));
  });
}

describe("useVirtualList", () => {
  it("renders only the rows in the viewport plus overscan", () => {
    render(<List count={10_000} />);
    expect(renderedRows()).toEqual([0, 1, 2, 3, 4, 5, 6]); // 5 visible + 2 overscan
    expect(api.totalSize).toBe(200_000);
  });

  it("renders the rows at the new position after a scroll", () => {
    render(<List count={10_000} />);
    scrollTo(100_000);
    expect(renderedRows()).toEqual([4998, 4999, 5000, 5001, 5002, 5003, 5004, 5005, 5006]);
    expect(row(5000).dataset.start).toBe("100000");
  });

  it("does not re-render while the range stays the same", () => {
    render(<List count={10_000} />);
    scrollTo(100); // rows 5-9 visible: range 3..12
    const before = renders;
    const range = api.range;
    scrollTo(105); // row 10 (from 200px) now peeks in at the bottom: a new range
    expect(api.range).not.toBe(range);
    const afterChange = renders;
    scrollTo(110);
    scrollTo(119); // rows 5-10 visible throughout: same range, no render
    expect(renders).toBe(afterChange);
    expect(afterChange).toBeGreaterThan(before);
  });

  it("re-lays rows out when a measurement changes a height", () => {
    render(<List count={100} />);
    act(() => {
      rowObserver().resize(new Map([[row(1), 50]]));
    });
    expect(row(2).dataset.start).toBe("70"); // 20 + 50
    expect(api.totalSize).toBe(2030);
  });

  it("keeps the content in view still when a row above the viewport grows", () => {
    render(<List count={100} />);
    scrollTo(200); // rows 10.. visible; row 8 and 9 are overscan above the viewport
    const scroller = screen.getByTestId("scroller");
    act(() => {
      rowObserver().resize(new Map([[row(8), 60]])); // +40 above the viewport
    });
    expect(scroller.scrollTop).toBe(240);
    act(() => {
      rowObserver().resize(new Map([[row(11), 60]])); // inside the viewport: no shift
    });
    expect(scroller.scrollTop).toBe(240);
  });

  it("compensates every row above the viewport measured in one batch", () => {
    render(<List count={100} />);
    scrollTo(200); // rows 8 and 9 are rendered above the viewport (overscan)
    const scroller = screen.getByTestId("scroller");
    act(() => {
      rowObserver().resize(new Map([[row(8), 120], [row(9), 120]]));
    });
    expect(scroller.scrollTop).toBe(400); // both +100: the row at the top stays at the top
  });

  it("stays at the end when rows at the end turn out taller", () => {
    render(<List count={100} />);
    scrollTo(1900); // the very end: 2000px of rows, a 100px viewport
    const scroller = screen.getByTestId("scroller");
    act(() => {
      rowObserver().resize(new Map([[row(97), 60], [row(99), 60]])); // +40 each, in view
    });
    expect(scroller.scrollTop).toBe(1980); // the new end: 2080 - 100
    expect(screen.getByTestId("sizer").style.height).toBe("2080px");
  });

  it("scrolls to an index and corrects once the rows there are measured", () => {
    render(<List count={10_000} />);
    const scroller = screen.getByTestId("scroller");
    act(() => {
      api.scrollToIndex(5000);
    });
    expect(scroller.scrollTop).toBe(100_000);
    expect(renderedRows()).toContain(5000);
    // Rows above the target turn out taller: the target moves down, and the jump follows it.
    act(() => {
      rowObserver().resize(new Map([[row(4998), 120]]));
    });
    expect(scroller.scrollTop).toBe(100_100);
    expect(row(5000).dataset.start).toBe("100100");
  });

  it("aligns a scroll target to the end and ignores indices out of range", () => {
    render(<List count={100} />);
    const scroller = screen.getByTestId("scroller");
    act(() => {
      api.scrollToIndex(50, { align: "end" });
    });
    expect(scroller.scrollTop).toBe(920); // 50*20 + 20 - 100
    act(() => {
      api.scrollToIndex(100);
      api.scrollToIndex(-1);
    });
    expect(scroller.scrollTop).toBe(920);
  });

  it("stops observing rows that leave the range", () => {
    render(<List count={10_000} />);
    const observer = rowObserver();
    expect(observer.observed.size).toBe(7);
    scrollTo(100_000);
    expect(observer.observed.size).toBe(9);
    expect([...observer.observed].every((e) => e.isConnected)).toBe(true);
  });

  it("handles an empty list", () => {
    render(<List count={0} />);
    expect(renderedRows()).toEqual([]);
    expect(api.totalSize).toBe(0);
  });
});
