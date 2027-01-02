// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * The Thermostats page's collapsible sections (Issue #786): which fields live
 * in which section, and the one-line summary and warning each section header
 * shows while collapsed. No components here, so fast-refresh stays happy.
 *
 * The section list itself is `thermostatSections.json`, shared with the E2E
 * suite: `e2e/tests/thermostat-sections.spec.ts` takes one golden per entry,
 * and a Vitest parity test fails when the page renders a section the manifest
 * does not list. So a new section cannot ship without a golden.
 *
 * Temperatures: the summaries read the card's FORM, which already holds
 * display units (CLAUDE.md "Frontend form contract"), so they render the
 * values as they are with the unit label. They never call `toDisplay`; doing
 * so would convert twice.
 */
import sections from "./thermostatSections.json";
import type { ThermostatConfig } from "./api";
import { ECO_NUMERIC_FIELDS } from "./eco";
import { fanFeatureOn } from "./fan";

export type SectionScope = "page" | "card";
export interface SectionDef {
  id: string;
  title: string;
  scope: SectionScope;
}

export const SECTIONS = sections as SectionDef[];
export const CARD_SECTIONS = SECTIONS.filter((s) => s.scope === "card");
export const HOUSE_SECTION_ID = "house";
/** Element id (and deep-link hash) of the House-wide settings section. */
export const HOUSE_DOM_ID = "thermostats-house";

export type CardSectionId =
  "limits" | "protection" | "airflow" | "eco" | "vacation" | "fan" | "adaptive" | "advanced";

export function sectionTitle(id: string): string {
  return SECTIONS.find((s) => s.id === id)?.title ?? id;
}

/** Element id (and deep-link hash) of one section of one thermostat card. */
export function sectionDomId(entityId: string, section: string): string {
  return `thermostat-${entityId}-${section}`;
}

/** Key of one card section in the page's open/closed state. */
export function sectionKey(entityId: string, section: string): string {
  return `${entityId}:${section}`;
}

/**
 * Which section each form field is edited in, for the `Edited` chip. Fields
 * not listed here (name, default presence temp) sit above the sections; an
 * edit to them still makes the card dirty. Fan fields are matched by prefix
 * so a new `fan_*` field joins the Fan section without an edit here.
 */
const FIELD_SECTIONS: Partial<Record<keyof ThermostatConfig, CardSectionId>> = {
  min_setpoint: "limits",
  max_setpoint: "limits",
  deadband: "limits",
  overshoot_delta: "limits",
  min_cycle_runtime_min: "protection",
  min_cycle_offtime_min: "protection",
  overflow_during_min_runtime: "protection",
  cooling_lockout_below_f: "protection",
  total_vents_count: "airflow",
  has_bypass_damper: "airflow",
  min_open_vents_fraction: "airflow",
  eco_mode_enabled: "eco",
  vacation_hvac_mode: "vacation",
  vacation_safety_cycles: "vacation",
  welcome_home_enabled: "vacation",
  welcome_home_lead_min: "vacation",
  welcome_home_hours: "vacation",
  adaptive_vent_enabled: "adaptive",
  cycle_timeout_hours: "advanced",
  max_vent_closed_min: "advanced",
  unavailable_abort_after_min: "advanced",
  reconciliation_interval_min: "advanced",
};
for (const { key } of ECO_NUMERIC_FIELDS) FIELD_SECTIONS[key] = "eco";

export function sectionOfField(key: string): CardSectionId | null {
  if (key.startsWith("fan_")) return "fan";
  return FIELD_SECTIONS[key as keyof ThermostatConfig] ?? null;
}

/**
 * The form fields whose value differs from the last derived form. Compared
 * with `Object.is`, like the card's re-derive guard, and skipping the fields
 * the form does not own.
 */
export function changedFields(
  form: ThermostatConfig,
  baseline: ThermostatConfig,
  unowned: ReadonlySet<string>
): string[] {
  const keys = new Set<string>([...Object.keys(form), ...Object.keys(baseline)]);
  const changed: string[] = [];
  for (const key of keys) {
    if (unowned.has(key)) continue;
    const k = key as keyof ThermostatConfig;
    if (!Object.is(form[k], baseline[k])) changed.push(key);
  }
  return changed;
}

export interface SectionStatus {
  summary: string;
  warning: string | null;
}

const minutes = (n: number | null | undefined, off: string, label: (n: number) => string) =>
  n && n > 0 ? label(n) : off;

/**
 * Each card section's collapsed summary and warning, from the card's form
 * (display units) and whether an outside-temperature sensor is configured.
 */
export function sectionStatuses(
  form: ThermostatConfig,
  unitLabel: string,
  hasOutsideSensor: boolean
): Record<CardSectionId, SectionStatus> {
  const u = unitLabel;
  const runtime = form.min_cycle_runtime_min ?? 0;
  const lockout = form.cooling_lockout_below_f;

  const protection = [
    minutes(runtime, "No minimum runtime", (n) => `Min run ${n} min`),
    minutes(form.min_cycle_offtime_min, "no off-time", (n) => `off-time ${n} min`),
    lockout != null ? `cooling lockout below ${lockout}${u}` : "no cooling lockout",
  ];
  if (runtime > 0) {
    protection.push(
      (form.overflow_during_min_runtime ?? true) ? "surplus air redirected" : "surplus air held"
    );
  }

  let airflow: SectionStatus;
  if (form.has_bypass_damper) {
    airflow = { summary: "Bypass damper fitted · floor not enforced", warning: null };
  } else if (form.total_vents_count == null) {
    airflow = {
      summary: "Total vent count not set",
      warning: "Airflow floor not set",
    };
  } else {
    const pct = Math.round((form.min_open_vents_fraction ?? 0.333) * 100);
    airflow = {
      summary: `${form.total_vents_count} registers · at least ${pct}% stay open`,
      warning: null,
    };
  }

  const ecoOn = form.eco_mode_enabled ?? false;
  const eco: SectionStatus = {
    summary: ecoOn
      ? `On · drifts up to ${form.eco_cooling_max_drift}${u} cooling, ${form.eco_heating_max_drift}${u} heating`
      : "Off",
    warning: ecoOn && !hasOutsideSensor ? "Needs an outside sensor" : null,
  };

  const range = form.vacation_hvac_mode === "range";
  const welcome = form.welcome_home_enabled ?? true;
  const vacation = [
    range ? "Range (heat_cool)" : "Single setpoint",
    ...(range
      ? []
      : [(form.vacation_safety_cycles ?? true) ? "per-room safety cycles" : "no per-room cycles"]),
    welcome ? `welcome home ${form.welcome_home_lead_min ?? 60} min early` : "welcome home off",
  ];

  const fan = fanFeatureOn(form)
    ? [
        minutes(form.fan_purge_cool_min, "", (n) => `${n} min after cooling`),
        minutes(form.fan_purge_heat_min, "", (n) => `${n} min after heating`),
        minutes(form.fan_circulation_min, "circulation off", (n) => `circulates ${n} min`),
        form.fan_lockout_cooling_enabled ? "cools with the fan during the AC lockout" : "",
      ].filter(Boolean)
    : ["Off"];

  const advanced = [
    `cycle timeout ${form.cycle_timeout_hours} h`,
    minutes(
      form.max_vent_closed_min,
      "vents never forced open",
      (n) => `vents reopen after ${n} min`
    ),
    minutes(
      form.unavailable_abort_after_min,
      "never abort when unavailable",
      (n) => `abort after ${n} min unavailable`
    ),
    minutes(
      form.reconciliation_interval_min,
      "drift correction off",
      (n) => `drift check every ${n} min`
    ),
  ];
  // Sentence case: the first fragment starts with a capital.
  advanced[0] = advanced[0][0].toUpperCase() + advanced[0].slice(1);

  return {
    limits: {
      summary: `${form.min_setpoint}–${form.max_setpoint}${u} · deadband ${form.deadband}${u} · overshoot ${form.overshoot_delta}${u}`,
      warning: null,
    },
    protection: {
      summary: protection.join(" · "),
      warning: lockout != null && !hasOutsideSensor ? "Needs an outside sensor" : null,
    },
    airflow,
    eco,
    vacation: { summary: vacation.join(" · "), warning: null },
    fan: { summary: fan.join(" · "), warning: null },
    adaptive: {
      summary: form.adaptive_vent_enabled ? "On · turn it on for each room too" : "Off",
      warning: null,
    },
    advanced: { summary: advanced.join(" · "), warning: null },
  };
}
