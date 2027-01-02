// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Adaptive vent control copy and thresholds shared by the Thermostats and
 * Rooms pages (Issue #808). No components here, so fast-refresh stays happy.
 *
 * Every number is a °F DELTA (an amount, never an absolute temperature), so it
 * is shown with `toDisplayDelta`, never `toDisplay`.
 */

/** The hard cap on closing a vent early, °F delta (backend EARLY_CLOSE_CAP_F). */
export const EARLY_CLOSE_CAP_F = 3.0;

/** The Rooms page warns above this |temp_offset|, °F delta (backend OFFSET_WARN_F). */
export const OFFSET_WARN_F = 2.0;

/** The cap in °C, rounded to the 1 decimal the help text shows. */
const CAP_C = Math.round(((EARLY_CLOSE_CAP_F * 5) / 9) * 10) / 10;

/**
 * The cap in both units, display unit first: "3°F (1.7°C)" in °F mode and
 * "1.7°C (3°F)" in °C mode.
 */
export function capText(isCelsius: boolean): string {
  return isCelsius ? `${CAP_C}°C (${EARLY_CLOSE_CAP_F}°F)` : `${EARLY_CLOSE_CAP_F}°F (${CAP_C}°C)`;
}

/** Help text for the thermostat's master switch. */
export function thermostatAdaptiveHelp(isCelsius: boolean): string {
  return (
    "Learns how each room heats, cools and drifts, closes vents early so rooms settle on " +
    "target, and decides whether a near-target room sits out another room's cycle. Turn it " +
    `on here, then for each room on the Rooms page. Never closes a vent more than ` +
    `${capText(isCelsius)} before target.`
  );
}

/** Help text for a room's switch. */
export function roomAdaptiveHelp(isCelsius: boolean): string {
  return (
    "Uses this room's learned rates. Uses today's rules until it has 1 week and 10 cycles of " +
    `a type. Never closes the vent more than ${capText(isCelsius)} before target.`
  );
}

/** Shown under a disabled room switch while the thermostat's switch is off. */
export const ROOM_SWITCH_NEEDS_THERMOSTAT =
  "Turn on Adaptive vent control for this room's thermostat first.";

/** The warning for a large temperature offset, one sentence-set in one string. */
export const OFFSET_WARNING =
  "This offset is large. Offsets are for correcting a sensor that reads wrong, not for " +
  "making a room stop early; adaptive vent control handles drift.";

/**
 * Whether a temperature offset typed in DISPLAY units is larger than the
 * warning threshold. Compared in °F: the display value is converted back only
 * for this comparison, never for the payload (that stays as typed, #231).
 */
export function offsetTooLarge(
  displayOffset: number,
  toStorageDelta: (displayDelta: number) => number
): boolean {
  return Math.abs(toStorageDelta(displayOffset)) > OFFSET_WARN_F;
}
