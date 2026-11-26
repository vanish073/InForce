import type { Meta, StoryObj } from "@storybook/react-vite";

import { Chip } from "./Chip";

const meta = {
  title: "ui/Chip",
  component: Chip,
  args: { children: "Section version" },
} satisfies Meta<typeof Chip>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Neutral: Story = {};
export const Accent: Story = { args: { tone: "accent", children: "Interim final rule" } };
export const Warning: Story = { args: { tone: "warning", children: "Never in force" } };
export const Danger: Story = { args: { tone: "danger", children: "3 anomalies" } };
export const Success: Story = { args: { tone: "success", children: "In force" } };
