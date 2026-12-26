import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// In dev, the Vite server proxies the JSON API to the loopback FastAPI
// backend. The production build is served by `roleradar serve` from the same
// origin, so the app always uses relative API paths.
const apiTarget = process.env.ROLERADAR_API_TARGET ?? "http://127.0.0.1:8000";
const apiProxy = Object.fromEntries(
  // M07A: /review mutations are proxied too. NO changeOrigin: the backend
  // review guard requires the browser Origin to equal http://<Host> exactly,
  // so the proxy forwards the browser's own loopback pair (e.g. Host
  // "localhost:5173" + Origin "http://localhost:5173") unchanged instead of
  // rewriting Host to the API target, which would 403 every dev-proxy mutation.
  // M09B: add /ready for dev proxy
  // M07B (task 12): proxy both new application roots — /applications
  // (entry context, list, detail, status, delete) and /career-profile —
  // with the same Host/Origin semantics as the existing entries.
  [
    "/jobs",
    "/review",
    "/catalog",
    "/ingestion-runs",
    "/health",
    "/ready",
    "/live",
    "/sources",
    "/docs",
    "/openapi.json",
    "/applications",
    "/career-profile",
  ].map((p) => [p, { target: apiTarget }]),
);

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: apiProxy,
  },
  build: {
    rolldownOptions: { output: { hashCharacters: "hex" } },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: "./src/test/setup.ts",
  },
});
