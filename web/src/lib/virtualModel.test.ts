import { describe, expect, it } from "vitest";

import { randomInt, seeded } from "../test/random";
import { VirtualModel } from "./virtualModel";

describe("VirtualModel", () => {
  it("lays rows out from estimates until they are measured", () => {
    const model = new VirtualModel(100, 20);
    expect(model.totalSize).toBe(2000);
    expect(model.offsetOf(10)).toBe(200);
    expect(model.measured(10)).toBe(false);
    expect(model.setSize(10, 50)).toBe(30);
    expect(model.measured(10)).toBe(true);
    expect(model.offsetOf(11)).toBe(250);
    expect(model.totalSize).toBe(2030);
  });

  it("computes the visible range with overscan", () => {
    const model = new VirtualModel(100, 20);
    expect(model.range(0, 100, 0)).toEqual({ start: 0, end: 5 }); // rows 0-4 fill 100px
    expect(model.range(10, 100, 0)).toEqual({ start: 0, end: 6 }); // row 5 peeks in
    expect(model.range(400, 100, 3)).toEqual({ start: 17, end: 28 });
    expect(model.range(5000, 100, 3)).toEqual({ start: 96, end: 100 }); // past the end: clamped
    expect(new VirtualModel(0, 20).range(0, 100, 3)).toEqual({ start: 0, end: 0 });
  });

  it("matches a brute-force range on random heights", () => {
    for (let seed = 1; seed <= 30; seed++) {
      const random = seeded(seed);
      const count = randomInt(random, 1, 500);
      const model = new VirtualModel(count, 30);
      const sizes = Array.from({ length: count }, () => 30);
      for (let i = 0; i < count; i++) {
        if (random() < 0.7) {
          sizes[i] = randomInt(random, 12, 300);
          model.setSize(i, sizes[i] ?? 0);
        }
      }
      const total = sizes.reduce((a, b) => a + b, 0);
      for (let probe = 0; probe < 50; probe++) {
        const scrollTop = randomInt(random, 0, total);
        const viewport = randomInt(random, 50, 900);
        const visible: number[] = [];
        let top = 0;
        sizes.forEach((size, index) => {
          if (top < scrollTop + viewport && top + size > scrollTop) visible.push(index);
          top += size;
        });
        const range = model.range(scrollTop, viewport, 0);
        if (visible.length > 0) {
          expect(range.start).toBe(visible[0]);
          expect(range.end).toBe((visible.at(-1) ?? 0) + 1);
        }
      }
    }
  });

  it("aligns scroll targets and clamps them to the scrollable range", () => {
    const model = new VirtualModel(100, 20); // 2000px, viewport 200 → max scrollTop 1800
    expect(model.scrollOffsetFor(50, "start", 200, 0)).toBe(1000);
    expect(model.scrollOffsetFor(50, "end", 200, 0)).toBe(820);
    expect(model.scrollOffsetFor(50, "center", 200, 0)).toBe(910);
    expect(model.scrollOffsetFor(99, "start", 200, 0)).toBe(1800);
    expect(model.scrollOffsetFor(0, "end", 200, 500)).toBe(0);
    // auto: leave a fully visible row alone, otherwise scroll the least
    expect(model.scrollOffsetFor(12, "auto", 200, 200)).toBe(200);
    expect(model.scrollOffsetFor(5, "auto", 200, 200)).toBe(100);
    expect(model.scrollOffsetFor(30, "auto", 200, 200)).toBe(420);
  });

  it("anchors on rows that started above the viewport, judged before the batch", () => {
    const model = new VirtualModel(100, 20); // viewport top at 200: rows 0-9 are above it
    // Rows 8 and 9 (at 160 and 180) both grow by 100. Judged one at a time on the moving layout,
    // row 9 would already sit at 280 after row 8 grew, and its growth would be missed.
    expect(model.measureBatch([[8, 120], [9, 120]], 200)).toEqual({ changed: true, shift: 200 });
    expect(model.offsetOf(10)).toBe(400);
  });

  it("does not anchor on rows in view, in any order, and shrinking counts too", () => {
    const model = new VirtualModel(100, 20);
    // Row 10 starts at the top edge (in view) and shrinks; row 12 is in view too. Neither shifts,
    // even though row 12 would look "above" on a layout where row 10 had already shrunk.
    expect(model.measureBatch([[12, 20], [10, 0]], 200)).toEqual({ changed: true, shift: 0 });
    // Order does not matter: row 4 above shrinks by 15, row 30 in view grows.
    expect(model.measureBatch([[30, 90], [4, 5]], 200)).toEqual({ changed: true, shift: -15 });
    expect(model.measureBatch([[4, 5]], 200)).toEqual({ changed: false, shift: 0 });
  });

  it("rejects a non-positive estimate", () => {
    expect(() => new VirtualModel(10, 0)).toThrow(RangeError);
  });
});
