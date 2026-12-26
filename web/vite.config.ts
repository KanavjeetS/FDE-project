import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Vitest reads its own config from vitest.config.ts so its bundled Vite does not clash with this one.
// The browser only ever talks to /api on its own origin; Vite forwards it to the webapi (task 6.11).
const webapiPort = process.env.WEBAPI_PORT ?? "8090";
const proxy = {
  "/api": { target: `http://127.0.0.1:${webapiPort}`, changeOrigin: false },
};

export default defineConfig({
  plugins: [react()],
  server: { host: "127.0.0.1", port: 5173, strictPort: true, proxy },
  preview: { host: "127.0.0.1", port: 4173, strictPort: true, proxy },
});
