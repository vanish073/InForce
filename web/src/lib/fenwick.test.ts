import { describe, expect, it } from "vitest";

import { randomInt, seeded } from "../test/random";
import { FenwickTree } from "./fenwick";

function bruteFindIndex(values: number[], offset: number): number {
  // The largest i with sum(values[0..i)) <= offset, clamped to the last index.
  let sum = 0;
  let index = 0;
  for (let i = 0; i < values.length; i++) {
    if (sum + (values[i] ?? 0) <= offset) {
      sum += values[i] ?? 0;
      index = i + 1;
    } else break;
  }
  return Math.min(index, values.length - 1);
}

describe("FenwickTree", () => {
  it("builds from a constant or a function", () => {
    expect(new FenwickTree(4, 10).total()).toBe(40);
    const tree = new FenwickTree(5, (i) => i + 1);
    expect([0, 1, 2, 3, 4, 5].map((n) => tree.prefixSum(n))).toEqual([0, 1, 3, 6, 10, 15]);
    expect(tree.get(4)).toBe(5);
  });

  it("matches a plain array under random updates, sums and searches", () => {
    for (let seed = 1; seed <= 40; seed++) {
      const random = seeded(seed);
      const size = randomInt(random, 1, 300);
      const values = Array.from({ length: size }, () => randomInt(random, 0, 80));
      const tree = new FenwickTree(size, (i) => values[i] ?? 0);
      for (let step = 0; step < 400; step++) {
        const index = randomInt(random, 0, size - 1);
        const value = random() < 0.1 ? 0 : randomInt(random, 1, 200);
        const delta = tree.set(index, value);
        expect(delta).toBe(value - (values[index] ?? 0));
        values[index] = value;
        const count = randomInt(random, 0, size);
        expect(tree.prefixSum(count)).toBe(values.slice(0, count).reduce((a, b) => a + b, 0));
        const total = values.reduce((a, b) => a + b, 0);
        const offset = randomInt(random, 0, total + 50);
        expect(tree.findIndex(offset)).toBe(bruteFindIndex(values, offset));
      }
    }
  });

  it("finds the row covering an offset at exact boundaries", () => {
    const tree = new FenwickTree(3, 10); // rows cover [0,10) [10,20) [20,30)
    expect([0, 9.99, 10, 19, 20, 29, 30, 1000].map((o) => tree.findIndex(o))).toEqual([0, 0, 1, 1, 2, 2, 2, 2]);
  });

  it("skips zero-height rows", () => {
    const tree = new FenwickTree(4, (i) => (i === 1 ? 0 : 10));
    expect(tree.findIndex(10)).toBe(2);
  });

  it("handles an empty tree", () => {
    const tree = new FenwickTree(0);
    expect(tree.total()).toBe(0);
    expect(tree.findIndex(100)).toBe(0);
  });

  it("rejects bad input", () => {
    expect(() => new FenwickTree(-1)).toThrow(RangeError);
    expect(() => new FenwickTree(2, -1)).toThrow(RangeError);
    const tree = new FenwickTree(2, 1);
    expect(() => tree.set(2, 1)).toThrow(RangeError);
    expect(() => tree.set(0, Number.NaN)).toThrow(RangeError);
    expect(() => tree.prefixSum(3)).toThrow(RangeError);
    expect(() => tree.get(-1)).toThrow(RangeError);
  });
});
