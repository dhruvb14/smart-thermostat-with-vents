// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * The Thermostats page's "Adaptive vent control" section (Issue #808): the
 * master switch, its help text with the 3°F cap in both units, the collapsed
 * summary, and the save payload.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import Thermostats from "./Thermostats";
import * as api from "../api";
import { UnitContext, buildUnitContext } from "../contexts";
import { ecoThermostatDefaults } from "../testFixtures";

vi.mock("../api");

const UP = "climate.up";

const config = (extra: Partial<api.ThermostatConfig> = {}) =>
  ({
    thermostat_entity_id: UP,
    name: "Upstairs",
    default_temp: null,
    min_setpoint: 60,
    max_setpoint: 80,
    deadband: 0.5,
    max_vent_closed_min: 0,
    total_vents_count: 10,
    has_bypass_damper: false,
    min_open_vents_fraction: 0.333,
    overshoot_delta: 1,
    cycle_timeout_hours: 2,
    reconciliation_interval_min: 0,
    vacation_hvac_mode: "single",
    vacation_safety_cycles: true,
    min_cycle_runtime_min: 0,
    min_cycle_offtime_min: 0,
    cooling_lockout_below_f: null,
    overflow_during_min_runtime: true,
    unavailable_abort_after_min: 5,
    ...ecoThermostatDefaults,
    ...extra,
  }) as api.ThermostatConfig;

beforeEach(() => {
  vi.clearAllMocks();
  window.location.hash = "";
  vi.mocked(api.getEntityStates).mockResolvedValue({});
  vi.mocked(api.getRooms).mockResolvedValue([]);
  vi.mocked(api.getOutsideTempEntity).mockResolvedValue({ entity_id: null, current_value: null });
  vi.mocked(api.getSensorStaleness).mockResolvedValue({ stale_after_min: 30 });
  vi.mocked(api.getHAEntities).mockResolvedValue([]);
});

const renderIn = async (unit: "F" | "C", cfg: api.ThermostatConfig) => {
  vi.mocked(api.getThermostats).mockResolvedValue([cfg]);
  render(
    <UnitContext.Provider value={buildUnitContext(unit)}>
      <Thermostats />
    </UnitContext.Provider>
  );
  await screen.findAllByText("Upstairs");
  for (let i = 0; i < 3; i++) await act(async () => {});
  fireEvent.click(screen.getByRole("button", { name: "Expand all" }));
  return screen.getByTestId("thermo-section-adaptive");
};

const toggle = () => document.getElementById(`thermo-${UP}-adaptive`) as HTMLInputElement;

describe("Thermostats — adaptive vent control (#808)", () => {
  it("is off by default and says what it does, with the cap in °F", async () => {
    const section = await renderIn("F", config());
    expect(section).toHaveTextContent("Adaptive vent control");
    expect(section).toHaveTextContent("Off");
    expect(toggle()).not.toBeChecked();
    expect(
      within(section).getByText(
        "Learns how each room heats, cools and drifts, closes vents early so rooms settle on " +
          "target, and decides whether a near-target room sits out another room's cycle. Turn " +
          "it on here, then for each room on the Rooms page. Never closes a vent more than " +
          "3°F (1.7°C) before target."
      )
    ).toBeInTheDocument();
  });

  it("states the cap display unit first in °C and shows a saved switch as on", async () => {
    const section = await renderIn("C", config({ adaptive_vent_enabled: true }));
    expect(toggle()).toBeChecked();
    expect(section).toHaveTextContent("On · turn it on for each room too");
    expect(section).toHaveTextContent("Never closes a vent more than 1.7°C (3°F) before target.");
  });

  it("marks the section edited and saves the switch", async () => {
    vi.mocked(api.updateThermostat).mockImplementation(async (_id, body) => ({
      ...config(),
      ...(body as api.ThermostatConfig),
    }));
    const section = await renderIn("F", config({ adaptive_vent_enabled: false }));
    fireEvent.click(toggle());
    expect(toggle()).toBeChecked();
    expect(within(section).getByText("Edited")).toBeInTheDocument();
    expect(screen.getByTestId("thermo-save-bar")).toHaveTextContent(
      "Unsaved changes in Adaptive vent control"
    );
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() =>
      expect(api.updateThermostat).toHaveBeenCalledWith(
        UP,
        expect.objectContaining({ adaptive_vent_enabled: true })
      )
    );
    expect(await screen.findByText("Saved!")).toBeInTheDocument();
  });
});
