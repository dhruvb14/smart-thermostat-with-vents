// SPDX-License-Identifier: AGPL-3.0-or-later
import { test, expect, settleForCapture, markDocument, expectSameDocument } from "./fixtures";

/**
 * A non-temperature sensor on a room's temperature list, after an upgrade
 * (Issue #782).
 *
 * Before #782 a room accepted any `sensor.*` entity, so an install can carry a
 * humidity sensor on a room's Temperature Sensors list. After the upgrade the
 * engine leaves it out of the room average and an app-wide banner, which has
 * no Dismiss button, names the room and the sensor until the operator removes
 * it. This spec builds that upgraded state, captures the banner and the room
 * views that flag the sensor, then removes it through the UI the way an
 * operator does and checks the banner goes away in the same document.
 *
 * The upgraded state cannot be made through the app any more: the add-sensor
 * route and its picker refuse a humidity sensor. The test stack alone sets
 * PLENUM_E2E_FIXTURES=1 (docker-compose.test.yml), which unlocks
 * POST /api/dev/seed-unchecked-sensor, a dev-mode route that stores the row
 * without the check, exactly as the old route did. The entity itself is a
 * real HA template sensor in the fixture (sensor.kitchen_humidity, 44 %).
 *
 * Determinism on the shared stack: the banner shows on every route, so a row
 * left behind would sit in every other spec's full-page goldens. beforeAll and
 * afterAll remove it, so every project and the update→verify double pass start
 * from the clean state. Kitchen is the idle room no other spec captures with
 * its sensors open.
 */

const API = `${process.env.PLENUM_URL ?? "http://localhost:8099"}/api`;
const ROOM = "Kitchen";
const HUMIDITY = "sensor.kitchen_humidity";

async function kitchenId(): Promise<string> {
  const rooms = (await (await fetch(`${API}/rooms`)).json()) as Array<{
    id: string;
    name: string;
  }>;
  const room = rooms.find((r) => r.name === ROOM);
  if (!room) throw new Error(`no ${ROOM} room in the fixture`);
  return room.id;
}

async function removeHumiditySensor(): Promise<void> {
  const id = await kitchenId();
  // 200 whether or not the row is there.
  const res = await fetch(`${API}/rooms/${id}/sensors/${HUMIDITY}`, { method: "DELETE" });
  if (!res.ok) throw new Error(`remove ${HUMIDITY} → ${res.status}`);
}

async function seedPreUpgradeRow(): Promise<void> {
  const res = await fetch(`${API}/dev/seed-unchecked-sensor`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ room_id: await kitchenId(), entity_id: HUMIDITY }),
  });
  if (res.status !== 201) throw new Error(`seed-unchecked-sensor → ${res.status}`);
}

test.describe.serial("Misconfigured room sensor banner (#782)", () => {
  test.beforeAll(removeHumiditySensor);
  test.afterAll(removeHumiditySensor);

  test("after an upgrade the banner names the sensor, and removing it clears the banner", async ({
    page,
  }) => {
    // The new add-sensor route refuses it, which is why the seed exists.
    const refused = await fetch(`${API}/rooms/${await kitchenId()}/sensors`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ entity_id: HUMIDITY }),
    });
    expect(refused.status).toBe(400);
    expect((await refused.json()).error).toBe(
      `${HUMIDITY} is not a temperature sensor: it measures humidity in %. ` +
        "Pick a sensor that reports °F or °C."
    );

    await seedPreUpgradeRow();

    await page.goto("/");
    await page.waitForSelector(".loading", { state: "detached", timeout: 15_000 });
    await page.waitForLoadState("networkidle");

    const banner = page.getByTestId("misconfigured-sensors-banner");
    await expect(banner).toBeVisible();
    await expect(banner).toContainText("A room sensor is not measuring temperature");
    await expect(banner).toContainText(`${ROOM}: ${HUMIDITY} (measures humidity in %)`);
    await expect(banner.getByRole("link", { name: "Why this changed" })).toHaveAttribute(
      "href",
      /\/issues\/782$/
    );
    // Not dismissable: the banner has no button at all.
    await expect(banner.getByRole("button")).toHaveCount(0);

    await settleForCapture(page);
    await expect(banner).toHaveScreenshot("misconfigured-sensors-banner.png");
    await expect(page).toHaveScreenshot("misconfigured-sensors-dashboard.png", {
      fullPage: true,
    });

    // The element shots below can be taller than the phone viewport, and the
    // sticky nav then paints over part of them (thermostat-sections.spec.ts
    // has the same fix). A static nav sits where the sticky one did.
    await page.addStyleTag({ content: ".nav { position: static !important; }" });

    // The banner's own link takes the operator to the fix.
    await markDocument(page);
    await banner.getByRole("link", { name: "Rooms" }).click();
    await page.waitForLoadState("networkidle");
    const card = page
      .locator(".card")
      .filter({ has: page.getByRole("button", { name: /Configure sensors & vents/ }) })
      .filter({ hasText: ROOM });
    const badge = card.getByTestId(/^ignored-badge-/);
    await expect(badge).toHaveText("⚠ 1 sensor ignored");
    await settleForCapture(page);
    await expect(card).toHaveScreenshot("misconfigured-sensors-room-card.png");

    await card.getByRole("button", { name: /Configure sensors & vents/ }).click();
    const configure = page.getByTestId("room-configure");
    await configure.waitFor({ state: "visible" });
    const tag = page.getByTestId(`ignored-sensor-${HUMIDITY}`);
    await expect(tag).toContainText("⚠ ignored: measures humidity in %");
    await expect(banner).toBeVisible(); // still there: nothing is fixed yet
    const sensorsCard = configure
      .locator(".card")
      .filter({ hasText: "Temperature Sensors" })
      .first();
    await settleForCapture(page);
    await expect(sensorsCard).toHaveScreenshot("misconfigured-sensors-configure.png");

    // The fix: remove the sensor, through the confirm step.
    await tag.getByTitle("Remove").click();
    await page.getByTestId("confirm-dialog").getByRole("button", { name: "Remove" }).click();

    await expect(tag).toHaveCount(0);
    await expect(banner).toHaveCount(0);
    await expectSameDocument(page);
    await settleForCapture(page);
    await expect(sensorsCard).toHaveScreenshot("misconfigured-sensors-configure-fixed.png");

    // And it stays gone on a fresh load of the page it was first seen on.
    await page.goto("/");
    await page.waitForSelector(".loading", { state: "detached", timeout: 15_000 });
    await page.waitForLoadState("networkidle");
    await expect(page.getByTestId("misconfigured-sensors-banner")).toHaveCount(0);
  });
});
