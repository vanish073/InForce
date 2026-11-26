import type { Meta, StoryObj } from "@storybook/react-vite";

import { Button } from "./Button";
import { EmptyState } from "./EmptyState";

const meta = {
  title: "ui/EmptyState",
  component: EmptyState,
  args: { title: "No documents match", description: "Try a different search or clear the filters." },
} satisfies Meta<typeof EmptyState>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Status: Story = {};
export const WithAction: Story = { args: { action: <Button size="sm">Clear filters</Button> } };
export const Alert: Story = {
  args: { role: "alert", title: "Documents could not be loaded", description: "The API is not reachable." },
};
