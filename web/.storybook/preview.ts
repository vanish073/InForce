import "../src/styles/global.css";

import type { Preview } from "@storybook/react-vite";

const preview: Preview = {
  parameters: {
    // axe violations fail the story's accessibility check instead of only being listed.
    a11y: { test: "error" },
    layout: "padded",
  },
};

export default preview;
