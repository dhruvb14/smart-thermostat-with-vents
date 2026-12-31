// SPDX-License-Identifier: AGPL-3.0-or-later
import { defineConfig, devices } from "@playwright/test";

// The nightly Home Assistant OS test (#820). It drives a real HAOS VM that
// .github/workflows/haos-nightly.yml boots and prepares with
// e2e/scripts/haos.py, so it runs only there. It lives outside e2e/tests/ so
// the visual-regression legs never pick it up, and it takes no screenshots to
// compare: the add-on under test is whatever beta build main last published.
export default defineConfig({
  testDir: ".",
  outputDir: "./test-results",
  retries: 0,
  workers: 1,
  // The HTTPS steps wait for Plenum to switch its ports, and the first page
  // load through ingress on a fresh VM is slow.
  timeout: 10 * 60_000,
  expect: { timeout: 60_000 },
  reporter: [["list"], ["html", { outputFolder: "./playwright-report", open: "never" }]],
  use: {
    baseURL: "http://127.0.0.1:8123",
    // The certificate the workflow writes to /ssl is self-signed.
    ignoreHTTPSErrors: true,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    timezoneId: "UTC",
    locale: "en-US",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
