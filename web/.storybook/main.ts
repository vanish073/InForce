import type { StorybookConfig } from "@storybook/react-vite/node";

// The component library (web/src/ui), documented and checked for accessibility (DESIGN §16.2).
const config: StorybookConfig = {
  stories: ["../src/**/*.stories.@(ts|tsx)"],
  addons: ["@storybook/addon-a11y"],
  framework: { name: "@storybook/react-vite", options: {} },
  core: { disableTelemetry: true },
};

export default config;
