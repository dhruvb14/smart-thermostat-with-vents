// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Page } from "@playwright/test";
import { test, expect } from "./fixtures";
import {
  ADAPTIVE_ROOM,
  ADAPTIVE_THERMOSTAT,
  UNIT,
  displayDelta,
  roomAdaptiveOn,
  thermostatAdaptiveOn,
} from "./adaptive-fixtures";

/**
 * Adaptive vent control (Issue #808): the room's switch and its read-only
 * "Thresholds in use" table, the line saying why idle drift is still the
 * default (Issue #838), the large-offset warning, and the thermostat's master
 * switch turned on.
 *
 * The E2E stack never learns anything (it would take a week of cycles), and
 * both switches are off by default, so every state here comes from GET
 * responses rewritten in the browser (adaptive-fixtures.ts). Nothing is saved,
 * so the backend ends each test as it started and the update → verify double
 * pass sees identical state. `thermostat-section-adaptive.png`
 * (thermostat-sections.spec.ts) already covers the section with the switch
 * off, and `room-settings.png` the room form with it off.
 *
 * The goldens are full-page, so the new controls are reviewed in place among
 * the settings around them.
 */

/**
 * Grow the viewport to the page's full height before a full-page capture, so
 * the page paints in one pass with the nav at the top (the same reason
 * room-settings.spec.ts grows its viewport). Width and DPI stay per project.
 */
async function growToContent(page: Page) {
  const vp = page.viewportSize();
  if (!vp) return;
  const height = await page.evaluate(() => document.documentElement.scrollHeight);
  await page.setViewportSize({ width: vp.width, height: Math.max(vp.height, height) });
}

async function openRoomSettings(page: Page, opts: { idleReason?: boolean } = {}) {
  await thermostatAdaptiveOn(page);
  await roomAdaptiveOn(page, opts);
  await page.goto("/rooms");
  await page.waitForSelector(".loading", { state: "detached", timeout: 15_000 });
  await page.waitForLoadState("networkidle");
  await page
    .locator(".card")
    .filter({ hasText: ADAPTIVE_ROOM })
    .first()
    .getByRole("button", { name: "Settings", exact: true })
    .click();
  const settings = page.getByTestId("room-settings");
  await settings.waitFor({ state: "visible" });
  await expect(settings.getByTestId("adaptive-thresholds")).toBeVisible();
  await page.waitForLoadState("networkidle");
  return settings;
}

test("room settings — adaptive vent control on", async ({ page }) => {
  const settings = await openRoomSettings(page);

  // The thermostat's switch is on, so the room's is usable, and it is on.
  const roomSwitch = page.locator("#room-adaptive-enabled");
  await expect(roomSwitch).toBeEnabled();
  await expect(roomSwitch).toBeChecked();

  // Heating is still learning; cooling is adaptive with the learned numbers.
  const table = settings.getByTestId("adaptive-thresholds");
  await expect(table.getByLabel("Status (heating)")).toHaveText("Learning: 4/7 days, 6/10 cycles");
  await expect(table.getByLabel("Status (cooling)")).toHaveText("Adaptive");
  await expect(table.getByLabel("Closes vent early by (now) (cooling)")).toHaveText(
    `${displayDelta(2.4)} (cap ${displayDelta(3)})`,
  );
  await expect(table.getByLabel("Carry-over after close (cooling)")).toHaveText(displayDelta(0.6));
  await expect(table.getByLabel("Carry-over after close (heating)")).toHaveText("—");
  // Cooling is adaptive, so pre-cool is decided by adaptive vent control now.
  await expect(settings.getByTestId("room-ambient-adaptive-note")).toHaveText(
    "Adaptive vent control decides this for cooling now.",
  );
  await expect(settings.getByTestId("room-offset-warning")).toHaveCount(0);

  await growToContent(page);
  await expect(page).toHaveScreenshot("room-settings-adaptive.png", { fullPage: true });
});

test("room settings — adaptive room whose idle drift is still the default", async ({ page }) => {
  // Issue #838: the line under the table says why idle drift is not learned.
  const settings = await openRoomSettings(page, { idleReason: true });
  const table = settings.getByTestId("adaptive-thresholds");
  await expect(table.getByTestId("adaptive-idle-reason")).toHaveText(
    "Idle drift (cooling) is still the default: the longest quiet stretch between cycles so " +
      "far is 14 min, and 20 min is needed. Fan circulation counts as quiet; a cycle, its fan " +
      "purge and the 20 min after either do not.",
  );
  await growToContent(page);
  await expect(page).toHaveScreenshot("room-settings-adaptive-idle-reason.png", {
    fullPage: true,
  });
});

test("room settings — adaptive room with a large temperature offset", async ({ page }) => {
  const settings = await openRoomSettings(page);
  const offset = page.locator("#room-temp-offset");
  const before = await offset.inputValue();
  // Over the 2°F warning threshold in either unit: 3°F, or 1.5°C (2.7°F).
  await offset.fill(UNIT === "C" ? "1.5" : "3");
  await expect(settings.getByTestId("room-offset-warning")).toHaveText(
    "This offset is large. Offsets are for correcting a sensor that reads wrong, not for " +
      "making a room stop early; adaptive vent control handles drift.",
  );

  await growToContent(page);
  await expect(page).toHaveScreenshot("room-settings-adaptive-offset-warning.png", {
    fullPage: true,
  });

  // Leave nothing behind: put the value back and leave without saving.
  await offset.fill(before);
  await expect(settings.getByTestId("room-offset-warning")).toHaveCount(0);
  await settings.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(settings).toHaveCount(0);
});

test("thermostats — adaptive vent control section with the switch on", async ({ page }) => {
  await thermostatAdaptiveOn(page);
  await page.goto("/thermostats");
  await page.waitForSelector(".loading", { state: "detached", timeout: 15_000 });
  await page.waitForLoadState("networkidle");

  const card = page
    .locator(`[id="thermo-${ADAPTIVE_THERMOSTAT}-name"]`)
    .locator("xpath=ancestor::*[contains(@class,'card')][1]");
  const head = card.locator(".tsec-card-head > button");
  await head.click();
  await expect(head).toHaveAttribute("aria-expanded", "true");
  const section = card.getByTestId("thermo-section-adaptive");
  const toggle = section.locator(":scope > h3 > button");
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");

  await expect(page.locator(`[id="thermo-${ADAPTIVE_THERMOSTAT}-adaptive"]`)).toBeChecked();
  const cap = UNIT === "C" ? "1.7°C (3°F)" : "3°F (1.7°C)";
  await expect(section).toContainText(`Never closes a vent more than ${cap} before target.`);
  // Shown as loaded, not as an unsaved edit.
  await expect(card.getByTestId("thermo-save-bar")).toHaveCount(0);

  await growToContent(page);
  await expect(page).toHaveScreenshot("thermostats-adaptive-on.png", { fullPage: true });
});
