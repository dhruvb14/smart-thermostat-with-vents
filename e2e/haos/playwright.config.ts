// SPDX-License-Identifier: AGPL-3.0-or-later
import { readFileSync } from "node:fs";
import { defineConfig, devices } from "@playwright/test";

// The nightly Home Assistant OS test (#820). It drives a real HAOS VM that
// .github/workflows/haos-nightly.yml boots and prepares with
// e2e/scripts/haos.py, so it runs only there. It lives outside e2e/tests/ so
// the visual-regression legs never pick it up, and it takes no screenshots to
// compare: the add-on under test is whatever beta build main last published.
// e2e/scripts/haos.py wait-core records where Home Assistant answered: the
// VM's port 80 (new installs since 2026.8) or 8123.
const haOrigin = (
  JSON.parse(
    readFileSync(process.env.HAOS_STATE ?? "/tmp/haos/state.json", "utf8"),
  ) as {
    ha: string;
  }
).ha;

export default defineConfig({
  testDir: ".",
  outputDir: "./test-results",
  retries: 0,
  workers: 1,
  // The HTTPS steps wait for Plenum to switch its ports, and the first page
  // load through ingress on a fresh VM is slow.
  timeout: 10 * 60_000,
  expect: { timeout: 60_000 },
  reporter: [
    ["list"],
    ["html", { outputFolder: "./playwright-report", open: "never" }],
  ],
  use: {
    baseURL: haOrigin,
    // The certificate the workflow writes to /ssl is self-signed.
    ignoreHTTPSErrors: true,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    timezoneId: "UTC",
    locale: "en-US",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
