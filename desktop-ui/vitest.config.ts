import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    testTimeout: 20000,
    hookTimeout: 20000,
    server: {
      deps: {
        inline: ["@material/material-color-utilities"],
      },
    },
  },
});