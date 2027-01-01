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
// room (the backend is untouched) and capture just the warning cards. Both
// cycle types at once, so the two goldens cover the "rose … above" and the
// "fell … below" wording.
test("room configure — leaky-vent warning", async ({ page }) => {
  await page.route("**/api/rooms/*/vent-leaks", async (route) => {
    const response = await route.fetch();
    const body = (await response.json()) as Record<string, unknown>;
    await route.fulfill({
      response,
      json: {
        ...body,
        deadband_f: 2,
        modes: [
          {
            mode: "heating",
            closed_cycles: 18,
            leak_cycles: 7,
            max_past_target_f: 4.5,
            warning: true,
          },
          {
            mode: "cooling",
            closed_cycles: 12,
            leak_cycles: 5,
            max_past_target_f: 3.6,
            warning: true,
          },
        ],
      },
    });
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

  const heating = page.getByTestId("vent-leak-heating");
  const cooling = page.getByTestId("vent-leak-cooling");
  await expect(heating).toContainText("rose more than");
  await expect(cooling).toContainText("fell more than");
  await expect(heating).toHaveScreenshot("room-vent-leak-heating.png");
  await expect(cooling).toHaveScreenshot("room-vent-leak-cooling.png");
});
