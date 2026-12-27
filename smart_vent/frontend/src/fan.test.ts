// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect } from "vitest";
import type { FanRun } from "./api";
import {
  FAN_CIRCULATION_MAX_MIN,
  FAN_IDLE_MAX_MIN,
  FAN_IDLE_MIN_MIN,
  FAN_LOCKOUT_BACKOFF_MAX_MIN,
  FAN_LOCKOUT_TRIAL_MAX_MIN,
  FAN_LOCKOUT_TRIAL_MIN_MIN,
  FAN_LOCKOUT_CHECK_MAX_MIN,
  FAN_LOCKOUT_CHECK_MIN_MIN,
  FAN_PURGE_MAX_MIN,
  fanError,
  fanFeatureOn,
  fanRunLabel,
  fanRunSummary,
} from "./fan";

describe("fanFeatureOn (#779)", () => {
  it("is off with every minutes field at 0 or missing", () => {
    expect(fanFeatureOn({})).toBe(false);
    expect(
      fanFeatureOn({ fan_purge_heat_min: 0, fan_purge_cool_min: 0, fan_circulation_min: 0 })
    ).toBe(false);
  });

  it.each([["fan_purge_heat_min"], ["fan_purge_cool_min"], ["fan_circulation_min"]] as const)(
    "is on when %s is above 0",
    (key) => {
      expect(fanFeatureOn({ [key]: 5 })).toBe(true);
    }
  );
});

describe("fanError (#779) — mirrors the API write boundary", () => {
  it("accepts the defaults and a fully filled-in form", () => {
    expect(fanError({})).toBe("");
    expect(
      fanError({
        fan_purge_heat_min: FAN_PURGE_MAX_MIN,
        fan_purge_cool_min: 0,
        fan_purge_max_humidity: 1,
        fan_circulation_min: FAN_CIRCULATION_MAX_MIN,
        fan_circulation_idle_min: FAN_IDLE_MIN_MIN,
        fan_circulation_quiet_start: "22:00",
        fan_circulation_quiet_end: "07:00",
      })
    ).toBe("");
    expect(fanError({ fan_purge_max_humidity: null })).toBe("");
    expect(fanError({ fan_purge_max_humidity: 100 })).toBe("");
    expect(fanError({ fan_circulation_idle_min: FAN_IDLE_MAX_MIN })).toBe("");
  });

  it.each([31, -1, 2.5, NaN])("rejects a heating run of %s minutes", (v) => {
    expect(fanError({ fan_purge_heat_min: v })).toBe(
      "Fan run after heating must be a whole number of minutes from 0 to 30"
    );
  });

  it.each([31, -1, 0.5, NaN])("rejects a cooling run of %s minutes", (v) => {
    expect(fanError({ fan_purge_cool_min: v })).toBe(
      "Fan run after cooling must be a whole number of minutes from 0 to 30"
    );
  });

  it.each([0, 101, 55.5, NaN])("rejects a humidity limit of %s", (v) => {
    expect(fanError({ fan_purge_max_humidity: v })).toBe(
      "The humidity limit must be a whole percentage from 1 to 100, or blank for no limit"
    );
  });

  it.each([61, -5, 7.25, NaN])("rejects circulating for %s minutes", (v) => {
    expect(fanError({ fan_circulation_min: v })).toBe(
      "Circulation must be a whole number of minutes from 0 to 60"
    );
  });

  it.each([9, 721, 30.5, NaN])("rejects an idle time of %s minutes", (v) => {
    expect(fanError({ fan_circulation_idle_min: v })).toBe(
      "The idle time before circulating must be a whole number of minutes from 10 to 720"
    );
  });

  it("needs both ends of the quiet hours, or neither", () => {
    const msg = "Set both ends of the circulation quiet hours, or clear both";
    expect(fanError({ fan_circulation_quiet_start: "22:00" })).toBe(msg);
    expect(
      fanError({ fan_circulation_quiet_end: "07:00", fan_circulation_quiet_start: null })
    ).toBe(msg);
  });

  it("refuses quiet hours that start and end at the same time", () => {
    expect(
      fanError({ fan_circulation_quiet_start: "08:00", fan_circulation_quiet_end: "08:00" })
    ).toBe("Circulation quiet hours must start and end at different times");
  });
});

const run = (over: Partial<FanRun> = {}): FanRun => ({
  kind: "purge",
  direction: "heating",
  started_at: "2026-12-23T15:00:00+00:00",
  planned_end_at: "2026-12-23T15:05:00+00:00",
  fan_mode: "on",
  held_vents: [],
  ...over,
});

describe("fanRunLabel / fanRunSummary (#779)", () => {
  it("names each kind of run", () => {
    expect(fanRunLabel(run())).toBe("Fan after heating");
    expect(fanRunLabel(run({ direction: "cooling" }))).toBe("Fan after cooling");
    expect(fanRunLabel(run({ direction: null }))).toBe("Fan running");
    expect(fanRunLabel(run({ kind: "circulation", direction: null }))).toBe("Circulating air");
    expect(fanRunLabel(run({ kind: "lockout_cooling", direction: "cooling" }))).toBe(
      "Fan cooling (AC locked out)"
    );
  });

  it("adds the planned end and how many vents are held closed", () => {
    expect(fanRunSummary(run(), "10:05 AM")).toBe("Fan after heating until 10:05 AM");
    expect(fanRunSummary(run({ held_vents: ["cover.a"] }), "10:05 AM")).toBe(
      "Fan after heating until 10:05 AM · 1 vent held closed"
    );
    expect(
      fanRunSummary(run({ kind: "circulation", held_vents: ["cover.a", "cover.b"] }), "9:00 PM")
    ).toBe("Circulating air until 9:00 PM · 2 vents held closed");
  });
});

describe("fan cooling during the cooling lockout (#805)", () => {
  it("counts as a fan feature once ticked", () => {
    expect(fanFeatureOn({ fan_lockout_cooling_enabled: false })).toBe(false);
    expect(fanFeatureOn({ fan_lockout_cooling_enabled: true })).toBe(true);
  });

  it("accepts a check stretch longer than the trial (no order between them)", () => {
    expect(fanError({ fan_lockout_cooling_check_min: 30, fan_lockout_cooling_trial_min: 20 })).toBe(
      ""
    );
  });

  it("accepts the bounds and the defaults", () => {
    expect(
      fanError({
        fan_lockout_cooling_check_min: FAN_LOCKOUT_CHECK_MIN_MIN,
        fan_lockout_cooling_trial_min: FAN_LOCKOUT_TRIAL_MAX_MIN,
        fan_lockout_cooling_backoff_min: FAN_LOCKOUT_BACKOFF_MAX_MIN,
        fan_lockout_cooling_min_drop: 0.17,
      })
    ).toBe("");
    expect(
      fanError({
        fan_lockout_cooling_check_min: FAN_LOCKOUT_CHECK_MAX_MIN,
        fan_lockout_cooling_trial_min: FAN_LOCKOUT_CHECK_MAX_MIN,
        fan_lockout_cooling_backoff_min: 0,
      })
    ).toBe("");
  });

  it.each([
    [
      { fan_lockout_cooling_check_min: FAN_LOCKOUT_CHECK_MIN_MIN - 1 },
      "The stretch fan cooling must keep dropping over must be a whole number of minutes from 5 to 60",
    ],
    [
      { fan_lockout_cooling_check_min: Number.NaN },
      "The stretch fan cooling must keep dropping over must be a whole number of minutes from 5 to 60",
    ],
    [
      { fan_lockout_cooling_trial_min: FAN_LOCKOUT_TRIAL_MIN_MIN - 1 },
      "The time fan cooling gets to start cooling must be a whole number of minutes from 5 to 120",
    ],
    [
      { fan_lockout_cooling_backoff_min: 2.5 },
      "The wait after fan cooling that did not work must be a whole number of minutes from 0 to 720",
    ],
    [
      { fan_lockout_cooling_min_drop: Number.NaN },
      "The drop fan cooling must show has to be a number above 0",
    ],
    [
      { fan_lockout_cooling_min_drop: 0 },
      "The drop fan cooling must show has to be a number above 0",
    ],
  ])("refuses %j", (form, message) => {
    expect(fanError(form)).toBe(message);
  });
});
