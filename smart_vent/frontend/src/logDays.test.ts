// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect } from "vitest";
import { buildTimeZoneContext } from "./contexts";
import { noonOf } from "./logDays";

describe("noonOf", () => {
  const tz = buildTimeZoneContext("America/New_York");

  it("names a house-local day by its noon instant", () => {
    expect(noonOf(tz, "2026-12-05")).toBe("2026-12-05T17:00:00.000Z");
  });

  it("hands back a value the picker parser rejects unchanged", () => {
    expect(noonOf(tz, "not-a-day")).toBe("not-a-day");
  });
});
