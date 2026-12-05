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

// Scrolling to the end of a day loads the next page, then the day before, with
// no click (an IntersectionObserver on the list's tail button). The seeded
// demo week is short, so the whole pinned strip (2025-06-01 → 06-07) loads by
// scrolling alone; each day gets its own header.
async function scrollToOldestDay(page: import("@playwright/test").Page) {
  const oldest = page.getByRole("heading", { name: "Sunday, Jun 1" });
  await expect
    .poll(
      async () => {
        await page.evaluate(() =>
          window.scrollTo(0, document.body.scrollHeight),
        );
        return oldest.isVisible();
      },
      { timeout: 20_000 },
    )
    .toBe(true);
  // The oldest heading can appear while its rows are still loading; the
  // spinner it shows is shorter than the loaded section, so the page grows
  // after the last scroll. Wait for every section to settle, then land on the
  // true bottom once more so both screenshot passes capture the same frame.
  await expect(page.locator(".log-day .loading")).toHaveCount(0);
  await page.waitForLoadState("networkidle");
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
}

test("logs events infinite scroll into older days", async ({ page }) => {
  await page.goto("/logs");
  await page
    .getByRole("heading", { name: "Today · Saturday, Jun 7" })
    .waitFor();
  await scrollToOldestDay(page);

  // Every pinned day loaded, newest first, and nothing needed a click.
  await expect(
    page.getByRole("heading", { name: "Yesterday · Friday, Jun 6" }),
  ).toHaveCount(1);
  await expect(
    page.getByRole("heading", { name: "Wednesday, Jun 4" }),
  ).toHaveCount(1);
  await expect(page.locator(".log-day-header h2")).toHaveCount(7);
  // The oldest day offers nothing further back.
  await expect(page.getByRole("button", { name: /^Continue to/ })).toHaveCount(
    0,
  );
  await expect(
    page.getByText("Retention purge completed").first(),
  ).toBeVisible();

  await expect(page).toHaveScreenshot("logs-events-oldest-day.png", {
    maxDiffPixels: 800,
  });
});

test("logs events day header stays pinned while scrolling", async ({
  page,
}) => {
  await page.goto("/logs");
  await page
    .getByRole("heading", { name: "Today · Saturday, Jun 7" })
    .waitFor();
  await scrollToOldestDay(page);

  // Back to the top, then down into the middle of the Jun 7 rows: the day
  // header sits under the nav instead of scrolling away with the list.
  await page.evaluate(() => window.scrollTo(0, 0));
  const header = page.locator(".log-day-header").first();
  const top = await header.evaluate(
    (el) => el.getBoundingClientRect().top + window.scrollY,
  );
  await page.evaluate((y) => window.scrollTo(0, y + 240), top);
  // Pinned at the CSS offset (top: 56px), and not hidden under the nav.
  await expect
    .poll(() =>
      header.evaluate((el) => Math.round(el.getBoundingClientRect().top)),
    )
    .toBe(56);
  const navBottom = await page
    .locator(".nav")
    .evaluate((el) => el.getBoundingClientRect().bottom);
  expect(navBottom).toBeLessThanOrEqual(56.5);

  await expect(page).toHaveScreenshot("logs-events-pinned-header.png", {
    maxDiffPixels: 800,
  });
});

test("logs events filter sheet", async ({ page }) => {
  await page.goto("/logs");
  await page
    .getByRole("heading", { name: "Today · Saturday, Jun 7" })
    .waitFor();
  await page.waitForLoadState("networkidle");

  // The sheet lists every filter value with its count on the selected day
  // (a bottom sheet on the mobile project).
  await page.getByRole("button", { name: /^Filters/ }).click();
  const sheet = page.getByRole("dialog", { name: "Filter events" });
  await expect(sheet).toBeVisible();
  await expect(sheet.getByRole("button", { name: /^Info \d/ })).toBeVisible();

  await expect(page).toHaveScreenshot("logs-events-filter-sheet.png", {
    maxDiffPixels: 800,
  });

  // Picking a level narrows the day and shows a removable chip.
  await sheet.getByRole("button", { name: /^Warning \d/ }).click();
  await sheet.getByRole("button", { name: "Done" }).click();
  await expect(
    page.getByRole("button", { name: "Remove filter Level: Warning" }),
  ).toBeVisible();
  await expect(page.locator(".event-entry.level-info")).toHaveCount(0);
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
