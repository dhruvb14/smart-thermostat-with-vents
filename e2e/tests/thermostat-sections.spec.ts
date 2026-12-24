// SPDX-License-Identifier: AGPL-3.0-or-later
import * as fs from "fs";
import * as path from "path";
import { test, expect, type Page } from "./fixtures";

/**
 * Collapsible sections on the Thermostats page (Issue #786).
 *
 * Every section starts collapsed, so the full-page `thermostats.png` golden
 * only shows headers and summaries. To keep every field under visual
 * coverage, this spec opens each section in turn and takes an element
 * screenshot of it — one golden per entry of the section manifest that the
 * page itself renders from (`smart_vent/frontend/src/thermostatSections.json`).
 * A Vitest parity test fails when the page renders a section the manifest
 * does not list, so a new section cannot ship without a golden here.
 *
 * Nothing here writes to the backend: edits are discarded, and the warning
 * state is produced by rewriting one GET response in the browser, so the
 * update → verify double pass sees identical state.
 */

interface SectionDef {
  id: string;
  title: string;
  scope: "page" | "card";
}

const SECTIONS: SectionDef[] = JSON.parse(
  fs.readFileSync(
    path.resolve(__dirname, "../../smart_vent/frontend/src/thermostatSections.json"),
    "utf8",
  ),
);

const TC_ID = "climate.downstairs_thermostat";

async function gotoThermostats(page: Page) {
  await page.goto("/thermostats");
  await page.waitForSelector(".loading", { state: "detached", timeout: 15_000 });
  await page.waitForLoadState("networkidle");
  // A section taller than the viewport (Eco, Vacation and Fan on the 3x
  // mobile projects) makes the element screenshot scroll, and the sticky
  // top nav then paints over a different strip of the section on each
  // capture, so two consecutive shots never match. Unpinning the nav is
  // invisible in every capture here: the full-page shots start at the top,
  // where a static nav sits exactly where the sticky one did.
  // The section scroll margin (which keeps a deep-linked heading clear of the
  // sticky nav) would shift the element down by that margin when Playwright
  // scrolls it into view, clipping its bottom out of the capture. With the nav
  // unpinned the margin has nothing to clear, so drop it too.
  await page.addStyleTag({
    content: ".nav { position: static !important; } .tsec { scroll-margin-top: 0 !important; }",
  });
}

/** The Downstairs card: the `.card` that holds its friendly-name input. */
const downstairsCard = (page: Page) =>
  page
    .locator(`[id="thermo-${TC_ID}-name"]`)
    .locator("xpath=ancestor::*[contains(@class,'card')][1]");

/** Every card starts collapsed to its summary row; open the Downstairs one. */
async function openDownstairs(page: Page) {
  const head = downstairsCard(page).locator(".tsec-card-head > button");
  await expect(head).toHaveAttribute("aria-expanded", "false");
  await head.click();
  await expect(head).toHaveAttribute("aria-expanded", "true");
}

for (const section of SECTIONS) {
  test(`thermostat section: ${section.title}`, async ({ page }) => {
    await gotoThermostats(page);
    if (section.scope === "card") await openDownstairs(page);
    const scope = section.scope === "page" ? page : downstairsCard(page);
    const el = scope.getByTestId(`thermo-section-${section.id}`);
    const toggle = el.locator(":scope > h3 > button");
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    await expect(el).toHaveScreenshot(`thermostat-section-${section.id}.png`);
  });
}

test("thermostats page with every section expanded", async ({ page }) => {
  await gotoThermostats(page);
  await page.getByRole("button", { name: "Expand all" }).click();
  await expect(page.getByRole("button", { name: "Collapse all" })).toBeVisible();
  await expect(page).toHaveScreenshot("thermostats-expanded.png", { fullPage: true });
});

test("thermostat card with an unsaved edit", async ({ page }) => {
  await gotoThermostats(page);
  await openDownstairs(page);
  const card = downstairsCard(page);
  const limits = card.getByTestId("thermo-section-limits");
  await limits.locator(":scope > h3 > button").click();
  const min = page.locator(`[id="thermo-${TC_ID}-min_setpoint"]`);
  const current = parseFloat(await min.inputValue());
  await min.fill(String(current + 1));

  await expect(limits.getByText("Edited")).toBeVisible();
  await expect(limits).toHaveScreenshot("thermostat-section-limits-edited.png");
  // The bar is sticky, so its place on the page depends on the scroll
  // position. Capture the bar itself rather than the page around it.
  const bar = card.getByTestId("thermo-save-bar");
  await expect(bar).toHaveScreenshot("thermostat-save-bar.png");

  // Leave nothing behind: discard instead of saving.
  await bar.getByRole("button", { name: "Discard" }).click();
  await expect(bar).toHaveCount(0);
  await expect(min).toHaveValue(String(current));
});

test("collapsed thermostat card with a warning", async ({ page }) => {
  // Show the Downstairs thermostat as if its total vent count were never
  // set, by rewriting the page's GET in the browser. The backend is untouched.
  await page.route("**/api/thermostats", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const response = await route.fetch();
    const body = (await response.json()) as Array<Record<string, unknown>>;
    await route.fulfill({
      response,
      json: body.map((tc) =>
        tc.thermostat_entity_id === TC_ID ? { ...tc, total_vents_count: null } : tc,
      ),
    });
  });
  await gotoThermostats(page);
  const card = downstairsCard(page);
  const head = card.locator(".tsec-card-head > button");
  // Cards start collapsed; the warning rides on the summary row.
  await expect(head).toHaveAttribute("aria-expanded", "false");
  await expect(head.getByText("Airflow floor not set")).toBeVisible();
  await expect(card).toHaveScreenshot("thermostat-card-collapsed-warning.png");
});

test("a deep link opens and shows its section", async ({ page }) => {
  await page.goto(`/thermostats#thermostat-${TC_ID}-eco`);
  await page.waitForSelector(".loading", { state: "detached", timeout: 15_000 });
  // Cards start collapsed, so the link has to open the card as well as the section.
  await expect(downstairsCard(page).locator(".tsec-card-head > button")).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  const eco = downstairsCard(page).getByTestId("thermo-section-eco");
  await expect(eco.locator(":scope > h3 > button")).toHaveAttribute("aria-expanded", "true");
  await expect(page.locator(`[id="thermo-${TC_ID}-eco-enabled"]`)).toBeInViewport();
});
