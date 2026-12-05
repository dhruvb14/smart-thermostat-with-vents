// SPDX-License-Identifier: AGPL-3.0-or-later
import { test, expect } from "./fixtures";

// Both Logs tabs render REAL seeded data in these goldens (the Metrics-page
// pattern, Issue #442): under CI the day strip is pinned to the seeded demo
// week (2025-06-01 → 2025-06-07, see frontend/src/ci.tsx CI_LOGS_DAYS and
// backend/demo_seed.py) with its last day selected, the Events feed starts
// paused so websocket pushes from the live engine cannot append mid-run, and
// live cycles/events (dated "now") fall outside the pinned days — they cannot
// perturb a pixel.
//
// Each golden also expands one row so the detail rendering is covered:
// an event's details JSON in the feed, and a full cycle detail (rooms with
// requested → 🌿 eco-relaxed targets, outside temp, setpoint history) on the
// Cycles tab.

test("logs events day view", async ({ page }) => {
  await page.goto("/logs");
  await page.waitForSelector(".loading", {
    state: "detached",
    timeout: 15_000,
  });
  await page.waitForLoadState("networkidle");

  // Expand one seeded event so the golden covers the details-JSON rendering.
  // "Bedroom" is the first (alphabetical) room of the second fixture
  // thermostat — the message is unique in the seeded feed.
  await page.getByText(/Eco Mode relaxed Bedroom/).click();
  await expect(page.locator(".event-details")).toBeVisible();

  // Viewport-only (no fullPage): a busy day is far taller than any viewport,
  // and fullPage would splice the sticky nav and day header into every slice.
  // The per-spec maxDiffPixels matches the rest of this file (mobile 3× DPI
  // sub-pixel jitter, same rationale as metrics.spec.ts).
  await expect(page).toHaveScreenshot("logs.png", { maxDiffPixels: 800 });
});

test("logs cycles tab with expanded cycle", async ({ page }) => {
  await page.goto("/logs");
  await page.waitForSelector(".loading", {
    state: "detached",
    timeout: 15_000,
  });
  await page.getByRole("button", { name: "Cycles", exact: true }).click();
  await page.waitForSelector(".log-cycle-head", { timeout: 15_000 });

  // Expand the newest seeded cycle — an Eco-relaxed cooling cycle (the demo
  // week's last day is the hottest) — and wait for its detail fetch: the
  // summary cards (setpoint, outside temp), the rooms table with the
  // requested → 🌿 relaxed target, and the setpoint history.
  await page.locator(".log-cycle-head").first().click();
  await expect(page.getByText("Outside temp")).toBeVisible();
  await expect(page.getByText(/Setpoint history/)).toBeVisible();
  await page.waitForLoadState("networkidle");

  await expect(page).toHaveScreenshot("logs-history.png", {
    maxDiffPixels: 800,
  });
});

test("logs cycle temp-sample chart modal", async ({ page }) => {
  await page.goto("/logs");
  await page.waitForSelector(".loading", {
    state: "detached",
    timeout: 15_000,
  });
  await page.getByRole("button", { name: "Cycles", exact: true }).click();
  await page.waitForSelector(".log-cycle-head", { timeout: 15_000 });

  // Expand the newest seeded cycle, then open the per-room temperature chart
  // ("View chart") — a modal that had no golden before #458. The seeded
  // demo cycles carry deterministic temp samples (backend/demo_seed.py), so
  // the SVG polylines render identically on every pass.
  await page.locator(".log-cycle-head").first().click();
  await expect(page.getByText("Outside temp")).toBeVisible();
  await page.getByRole("button", { name: "View chart" }).first().click();
  await expect(page.locator(".modal svg polyline").first()).toBeVisible({
    timeout: 15_000,
  });
  await page.waitForLoadState("networkidle");

  await expect(page).toHaveScreenshot("logs-cycle-chart.png", {
    maxDiffPixels: 800,
  });
});

test("logs clear-confirm modal", async ({ page }) => {
  await page.goto("/logs");
  await page.waitForSelector(".loading", {
    state: "detached",
    timeout: 15_000,
  });
  await page.waitForLoadState("networkidle");

  // Open the destructive-action confirmation modal (golden added with #458).
  // Cancel afterwards — confirming would wipe the seeded feed for other specs.
  await page.getByRole("button", { name: "Clear logs" }).click();
  await expect(page.getByText("Clear all event logs?")).toBeVisible();

  await expect(page).toHaveScreenshot("logs-clear-confirm.png", {
    maxDiffPixels: 800,
  });

  await page.getByRole("button", { name: "Cancel" }).click();
});

test("logs retention settings tab", async ({ page }) => {
  await page.goto("/logs");
  await page.waitForSelector(".loading", {
    state: "detached",
    timeout: 15_000,
  });

  // The Retention tab is a static settings form; it had no golden before #458.
  await page.getByRole("button", { name: "Retention" }).click();
  // exact: true, and the exact string matters twice over: the card's intro
  // paragraph begins "Log retention controls what you can browse", so a loose
  // or case-insensitive match hits the paragraph and would keep passing even
  // if the heading disappeared.
  await expect(page.getByText("Data Retention", { exact: true })).toBeVisible();
  await page.waitForLoadState("networkidle");

  // This form outgrew a single viewport when metrics retention was added
  // (#617): at 720px the golden cut off mid-sentence in the metrics hint and
  // lost the Save button entirely, so the control the change exists to add was
  // only half covered — and the button was not covered at all.
  //
  // fullPage: true is the wrong fix. It stitches the capture in viewport-height
  // slices and scrolls between them, so the position:sticky <nav> re-renders at
  // every slice boundary — splicing the "Plenum" bar into the middle of the
  // page on high-DPI mobile. That instability is why rooms.spec.ts and
  // room-settings.spec.ts both refuse fullPage.
  //
  // Same remedy as room-settings.spec.ts instead: grow the viewport so the
  // whole form paints in ONE pass with no scrolling, then capture the page
  // container element. Width and DPI stay per-project, so each project's layout
  // (and its text wrapping, which is what makes the form taller on mobile) is
  // unchanged; the element capture is exactly content-height, so the taller
  // viewport adds no blank strip to the golden.
  const vp = page.viewportSize();
  if (vp) await page.setViewportSize({ width: vp.width, height: 2400 });

  // The page element rather than the card: this is the only golden in the suite
  // that shows the Retention tab selected, and that tab-bar state is worth
  // keeping in the image.
  await expect(page.getByTestId("logs-page")).toHaveScreenshot(
    "logs-retention.png",
  );
});
