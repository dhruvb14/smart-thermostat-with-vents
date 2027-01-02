// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Browser-side fixtures for the adaptive vent control goldens (Issue #808).
 *
 * The E2E stack never runs a week of cycles, so no room ever gets past
 * "learning". Instead of seeding the backend, the specs rewrite the GET
 * responses the pages read, in the browser: the backend is untouched, nothing
 * has to be restored afterwards, and the update → verify double pass sees
 * identical state.
 *
 * Every temperature in the payloads is °F, exactly as the API sends it; the
 * learned amounts and rates are DELTAS, which the page converts with
 * `toDisplayDelta` in the Celsius leg.
 */
import type { Page, Route } from "@playwright/test";

/** The room the adaptive specs open: no other spec changes its settings. */
export const ADAPTIVE_ROOM = "Living Room";
/** Living Room's thermostat in the E2E fixture (see global-setup.ts). */
export const ADAPTIVE_THERMOSTAT = "climate.downstairs_thermostat";

export const UNIT = (process.env.PLENUM_TEMP_UNIT ?? "F") as "F" | "C";

/** A °F delta as the page shows it: `toDisplayDelta` plus the unit label. */
export function displayDelta(f: number): string {
  const v = UNIT === "C" ? parseFloat((f * (5 / 9)).toFixed(2)) : f;
  return `${v}°${UNIT}`;
}

const none = { value: null, source: "default" } as const;
const learned = (value: number) => ({ value, source: "learned" }) as const;

/**
 * `GET /api/rooms/{id}/adaptive`: heating still learning, cooling adaptive
 * with the design's back-bedroom cooling numbers (scenario 1: 45°F outside,
 * close 2.4°F early, inside the 3°F cap).
 */
export function adaptivePayload(roomId: string, opts: { idleReason?: boolean } = {}) {
  // Issue #838: cooling adaptive but idle drift never learned, because the
  // thermostat is never quiet for 20 min between cycles.
  const idleDrift = opts.idleReason
    ? {
        value: 0,
        source: "default",
        reason: { code: "quiet_too_short", longest_quiet_min: 14, needed_min: 20 },
      }
    : learned(-1.1);
  return {
    room_id: roomId,
    thermostat_enabled: true,
    room_enabled: true,
    outside_temp_f: 45,
    room_temp_f: 70.4,
    offset_warn_f: 2,
    cycle_types: {
      heat: {
        status: "learning",
        days_used: 4.6,
        days_needed: 7,
        cycles_used: 6,
        cycles_needed: 10,
        delay_min: none,
        open_rate_f_per_min: { "0": none, "1": none, "2": none },
        carry_over_f: none,
        leak_f_per_min: none,
        idle_drift_f_per_hour: none,
        early_close_now_f: { value: 0, source: "default" },
        early_close_cap_f: 3,
      },
      cool: {
        status: "adaptive",
        days_used: 9.5,
        days_needed: 7,
        cycles_used: 14,
        cycles_needed: 10,
        delay_min: learned(6),
        open_rate_f_per_min: { "0": learned(0.21), "1": learned(0.18), "2": learned(0.14) },
        carry_over_f: learned(0.6),
        leak_f_per_min: learned(-0.06),
        idle_drift_f_per_hour: idleDrift,
        early_close_now_f: learned(2.4),
        early_close_cap_f: 3,
      },
    },
  };
}

type Json = Record<string, unknown>;

/** Answer a GET with the real response, rewritten; pass every other method on. */
async function rewriteGet(route: Route, rewrite: (body: unknown) => unknown) {
  if (route.request().method() !== "GET") return route.continue();
  const response = await route.fetch();
  await route.fulfill({ response, json: rewrite(await response.json()) });
}

/** Show the thermostat's adaptive switch on (`GET /api/thermostats`). */
export async function thermostatAdaptiveOn(page: Page): Promise<void> {
  await page.route("**/api/thermostats", (route) =>
    rewriteGet(route, (body) =>
      (body as Json[]).map((tc) =>
        tc.thermostat_entity_id === ADAPTIVE_THERMOSTAT
          ? { ...tc, adaptive_vent_enabled: true }
          : tc,
      ),
    ),
  );
}

/**
 * Show Living Room with its adaptive switch on (the list and the per-room
 * GET the Rooms page reads), and answer its adaptive GET with the fixture.
 */
export async function roomAdaptiveOn(
  page: Page,
  opts: { idleReason?: boolean } = {},
): Promise<void> {
  const on = (room: Json) =>
    room.name === ADAPTIVE_ROOM ? { ...room, adaptive_vent_enabled: true } : room;
  await page.route("**/api/rooms", (route) =>
    rewriteGet(route, (body) => (body as Json[]).map(on)),
  );
  // `*` stops at a slash, so this is the room itself, not its sub-resources.
  await page.route("**/api/rooms/*", (route) => rewriteGet(route, (body) => on(body as Json)));
  await page.route("**/api/rooms/*/adaptive", async (route) => {
    const roomId = decodeURIComponent(route.request().url().split("/api/rooms/")[1].split("/")[0]);
    await route.fulfill({ json: adaptivePayload(roomId, opts) });
  });
}
