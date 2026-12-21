import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The browser only talks to this server, which forwards /api/* to the agent's API
// (published on 127.0.0.1:8086), so the console and the API share one origin.

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    // No CORS from this server: a page on another origin must not get a preflight
    // approved here for the decision header (ADR 0017).
    cors: false,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8086",
        // Keep the browser's Host header, so the agent's own Host check still applies.
        changeOrigin: false,
        rewrite: (path) => path.replace(/^\/api/, ""),
      },
    },
    // The evals page bundles the eval reports; allow that folder and nothing else
    // outside the console.
    fs: { allow: [".", "../evals/reports"] },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test-setup.ts"],
    restoreMocks: true,
    unstubGlobals: true,
  },
});
