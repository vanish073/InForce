import { startTransition, useCallback, useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState } from "react";

import { type Align, type Range, VirtualModel } from "../lib/virtualModel";

export interface VirtualItem {
  index: number;
  start: number;
  size: number;
}

export interface UseVirtualListOptions {
  count: number;
  /** Height used for a row until it has been measured, in pixels. */
  estimateSize: number;
  /** Rows rendered beyond each edge of the viewport. */
  overscan?: number;
  getScrollElement: () => HTMLElement | null;
}

export interface VirtualList {
  items: VirtualItem[];
  totalSize: number;
  range: Range;
  /** Ref callback for each rendered row; the row needs `data-index`. */
  measureElement: (element: HTMLElement | null) => (() => void) | undefined;
  /** Ref callback for the element whose height is the list's total height. */
  attachSizer: (element: HTMLElement | null) => void;
  scrollToIndex: (index: number, options?: { align?: Align }) => void;
}

interface PendingScroll {
  index: number;
  align: Align;
  attempts: number;
}

const MAX_SCROLL_ATTEMPTS = 10;

function sameRange(a: Range, b: Range): boolean {
  return a.start === b.start && a.end === b.end;
}

/**
 * A virtual list with variable row heights (DESIGN §16.2).
 *
 * * Heights are measured with one `ResizeObserver`; offsets live in a Fenwick tree
 *   (`VirtualModel`), so a measurement and the first-visible-row search are O(log n).
 * * Scrolling re-renders only when the set of rendered rows changes: rows are absolutely
 *   positioned, so moving within the current range costs no React work. A range change renders
 *   as a transition (time-sliced), so it cannot produce a long task.
 * * Scroll anchoring: when a row above the viewport changes height, the scroll position moves by
 *   the same amount, so the text being read stays put; a reader scrolled to the very end stays at
 *   the end. Native anchoring is turned off on the scroll element (`overflow-anchor: none`) so
 *   the two cannot fight.
 * * `scrollToIndex` jumps using the estimates, then corrects as the rows around the target are
 *   measured, until the target row is measured and in place.
 */
export function useVirtualList({
  count,
  estimateSize,
  overscan = 6,
  getScrollElement,
}: UseVirtualListOptions): VirtualList {
  const model = useMemo(() => new VirtualModel(count, estimateSize), [count, estimateSize]);
  const [range, setRange] = useState<Range>({ start: 0, end: 0 });
  // The committed range, read on every scroll event: setState is called only when it changes,
  // because even a no-op functional update makes React re-run the component.
  const rangeRef = useRef<Range>(range);
  const [, bumpLayout] = useReducer((n: number) => n + 1, 0);
  const viewportRef = useRef(0);
  const sizerElementRef = useRef<HTMLElement | null>(null);
  const pendingRef = useRef<PendingScroll | null>(null);

  const updateRange = useCallback(() => {
    const element = getScrollElement();
    if (!element) return;
    const next = model.range(element.scrollTop, viewportRef.current, overscan);
    if (sameRange(rangeRef.current, next)) return;
    rangeRef.current = next;
    // A transition: React renders the new rows in slices and yields to the browser between them,
    // so mounting a fresh window of rows never blocks a frame. Rows are absolutely positioned
    // and overscan renders ahead, so a render that lands a frame later leaves no gap in view.
    startTransition(() => {
      setRange(next);
    });
  }, [getScrollElement, model, overscan]);

  const settlePendingScroll = useCallback((): boolean => {
    const pending = pendingRef.current;
    const element = getScrollElement();
    if (!pending || !element) return false;
    if (pending.index >= model.count) {
      pendingRef.current = null;
      return false;
    }
    const target = model.scrollOffsetFor(pending.index, pending.align, viewportRef.current, element.scrollTop);
    const moved = Math.abs(element.scrollTop - target) > 1;
    if (moved) element.scrollTop = target;
    pending.attempts += 1;
    if ((!moved && model.measured(pending.index)) || pending.attempts >= MAX_SCROLL_ATTEMPTS) {
      pendingRef.current = null;
    }
    return moved;
  }, [getScrollElement, model]);

  // Row measurements. The handler is kept in a ref (updated after each render), so the one
  // ResizeObserver, created when the first row mounts, always calls the current handler.
  const handleResize = useCallback(
    (entries: ResizeObserverEntry[]) => {
      const element = getScrollElement();
      const sizes: [number, number][] = [];
      for (const entry of entries) {
        const target = entry.target as HTMLElement;
        const index = Number(target.dataset.index);
        if (!Number.isInteger(index) || index < 0 || index >= model.count) continue;
        sizes.push([index, entry.borderBoxSize[0]?.blockSize ?? target.getBoundingClientRect().height]);
      }
      const scrollTop = element?.scrollTop ?? 0;
      const viewport = viewportRef.current;
      const atEnd = model.totalSize > viewport && scrollTop + viewport >= model.totalSize - 1;
      const { changed, shift } = model.measureBatch(sizes, scrollTop);
      if (!changed) return;
      // Resize the scroll content now, before moving the scroll position: React renders the new
      // height only later, and until then the browser would clamp scrollTop to the old height.
      const sizer = sizerElementRef.current;
      if (sizer) sizer.style.height = `${model.totalSize}px`;
      if (element && pendingRef.current === null) {
        // A reader at the end stays at the end; otherwise the content in view stays still.
        if (atEnd) element.scrollTop = Math.max(0, model.totalSize - viewport);
        else if (shift !== 0) element.scrollTop = scrollTop + shift;
      }
      settlePendingScroll();
      updateRange();
      bumpLayout();
    },
    [getScrollElement, model, settlePendingScroll, updateRange],
  );
  const handleResizeRef = useRef(handleResize);
  useLayoutEffect(() => {
    handleResizeRef.current = handleResize;
  }, [handleResize]);
  const observerRef = useRef<{ model: VirtualModel; observer: ResizeObserver } | null>(null);
  useEffect(
    () => () => {
      observerRef.current?.observer.disconnect();
      observerRef.current = null;
    },
    [],
  );

  // Viewport size and scroll position.
  useLayoutEffect(() => {
    const element = getScrollElement();
    if (!element) return;
    element.style.overflowAnchor = "none";
    viewportRef.current = element.clientHeight;
    updateRange();
    const onScroll = (): void => {
      updateRange();
    };
    element.addEventListener("scroll", onScroll, { passive: true });
    let viewportObserver: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      viewportObserver = new ResizeObserver(() => {
        viewportRef.current = element.clientHeight;
        updateRange();
      });
      viewportObserver.observe(element);
    }
    return () => {
      element.removeEventListener("scroll", onScroll);
      viewportObserver?.disconnect();
    };
  }, [getScrollElement, updateRange]);

  // After each render, keep correcting a pending scrollToIndex.
  useLayoutEffect(() => {
    if (settlePendingScroll()) updateRange();
  });

  // A new model (another document) gets a new observer: the ref callback changes identity, so
  // React re-attaches every row and each is measured again against the new model.
  const measureElement = useCallback(
    (element: HTMLElement | null): (() => void) | undefined => {
      if (!element || typeof ResizeObserver === "undefined") return undefined;
      let current = observerRef.current;
      if (current?.model !== model) {
        current?.observer.disconnect();
        current = {
          model,
          observer: new ResizeObserver((entries) => {
            handleResizeRef.current(entries);
          }),
        };
        observerRef.current = current;
      }
      const { observer } = current;
      observer.observe(element);
      return () => {
        observer.unobserve(element);
      };
    },
    [model],
  );

  const scrollToIndex = useCallback(
    (index: number, options?: { align?: Align }) => {
      if (!Number.isInteger(index) || index < 0 || index >= model.count) return;
      pendingRef.current = { index, align: options?.align ?? "start", attempts: 0 };
      settlePendingScroll();
      updateRange();
    },
    [model, settlePendingScroll, updateRange],
  );

  // A measurement re-renders through bumpLayout; positions are read fresh on every render.
  const items: VirtualItem[] = [];
  for (let index = range.start; index < Math.min(range.end, model.count); index++) {
    items.push({ index, start: model.offsetOf(index), size: model.sizeOf(index) });
  }

  const attachSizer = useCallback((element: HTMLElement | null) => {
    sizerElementRef.current = element;
  }, []);

  return { items, totalSize: model.totalSize, range, measureElement, attachSizer, scrollToIndex };
}
