import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Vitest reads its own config from vitest.config.ts so its bundled Vite does not clash with this one.
export default defineConfig({
  plugins: [react()],
  server: { port: 5173, strictPort: true },
});
