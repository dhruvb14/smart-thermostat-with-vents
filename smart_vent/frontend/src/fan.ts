// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Fan purge after cycles and idle air circulation (Issue #779): the settings'
 * defaults, bounds and validation, shared by the Thermostats page form and its
 * tests. The component lives in `components/FanSettings.tsx`; this file holds
 * no components, so fast-refresh stays happy.
 *
 * None of these fields is a temperature, so nothing here goes near the unit
 * contract: the form sends the numbers as typed.
 */

import type { FanRun, ThermostatConfig } from "./api";

// The backend's defaults and bounds (routes.py `_FAN_INT_BOUNDS`, models.py
// `ThermostatConfig`), named once so the inputs, the validation and the
// backend cannot drift apart silently.
export const FAN_PURGE_MAX_MIN = 30;
export const FAN_CIRCULATION_MAX_MIN = 60;
export const FAN_IDLE_MIN_MIN = 10;
export const FAN_IDLE_MAX_MIN = 720;
export const FAN_DEFAULT_IDLE_MIN = 60;
export const FAN_DEFAULT_MAX_HUMIDITY = 60;

const wholeIn = (value: number, lo: number, hi: number) =>
  Number.isInteger(value) && value >= lo && value <= hi;

/** Whether any fan feature is switched on in this form. */
export function fanFeatureOn(form: Partial<ThermostatConfig>): boolean {
  return (
    (form.fan_purge_heat_min ?? 0) > 0 ||
    (form.fan_purge_cool_min ?? 0) > 0 ||
    (form.fan_circulation_min ?? 0) > 0
  );
}

/** The same rules as the API's write boundary, so Save fails fast and clearly. */
export function fanError(form: Partial<ThermostatConfig>): string {
  if (!wholeIn(form.fan_purge_heat_min ?? 0, 0, FAN_PURGE_MAX_MIN)) {
    return `Fan run after heating must be a whole number of minutes from 0 to ${FAN_PURGE_MAX_MIN}`;
  }
  if (!wholeIn(form.fan_purge_cool_min ?? 0, 0, FAN_PURGE_MAX_MIN)) {
    return `Fan run after cooling must be a whole number of minutes from 0 to ${FAN_PURGE_MAX_MIN}`;
  }
  const humidity = form.fan_purge_max_humidity;
  if (humidity != null && !wholeIn(humidity, 1, 100)) {
    return "The humidity limit must be a whole percentage from 1 to 100, or blank for no limit";
  }
  if (!wholeIn(form.fan_circulation_min ?? 0, 0, FAN_CIRCULATION_MAX_MIN)) {
    return `Circulation must be a whole number of minutes from 0 to ${FAN_CIRCULATION_MAX_MIN}`;
  }
  const idle = form.fan_circulation_idle_min ?? FAN_DEFAULT_IDLE_MIN;
  if (!wholeIn(idle, FAN_IDLE_MIN_MIN, FAN_IDLE_MAX_MIN)) {
    return `The idle time before circulating must be a whole number of minutes from ${FAN_IDLE_MIN_MIN} to ${FAN_IDLE_MAX_MIN}`;
  }
  const start = form.fan_circulation_quiet_start ?? null;
  const end = form.fan_circulation_quiet_end ?? null;
  if ((start === null) !== (end === null)) {
    return "Set both ends of the circulation quiet hours, or clear both";
  }
  if (start !== null && start === end) {
    return "Circulation quiet hours must start and end at different times";
  }
  return "";
}

/** What a fan run is doing, for the Dashboard's zone card ("Fan after heating"). */
export function fanRunLabel(run: FanRun): string {
  if (run.kind === "circulation") return "Circulating air";
  if (run.direction === "cooling") return "Fan after cooling";
  if (run.direction === "heating") return "Fan after heating";
  return "Fan running";
}

/**
 * One line for a running fan run: "Fan after heating until 3:15 PM · 2 vents
 * held closed". `until` is the planned end already formatted in house time.
 */
export function fanRunSummary(run: FanRun, until: string): string {
  const held = run.held_vents.length;
  const holds = held === 0 ? "" : ` · ${held} vent${held === 1 ? "" : "s"} held closed`;
  return `${fanRunLabel(run)} until ${until}${holds}`;
}
