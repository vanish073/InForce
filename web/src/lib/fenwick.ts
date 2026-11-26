/**
 * A Fenwick (binary indexed) tree over non-negative numbers: row heights for the virtual list.
 *
 * Point updates, prefix sums and the offset → index search are all O(log n), so measuring a row
 * that turns out taller than its estimate never costs a pass over the list.
 */
export class FenwickTree {
  readonly size: number;
  private readonly tree: Float64Array; // 1-based partial sums
  private readonly values: Float64Array;
  private readonly topStep: number; // highest power of two <= size

  constructor(size: number, initial: number | ((index: number) => number) = 0) {
    if (!Number.isInteger(size) || size < 0) throw new RangeError(`invalid size ${size}`);
    this.size = size;
    this.tree = new Float64Array(size + 1);
    this.values = new Float64Array(size);
    for (let i = 0; i < size; i++) {
      const value = typeof initial === "number" ? initial : initial(i);
      checkValue(value);
      this.values[i] = value;
      this.tree[i + 1] = value;
    }
    for (let i = 1; i <= size; i++) {
      const parent = i + (i & -i); // O(n) build: push each partial sum to its parent once
      if (parent <= size) this.tree[parent] = (this.tree[parent] ?? 0) + (this.tree[i] ?? 0);
    }
    let step = 1;
    while (step * 2 <= size) step *= 2;
    this.topStep = size === 0 ? 0 : step;
  }

  get(index: number): number {
    this.checkIndex(index);
    return this.values[index] ?? 0;
  }

  /** Set the value at `index`; returns the change (new - old). */
  set(index: number, value: number): number {
    this.checkIndex(index);
    checkValue(value);
    const delta = value - (this.values[index] ?? 0);
    if (delta !== 0) {
      this.values[index] = value;
      for (let i = index + 1; i <= this.size; i += i & -i) this.tree[i] = (this.tree[i] ?? 0) + delta;
    }
    return delta;
  }

  /** Sum of the first `count` values (indices 0 .. count-1). */
  prefixSum(count: number): number {
    if (!Number.isInteger(count) || count < 0 || count > this.size) {
      throw new RangeError(`count ${count} outside 0..${this.size}`);
    }
    let sum = 0;
    for (let i = count; i > 0; i -= i & -i) sum += this.tree[i] ?? 0;
    return sum;
  }

  total(): number {
    return this.prefixSum(this.size);
  }

  /**
   * The index of the item that covers `offset`: the largest i with prefixSum(i) <= offset,
   * clamped to the last item. Zero-size items are skipped. Returns 0 for an empty tree.
   */
  findIndex(offset: number): number {
    if (this.size === 0) return 0;
    let position = 0;
    let remaining = offset;
    for (let step = this.topStep; step > 0; step >>= 1) {
      const next = position + step;
      const partial = this.tree[next];
      if (next <= this.size && partial !== undefined && partial <= remaining) {
        position = next;
        remaining -= partial;
      }
    }
    return Math.min(position, this.size - 1);
  }

  private checkIndex(index: number): void {
    if (!Number.isInteger(index) || index < 0 || index >= this.size) {
      throw new RangeError(`index ${index} outside 0..${this.size - 1}`);
    }
  }
}

function checkValue(value: number): void {
  if (!Number.isFinite(value) || value < 0) throw new RangeError(`invalid value ${value}`);
}
