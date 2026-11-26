import { FenwickTree } from "./fenwick";

/** Rows [start, end) to render. */
export interface Range {
  start: number;
  end: number;
}

export type Align = "start" | "center" | "end" | "auto";

/**
 * Layout of a virtual list with variable row heights, free of the DOM so it can be tested exactly.
 *
 * Every row starts at its estimated height; a measurement replaces the estimate. Offsets are
 * prefix sums in a Fenwick tree, and the first visible row is found by searching the tree.
 */
export class VirtualModel {
  readonly count: number;
  readonly estimate: number;
  private readonly sizes: FenwickTree;
  private readonly isMeasured: Uint8Array;

  constructor(count: number, estimate: number) {
    if (!(estimate > 0)) throw new RangeError(`estimate must be positive, got ${estimate}`);
    this.count = count;
    this.estimate = estimate;
    this.sizes = new FenwickTree(count, estimate);
    this.isMeasured = new Uint8Array(count);
  }

  get totalSize(): number {
    return this.sizes.total();
  }

  sizeOf(index: number): number {
    return this.sizes.get(index);
  }

  offsetOf(index: number): number {
    return this.sizes.prefixSum(index);
  }

  measured(index: number): boolean {
    return this.isMeasured[index] === 1;
  }

  /** Record a measured height; returns how much the row changed. */
  setSize(index: number, size: number): number {
    this.isMeasured[index] = 1;
    return this.sizes.set(index, size);
  }

  /** The rows that intersect [scrollTop, scrollTop + viewport), plus `overscan` on each side. */
  range(scrollTop: number, viewport: number, overscan: number): Range {
    if (this.count === 0) return { start: 0, end: 0 };
    const top = Math.max(0, scrollTop);
    const first = this.sizes.findIndex(top);
    const last = this.sizes.findIndex(top + Math.max(viewport, 0) - 0.5);
    return {
      start: Math.max(0, first - overscan),
      end: Math.min(this.count, Math.max(last, first) + 1 + overscan),
    };
  }

  /** The scroll position that shows row `index` as `align` asks, within the scrollable range. */
  scrollOffsetFor(index: number, align: Align, viewport: number, scrollTop: number): number {
    const start = this.offsetOf(index);
    const size = this.sizeOf(index);
    let target: number;
    switch (align) {
      case "start":
        target = start;
        break;
      case "end":
        target = start + size - viewport;
        break;
      case "center":
        target = start + size / 2 - viewport / 2;
        break;
      case "auto":
        if (start >= scrollTop && start + size <= scrollTop + viewport) target = scrollTop;
        else if (start < scrollTop || size > viewport) target = start;
        else target = start + size - viewport;
        break;
    }
    return Math.min(Math.max(0, target), Math.max(0, this.totalSize - viewport));
  }

  /**
   * Record a batch of measurements, and return whether any height changed and the scroll shift
   * that keeps the content in view still (scroll anchoring).
   *
   * A row that started above the viewport top (`scrollTop`) moves everything the reader sees by
   * its change, so the shift is the total change of those rows. "Above" is decided on the layout
   * as it was before the batch: deciding it row by row on a layout already moved by earlier rows
   * of the same batch would miss rows (or, when rows shrink, add rows that are in view).
   */
  measureBatch(sizes: readonly (readonly [index: number, size: number])[], scrollTop: number): { changed: boolean; shift: number } {
    const above = sizes.map(([index]) => this.offsetOf(index) < scrollTop);
    let changed = false;
    let shift = 0;
    sizes.forEach(([index, size], i) => {
      const delta = this.setSize(index, size);
      if (delta !== 0) {
        changed = true;
        if (above[i]) shift += delta;
      }
    });
    return { changed, shift };
  }
}
