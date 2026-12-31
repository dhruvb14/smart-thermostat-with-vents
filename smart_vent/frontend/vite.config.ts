// SPDX-License-Identifier: AGPL-3.0-or-later
/// <reference types="vitest" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  base: "./",
  server: {
    proxy: {
      "/api": "http://localhost:8099",
      "/ws": { target: "ws://localhost:8099", ws: true },
    },
  },
  build: {
    outDir: "dist",
    sourcemap: false,
  },
  test: {
    globals: true,
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    // The browser zone is deliberately NOT the house zone the time-zone tests
    // use (America/New_York), and not UTC like the CI runners, so a call that
    // quietly formats in the browser's zone fails loudly instead of passing by
    // coincidence (Issue #729).
    env: { TZ: "Asia/Tokyo" },
    coverage: {
      provider: "v8",
      reporter: ["text", "json", "html"],
      // Every source file counts, including ones no test imports: without
      // `include`, Vitest reports only the files a test happened to load, so an
      // untested module (main.tsx was one) never entered the denominator.
      include: ["src/**/*.{ts,tsx}"],
      exclude: ["src/**/*.test.{ts,tsx}", "src/test/**", "src/vite-env.d.ts"],
      // 100% on every metric, no tolerance (Issue #821). A new uncovered line,
      // branch or function fails the run. Close the gap with a test that
      // asserts behaviour, or remove the code if it cannot run; never add an
      // ignore comment (tests/test_coverage_gates.py fails on one).
      thresholds: {
        lines: 100,
        functions: 100,
        branches: 100,
        statements: 100,
      },
    },
  },
});
