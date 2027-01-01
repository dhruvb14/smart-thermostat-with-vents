// SPDX-License-Identifier: AGPL-3.0-or-later
import { test, expect } from "./fixtures";

// The "Configure sensors & vents" page (sensors, the per-vent control-method
// table, presence sensors) had no golden before #458 — it is where the vent
// table's mobile card layout renders, so it needs visual coverage.
test("room configure — sensors & vents page", async ({ page }) => {
  await page.goto("/rooms");
  await page.waitForSelector(".loading", { state: "detached", timeout: 15_000 });
  await page.waitForLoadState("networkidle");

  // Living Room: the one room whose fixture state no other spec mutates
  // (schedule-flow resets the other rooms), so the golden stays stable
  // across the update → verify passes.
  await page
    .locator(".card")
    .filter({ hasText: "Living Room" })
    .first()
    .getByRole("button", { name: /Configure sensors & vents/ })
    .click();

  const configure = page.getByTestId("room-configure");
  await configure.waitFor({ state: "visible" });
  await page.waitForLoadState("networkidle");

  // Same tall-viewport pattern as room-settings.spec.ts: paint the whole page
  // in one pass so the sticky nav isn't spliced into fullPage stitching.
  const vp = page.viewportSize();
  if (vp) await page.setViewportSize({ width: vp.width, height: 4000 });

  await expect(configure).toHaveScreenshot("room-configure.png");
});


// The leaky-vent warning (#806) needs two weeks of cycle history the E2E stack
// never builds, so rewrite the room's GET in the browser to report a leaking
// room (the backend is untouched). Both cycle types leak, so the goldens cover
// the "rose … above" and the "fell … below" wording. Full-page goldens, so the
// cards are seen in place on the room's page, then the "I fixed it" restart,
// whose POST is answered in the browser too (a fixed restart time, and no
// restart row left behind to leak into the other specs' goldens).
const LEAKS = {
  window_days: 14,
  min_events: 5,
  min_rate: 0.25,
  deadband_f: 2,
  counting_since: null,
  modes: [
    { mode: "heating", closed_cycles: 18, leak_cycles: 7, max_past_target_f: 4.5, warning: true },
    { mode: "cooling", closed_cycles: 12, leak_cycles: 5, max_past_target_f: 3.6, warning: true },
  ],
};

const RESTARTED = {
  ...LEAKS,
  // Wed 2025-06-04 10:00 EDT, the pinned E2E instant.
  counting_since: "2025-06-04T14:00:00+00:00",
  modes: [
    { mode: "heating", closed_cycles: 3, leak_cycles: 0, max_past_target_f: null, warning: false },
    { mode: "cooling", closed_cycles: 1, leak_cycles: 0, max_past_target_f: null, warning: false },
  ],
};

test("room configure — leaky-vent warning and restart", async ({ page }) => {
  let restarts = 0;
  await page.route("**/api/rooms/*/vent-leaks/reset", async (route) => {
    restarts += 1;
    const room_id = route.request().url().split("/api/rooms/")[1].split("/")[0];
    await route.fulfill({ json: { room_id, ...RESTARTED } });
  });
  await page.route("**/api/rooms/*/vent-leaks", async (route) => {
    const room_id = route.request().url().split("/api/rooms/")[1].split("/")[0];
    await route.fulfill({ json: { room_id, ...LEAKS } });
  });
  await page.goto("/rooms");
  await page.waitForSelector(".loading", { state: "detached", timeout: 15_000 });
  await page.waitForLoadState("networkidle");
  await page
    .locator(".card")
    .filter({ hasText: "Living Room" })
    .first()
    .getByRole("button", { name: /Configure sensors & vents/ })
    .click();

  const configure = page.getByTestId("room-configure");
  await expect(page.getByTestId("vent-leak-heating")).toContainText("rose more than");
  await expect(page.getByTestId("vent-leak-cooling")).toContainText("fell more than");
  await page.waitForLoadState("networkidle");
  const vp = page.viewportSize();
  if (vp) await page.setViewportSize({ width: vp.width, height: 4000 });
  await expect(configure).toHaveScreenshot("room-configure-vent-leak.png");

  await page
    .getByTestId("vent-leak-heating")
    .getByRole("button", { name: "I fixed it, start counting again" })
    .click();
  await page.getByRole("button", { name: "Restart count" }).click();
  const note = page.getByTestId("vent-leak-restarted");
  await expect(note).toContainText("Leak count restarted");
  await expect(page.getByTestId("vent-leak-heating")).toHaveCount(0);
  expect(restarts).toBe(1);
  await expect(configure).toHaveScreenshot("room-configure-vent-leak-restarted.png");
});
