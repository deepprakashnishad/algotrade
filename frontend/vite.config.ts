import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const backend = "http://127.0.0.1:8765";

export default defineConfig({
  plugins: [react()],
  server: { host: "127.0.0.1", proxy: { "/api": backend, "/reports": backend } },
  // Served by algotrade/dashboard.py. Nothing is inlined, so its strict CSP holds.
  build: { outDir: "../algotrade/web", emptyOutDir: true, assetsInlineLimit: 0, modulePreload: { polyfill: false } },
  test: { environment: "jsdom", setupFiles: "src/test/setup.ts" },
});
