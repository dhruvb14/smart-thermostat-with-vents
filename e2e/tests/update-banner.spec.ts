// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Page } from "@playwright/test";
import { test, expect } from "./fixtures";

/**
 * "Update available" banner and the Settings Version card (Issue #828).
 *
 * The E2E stack is a `version: CI` build, so the backend's update check answers
 * `not_applicable` and never reaches GitHub; the banner therefore never shows in
 * any other spec's goldens. To capture it, these tests rewrite the check's
 * response in the browser (the backend is untouched), the same way
 * thermostat-sections.spec.ts shows a warning chip. Captures are full-page so
 * the banner is reviewed in place above the page it sits on.
 */

const UPDATE = {
  current_version: "0.45.0",
  channel: "stable",
  latest_version: "0.46.0",
  update_available: true,
  checked_at: "2025-06-04T14:00:00+00:00",
  status: "ok",
  dismissed_version: null,
  dismissed: false,
};

async function fakeUpdate(page: Page): Promise<void> {
  await page.route("**/api/system/update-check**", async (route) => {
    if (route.request().method() === "POST") {
      // Dismiss: answer as the backend would, without storing anything.
      return route.fulfill({
        json: { ...UPDATE, dismissed: true, dismissed_version: "0.46.0" },
      });
    }
    return route.fulfill({ json: UPDATE });
  });
}

async function settle(page: Page): Promise<void> {
  await page.waitForSelector(".loading", {
    state: "detached",
    timeout: 15_000,
  });
  await page.waitForLoadState("networkidle");
}

test("update banner on the dashboard", async ({ page }) => {
  await fakeUpdate(page);
  await page.goto("/");
  await settle(page);
  await expect(page.getByTestId("update-banner")).toBeVisible();
  await expect(page).toHaveScreenshot("update-banner-dashboard.png", {
    fullPage: true,
  });
});

test("settings version card with an update available", async ({ page }) => {
  await fakeUpdate(page);
  await page.goto("/settings");
  await settle(page);
  await expect(page.getByTestId("version-summary")).toHaveText(
    "Plenum 0.46.0 is available. Update it from the add-on's page in Home Assistant.",
  );
  await expect(page).toHaveScreenshot("settings-update-available.png", {
    fullPage: true,
  });
});

test("dismissing the banner hides it", async ({ page }) => {
  await fakeUpdate(page);
  await page.goto("/");
  await settle(page);
  const banner = page.getByTestId("update-banner");
  // Later loads report the dismissal, as the backend would.
  await page.unroute("**/api/system/update-check**");
  await page.route("**/api/system/update-check**", (route) =>
    route.fulfill({
      json: { ...UPDATE, dismissed: true, dismissed_version: "0.46.0" },
    }),
  );
  await banner.getByRole("button", { name: "Dismiss" }).click();
  await expect(banner).toHaveCount(0);
});
