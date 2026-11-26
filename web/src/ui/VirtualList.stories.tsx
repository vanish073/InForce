import type { Meta, StoryObj } from "@storybook/react-vite";
import { useRef } from "react";

import { Button } from "./Button";
import { VirtualList, type VirtualListHandle } from "./VirtualList";

const WORDS = "the covered financial institution shall maintain records of each transfer".split(" ");

/** Row `index` of a synthetic list: varied depth and length, so heights vary. */
function Row({ index }: { index: number }) {
  const words = 3 + ((index * 7919) % 40);
  const text = Array.from({ length: words }, (_, i) => WORDS[(index + i) % WORDS.length]).join(" ");
  return (
    <div style={{ padding: "4px 12px", paddingLeft: 12 + (index % 4) * 20, borderBottom: "1px solid var(--color-border)" }}>
      <strong>({index + 1})</strong> {text}.
    </div>
  );
}

function Demo({ count }: { count: number }) {
  const list = useRef<VirtualListHandle>(null);
  return (
    <div style={{ display: "grid", gap: 8 }}>
      <div style={{ display: "flex", gap: 8 }}>
        <Button size="sm" onClick={() => list.current?.scrollToIndex(Math.floor(count / 2))}>Jump to the middle</Button>
        <Button size="sm" onClick={() => list.current?.scrollToIndex(count - 1, { align: "end" })}>Jump to the end</Button>
      </div>
      <VirtualList
        ref={list}
        count={count}
        estimateSize={40}
        aria-label="Synthetic rows"
        renderRow={(index) => <Row index={index} />}
        className="story-list"
      />
      <style>{".story-list { height: 420px; border: 1px solid var(--color-border); }"}</style>
    </div>
  );
}

const meta = {
  title: "ui/VirtualList",
  component: Demo,
  args: { count: 10_000 },
} satisfies Meta<typeof Demo>;

export default meta;
type Story = StoryObj<typeof meta>;

/** 10,000 rows of varying height; only the rows near the viewport are in the DOM. */
export const TenThousandRows: Story = {};
export const Empty: Story = { args: { count: 0 } };
