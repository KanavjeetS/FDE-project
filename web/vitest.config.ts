import { defineConfig } from "vitest/config";

// No React plugin here: esbuild reads "jsx": "react-jsx" from tsconfig.app.json, which is enough for tests.
export default defineConfig({
  test: {
    environment: "jsdom",
    globals: true,
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
