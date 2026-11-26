import type { Meta, StoryObj } from "@storybook/react-vite";

import { Kbd } from "./Kbd";

const meta = {
  title: "ui/Kbd",
  component: Kbd,
  args: { children: "j" },
} satisfies Meta<typeof Kbd>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Key: Story = {};
export const InASentence: Story = {
  render: () => (
    <p>
      Press <Kbd>j</Kbd> and <Kbd>k</Kbd> to move, <Kbd>a</Kbd> to approve.
    </p>
  ),
};
