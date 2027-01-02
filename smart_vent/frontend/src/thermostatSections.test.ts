// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect } from "vitest";
import type { ThermostatConfig } from "./api";
import { ecoThermostatDefaults } from "./testFixtures";
import {
  CARD_SECTIONS,
  SECTIONS,
  changedFields,
  sectionDomId,
  sectionKey,
  sectionOfField,
  sectionStatuses,
  sectionTitle,
} from "./thermostatSections";

const base: ThermostatConfig = {
  thermostat_entity_id: "climate.test",
  name: "Main HVAC",
  default_temp: null,
  min_setpoint: 60,
  max_setpoint: 85,
  deadband: 0.5,
  max_vent_closed_min: 0,
  total_vents_count: 12,
  has_bypass_damper: false,
  min_open_vents_fraction: 0.333,
  overshoot_delta: 2,
  cycle_timeout_hours: 3,
  reconciliation_interval_min: 0,
  vacation_hvac_mode: "single",
  vacation_safety_cycles: true,
  min_cycle_runtime_min: 10,
  min_cycle_offtime_min: 5,
  cooling_lockout_below_f: 55,
  overflow_during_min_runtime: true,
  unavailable_abort_after_min: 5,
  ...ecoThermostatDefaults,
};

describe("the section manifest", () => {
  it("has unique ids, one page section and the card sections in page order", () => {
    const ids = SECTIONS.map((s) => s.id);
    expect(new Set(ids).size).toBe(ids.length);
    expect(SECTIONS.filter((s) => s.scope === "page").map((s) => s.id)).toEqual(["house"]);
    expect(CARD_SECTIONS.map((s) => s.id)).toEqual([
      "limits",
      "protection",
      "airflow",
      "eco",
      "vacation",
      "fan",
      "adaptive",
      "advanced",
    ]);
  });

  it("names, keys and links sections", () => {
    expect(sectionTitle("eco")).toBe("Eco Mode");
    expect(sectionTitle("nope")).toBe("nope");
    expect(sectionDomId("climate.a", "fan")).toBe("thermostat-climate.a-fan");
    expect(sectionKey("climate.a", "fan")).toBe("climate.a:fan");
  });
});

describe("sectionOfField", () => {
  it("maps fields to the section that edits them", () => {
    expect(sectionOfField("deadband")).toBe("limits");
    expect(sectionOfField("cooling_lockout_below_f")).toBe("protection");
    expect(sectionOfField("min_open_vents_fraction")).toBe("airflow");
    expect(sectionOfField("eco_hysteresis_band")).toBe("eco");
    expect(sectionOfField("welcome_home_hours")).toBe("vacation");
    expect(sectionOfField("fan_circulation_quiet_end")).toBe("fan");
    expect(sectionOfField("reconciliation_interval_min")).toBe("advanced");
    expect(sectionOfField("adaptive_vent_enabled")).toBe("adaptive");
    // Above the sections: an edit there makes the card dirty but no section.
    expect(sectionOfField("name")).toBeNull();
  });
});

describe("changedFields", () => {
  it("lists the fields that differ and skips the ones the form does not own", () => {
    const form = { ...base, deadband: 1, eco_suspend_until: "2099-01-01T00:00:00Z" };
    expect(changedFields(form, base, new Set(["eco_suspend_until"]))).toEqual(["deadband"]);
    expect(changedFields(base, { ...base }, new Set())).toEqual([]);
  });

  it("treats NaN as equal to NaN, like the card's re-derive guard", () => {
    const nan = { ...base, deadband: NaN };
    expect(changedFields(nan, { ...nan }, new Set())).toEqual([]);
  });
});

describe("sectionStatuses", () => {
  it("summarises a fully configured thermostat", () => {
    const s = sectionStatuses(base, "°F", true);
    expect(s.limits.summary).toBe("60–85°F · deadband 0.5°F · overshoot 2°F");
    expect(s.protection.summary).toBe(
      "Min run 10 min · off-time 5 min · cooling lockout below 55°F · surplus air redirected"
    );
    expect(s.airflow.summary).toBe("12 registers · at least 33% stay open");
    expect(s.eco.summary).toBe("Off");
    expect(s.vacation.summary).toBe(
      "Single setpoint · per-room safety cycles · welcome home 60 min early"
    );
    expect(s.fan.summary).toBe("Off");
    expect(s.adaptive).toEqual({ summary: "Off", warning: null });
    expect(sectionStatuses({ ...base, adaptive_vent_enabled: true }, "°F", true).adaptive).toEqual({
      summary: "On · turn it on for each room too",
      warning: null,
    });
    expect(s.advanced.summary).toBe(
      "Cycle timeout 3 h · vents never forced open · abort after 5 min unavailable · drift correction off"
    );
    for (const status of Object.values(s)) expect(status.warning).toBeNull();
  });

  it("renders form values as they are, in the unit given (no second conversion)", () => {
    const celsius = { ...base, min_setpoint: 15.6, max_setpoint: 29.4, deadband: 0.28 };
    expect(sectionStatuses(celsius, "°C", true).limits.summary).toBe(
      "15.6–29.4°C · deadband 0.28°C · overshoot 2°C"
    );
  });

  it("covers the off and alternative branches", () => {
    const s = sectionStatuses(
      {
        ...base,
        min_cycle_runtime_min: 0,
        min_cycle_offtime_min: 0,
        cooling_lockout_below_f: null,
        has_bypass_damper: true,
        vacation_hvac_mode: "range",
        welcome_home_enabled: false,
        max_vent_closed_min: 30,
        unavailable_abort_after_min: 0,
        reconciliation_interval_min: 15,
        fan_purge_heat_min: 4,
        fan_circulation_min: 10,
      },
      "°F",
      false
    );
    expect(s.protection.summary).toBe("No minimum runtime · no off-time · no cooling lockout");
    expect(s.protection.warning).toBeNull();
    expect(s.airflow.summary).toBe("Bypass damper fitted · floor not enforced");
    expect(s.vacation.summary).toBe("Range (heat_cool) · welcome home off");
    expect(s.fan.summary).toBe("4 min after heating · circulates 10 min");
    expect(s.advanced.summary).toBe(
      "Cycle timeout 3 h · vents reopen after 30 min · never abort when unavailable · drift check every 15 min"
    );
  });

  it("says when surplus air is held and per-room cycles are off", () => {
    const s = sectionStatuses(
      { ...base, overflow_during_min_runtime: false, vacation_safety_cycles: false },
      "°F",
      true
    );
    expect(s.protection.summary).toContain("surplus air held");
    expect(s.vacation.summary).toContain("no per-room cycles");
  });

  it("warns on a misconfiguration even while the section is collapsed", () => {
    const s = sectionStatuses(
      { ...base, total_vents_count: null, eco_mode_enabled: true },
      "°F",
      false
    );
    expect(s.airflow).toEqual({
      summary: "Total vent count not set",
      warning: "Airflow floor not set",
    });
    expect(s.eco.summary).toBe("On · drifts up to 4°F cooling, 4°F heating");
    expect(s.eco.warning).toBe("Needs an outside sensor");
    expect(s.protection.warning).toBe("Needs an outside sensor");
  });

  it("falls back to the defaults of fields an older config lacks", () => {
    const legacy = {
      ...base,
      min_open_vents_fraction: undefined,
      overflow_during_min_runtime: undefined,
      eco_mode_enabled: undefined,
      vacation_safety_cycles: undefined,
      welcome_home_enabled: undefined,
      welcome_home_lead_min: undefined,
    } as unknown as ThermostatConfig;
    const s = sectionStatuses(legacy, "°F", true);
    expect(s.airflow.summary).toBe("12 registers · at least 33% stay open");
    expect(s.protection.summary).toContain("surplus air redirected");
    expect(s.eco.summary).toBe("Off");
    expect(s.vacation.summary).toBe(
      "Single setpoint · per-room safety cycles · welcome home 60 min early"
    );
  });
});
