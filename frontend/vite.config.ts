import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// In dev, the Vite server proxies the JSON API to the loopback FastAPI
// backend. The production build is served by `roleradar serve` from the same
// origin, so the app always uses relative API paths.
const apiTarget = process.env.ROLERADAR_API_TARGET ?? "http://127.0.0.1:8000";
const apiProxy = Object.fromEntries(
  // M07A: /review mutations are proxied too; changeOrigin keeps the validated
  // loopback Host on the backend (and the browser Origin passes through
  // unchanged for the same-origin check), including on the /jobs detail path.
  ["/jobs", "/review", "/catalog", "/ingestion-runs", "/health", "/docs", "/openapi.json"].map(
    (p) => [p, { target: apiTarget, changeOrigin: true }],
  ),
);

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: apiProxy,
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: "./src/test/setup.ts",
  },
});
