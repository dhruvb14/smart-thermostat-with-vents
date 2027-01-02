// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect } from "vitest";
import {
  EARLY_CLOSE_CAP_F,
  OFFSET_WARN_F,
  OFFSET_WARNING,
  capText,
  offsetTooLarge,
  roomAdaptiveHelp,
  thermostatAdaptiveHelp,
} from "./adaptive";
import { buildUnitContext } from "./contexts";

describe("adaptive vent control copy (#808)", () => {
  it("states the 3°F cap in both units, display unit first", () => {
    expect(EARLY_CLOSE_CAP_F).toBe(3);
    expect(capText(false)).toBe("3°F (1.7°C)");
    expect(capText(true)).toBe("1.7°C (3°F)");
  });

  it("writes the thermostat and room help with the cap", () => {
    expect(thermostatAdaptiveHelp(false)).toBe(
      "Learns how each room heats, cools and drifts, closes vents early so rooms settle on " +
        "target, and decides whether a near-target room sits out another room's cycle. Turn it " +
        "on here, then for each room on the Rooms page. Never closes a vent more than 3°F " +
        "(1.7°C) before target."
    );
    expect(thermostatAdaptiveHelp(true)).toMatch(/more than 1\.7°C \(3°F\) before target\.$/);
    expect(roomAdaptiveHelp(false)).toBe(
      "Uses this room's learned rates. Uses today's rules until it has 1 week and 10 cycles of " +
        "a type. Never closes the vent more than 3°F (1.7°C) before target."
    );
    expect(roomAdaptiveHelp(true)).toMatch(/more than 1\.7°C \(3°F\) before target\.$/);
    expect(OFFSET_WARNING).toBe(
      "This offset is large. Offsets are for correcting a sensor that reads wrong, not for " +
        "making a room stop early; adaptive vent control handles drift."
    );
  });

  it("compares an offset typed in display units against 2°F", () => {
    expect(OFFSET_WARN_F).toBe(2);
    const f = buildUnitContext("F").toStorageDelta;
    const c = buildUnitContext("C").toStorageDelta;
    expect(offsetTooLarge(2, f)).toBe(false);
    expect(offsetTooLarge(2.01, f)).toBe(true);
    expect(offsetTooLarge(-2.5, f)).toBe(true);
    expect(offsetTooLarge(NaN, f)).toBe(false);
    expect(offsetTooLarge(1.11, c)).toBe(false); // 2.0 °F
    expect(offsetTooLarge(1.2, c)).toBe(true); // 2.16 °F
    expect(offsetTooLarge(-1.2, c)).toBe(true);
  });
});
