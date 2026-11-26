import { type ReactNode, type Ref, useCallback, useEffect, useImperativeHandle, useRef } from "react";

import { type Range } from "../lib/virtualModel";
import { type VirtualList as VirtualListApi, useVirtualList } from "../hooks/useVirtualList";
import styles from "./VirtualList.module.css";

export interface VirtualListHandle {
  scrollToIndex: VirtualListApi["scrollToIndex"];
}

export interface VirtualListProps {
  count: number;
  estimateSize: number;
  overscan?: number;
  renderRow: (index: number) => ReactNode;
  /** Called when the rendered rows change: load their data here. */
  onRangeChange?: (range: Range) => void;
  "aria-label": string;
  className?: string | undefined;
  ref?: Ref<VirtualListHandle>;
}

/**
 * A scrolling list that renders only the rows near the viewport (DESIGN §16.2). Rows may have any
 * height; each is measured once rendered. The scroller is a labelled, focusable region (so the
 * keyboard can scroll it); inside, a `list` of `listitem` rows carries each row's position
 * (`aria-posinset`, `aria-setsize`), since most rows are not in the DOM.
 */
export function VirtualList({
  count,
  estimateSize,
  overscan,
  renderRow,
  onRangeChange,
  className,
  ref,
  "aria-label": label,
}: VirtualListProps) {
  const scrollerRef = useRef<HTMLDivElement>(null);
  const getScrollElement = useCallback(() => scrollerRef.current, []);
  const { items, totalSize, range, measureElement, attachSizer, scrollToIndex } = useVirtualList({
    count,
    estimateSize,
    getScrollElement,
    ...(overscan === undefined ? {} : { overscan }),
  });

  useImperativeHandle(ref, () => ({ scrollToIndex }), [scrollToIndex]);

  const { start, end } = range;
  useEffect(() => {
    onRangeChange?.({ start, end });
  }, [onRangeChange, start, end]);

  return (
    <div
      ref={scrollerRef}
      className={[styles.scroller, className].filter(Boolean).join(" ")}
      role="region"
      aria-label={label}
      tabIndex={0}
    >
      <div ref={attachSizer} className={styles.inner} style={{ height: totalSize }} role="list">
        {items.map((item) => (
          <div
            key={item.index}
            ref={measureElement}
            data-index={item.index}
            className={styles.row}
            style={{ transform: `translateY(${item.start}px)` }}
            role="listitem"
            aria-posinset={item.index + 1}
            aria-setsize={count}
          >
            {renderRow(item.index)}
          </div>
        ))}
      </div>
    </div>
  );
}
