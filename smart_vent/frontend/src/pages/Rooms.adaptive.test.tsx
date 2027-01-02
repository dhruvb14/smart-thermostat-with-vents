// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Adaptive vent control on the room edit form (Issue #808): the room switch
 * (gated by the thermostat's switch), the read-only thresholds table behind
 * the #600 loading gate, the pre-cool/pre-heat note for adaptive cycle types,
 * and the large-offset warning. Both display units.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import Rooms from "./Rooms";
import * as api from "../api";
import { SystemContext, UnitContext, buildUnitContext } from "../contexts";
import { ecoRoomDefaults, ecoThermostatDefaults } from "../testFixtures";
import { adaptiveType, learningType, roomAdaptive } from "../adaptiveTestFixtures";
import { OFFSET_WARNING, ROOM_SWITCH_NEEDS_THERMOSTAT } from "../adaptive";

vi.mock("../api");

const thermostat = (over: Partial<api.ThermostatConfig> = {}): api.ThermostatConfig => ({
  thermostat_entity_id: "climate.up",
  name: "Upstairs",
  default_temp: 72,
  min_setpoint: 60,
  max_setpoint: 80,
  deadband: 0.5,
  max_vent_closed_min: 60,
  total_vents_count: null,
  has_bypass_damper: false,
  min_open_vents_fraction: 0.333,
  overshoot_delta: 0.5,
  cycle_timeout_hours: 2,
  reconciliation_interval_min: 5,
  vacation_hvac_mode: "single",
  vacation_safety_cycles: true,
  min_cycle_runtime_min: 0,
  min_cycle_offtime_min: 0,
  cooling_lockout_below_f: null,
  overflow_during_min_runtime: true,
  unavailable_abort_after_min: 5,
  ...ecoThermostatDefaults,
  ...over,
});

const room = (over: Partial<api.Room> = {}): api.Room =>
  ({
    id: "room-1",
    name: "Back bedroom",
    thermostat_entity_id: "climate.up",
    include_thermostat_sensor: false,
    presence_holdover_hours: 2,
    temp_offset: 0,
    deadband_override: null,
    system_wide_temp: 72,
    notes: "",
    ambient_suppression_enabled: true,
    ambient_suppression_mode: "any_presence",
    ambient_suppression_min_differential: 5,
    ambient_suppression_deadband: 2,
    ambient_suppression_off_schedule_window_min: 60,
    adaptive_vent_enabled: false,
    ...ecoRoomDefaults,
    sensors: [],
    vents: [],
    presence_sensors: [],
    ...over,
  }) as api.Room;

const setup = (opts: { thermoOn?: boolean; room?: Partial<api.Room> } = {}) => {
  const r = room(opts.room);
  vi.mocked(api.getRooms).mockResolvedValue([r]);
  vi.mocked(api.getRoom).mockResolvedValue(r);
  vi.mocked(api.getThermostats).mockResolvedValue([
    thermostat({ adaptive_vent_enabled: opts.thermoOn ?? false }),
  ]);
};

const renderPage = (unit: "F" | "C" = "F") =>
  render(
    <UnitContext.Provider value={buildUnitContext(unit)}>
      <SystemContext.Provider value={{ enabled: true, toggle: async () => {} }}>
        <Rooms />
      </SystemContext.Provider>
    </UnitContext.Provider>
  );

const openEdit = async (unit: "F" | "C" = "F") => {
  const view = renderPage(unit);
  fireEvent.click(await screen.findByRole("button", { name: /Settings/i }));
  await screen.findByTestId("room-settings");
  return view;
};

const roomSwitch = () => screen.getByLabelText("Adaptive vent control") as HTMLInputElement;
const ambientBox = () =>
  screen.getByLabelText(/Skip presence heating\/cooling/) as HTMLInputElement;

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.getOutsideTempEntity).mockResolvedValue({
    entity_id: "sensor.outside",
    current_value: 45,
  });
  vi.mocked(api.getEntityStates).mockResolvedValue({});
  vi.mocked(api.getHAEntities).mockResolvedValue([]);
  vi.mocked(api.getOverrides).mockResolvedValue([]);
  vi.mocked(api.getRoomActiveStatuses).mockResolvedValue({});
  vi.mocked(api.getSensorHealth).mockResolvedValue({ stale_after_min: 30, rooms: [] });
  vi.mocked(api.getVentLeaks).mockResolvedValue({
    room_id: "room-1",
    window_days: 14,
    min_events: 5,
    min_rate: 0.25,
    deadband_f: 0.5,
    counting_since: null,
    modes: [],
  });
  vi.mocked(api.getRoomAdaptive).mockResolvedValue(roomAdaptive());
});

describe("Rooms — adaptive vent control switch (#808)", () => {
  it("is disabled with a note while the thermostat's switch is off", async () => {
    setup({ thermoOn: false });
    await openEdit();
    expect(roomSwitch()).toBeDisabled();
    expect(screen.getByText(ROOM_SWITCH_NEEDS_THERMOSTAT)).toBeInTheDocument();
    expect(
      screen.getByText(
        "Uses this room's learned rates. Uses today's rules until it has 1 week and 10 cycles " +
          "of a type. Never closes the vent more than 3°F (1.7°C) before target."
      )
    ).toBeInTheDocument();
  });

  it("is usable once the thermostat's switch is on, and saves the room's choice", async () => {
    setup({ thermoOn: true });
    vi.mocked(api.updateRoom).mockResolvedValue(room({ adaptive_vent_enabled: true }));
    await openEdit();
    expect(roomSwitch()).toBeEnabled();
    expect(roomSwitch()).not.toBeChecked();
    expect(screen.queryByText(ROOM_SWITCH_NEEDS_THERMOSTAT)).toBeNull();
    fireEvent.click(roomSwitch());
    expect(roomSwitch()).toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: /Save changes/i }));
    await waitFor(() =>
      expect(api.updateRoom).toHaveBeenCalledWith(
        "room-1",
        expect.objectContaining({ adaptive_vent_enabled: true })
      )
    );
  });

  it("states the cap display unit first in °C", async () => {
    setup({ thermoOn: true, room: { adaptive_vent_enabled: true } });
    await openEdit("C");
    expect(roomSwitch()).toBeChecked();
    expect(
      screen.getByText(/Never closes the vent more than 1\.7°C \(3°F\) before target\./)
    ).toBeInTheDocument();
  });

  it("creates a new room with the switch off and says where the thresholds appear", async () => {
    setup({ thermoOn: true });
    vi.mocked(api.createRoom).mockResolvedValue(room({ id: "room-2", name: "Office" }));
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /\+ Add room/i }));
    await screen.findByTestId("room-settings");
    expect(api.getRoomAdaptive).not.toHaveBeenCalled();
    expect(screen.queryByTestId("adaptive-thresholds")).toBeNull();
    expect(screen.queryByText(/Loading the thresholds/)).toBeNull();
    expect(
      screen.getByText(
        "The thresholds in use show here once the room is saved and has learned a little."
      )
    ).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/Room name/i), { target: { value: "Office" } });
    fireEvent.change(screen.getByLabelText(/Thermostat \*/i), {
      target: { value: "climate.up" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Create room/i }));
    await waitFor(() =>
      expect(api.createRoom).toHaveBeenCalledWith(
        expect.objectContaining({ adaptive_vent_enabled: false })
      )
    );
  });
});

describe("Rooms — thresholds in use (#808)", () => {
  it("shows a loading line, then the table for this room", async () => {
    setup({ thermoOn: true });
    let resolve: (v: api.RoomAdaptive) => void = () => {};
    vi.mocked(api.getRoomAdaptive).mockReturnValue(
      new Promise((res) => {
        resolve = res;
      })
    );
    await openEdit();
    expect(screen.getByText("Loading the thresholds in use…")).toBeInTheDocument();
    expect(screen.queryByTestId("adaptive-thresholds")).toBeNull();
    await act(async () => {
      resolve(roomAdaptive({ cycle_types: { heat: learningType(), cool: adaptiveType() } }));
    });
    expect(api.getRoomAdaptive).toHaveBeenCalledWith("room-1");
    expect(screen.queryByText("Loading the thresholds in use…")).toBeNull();
    const table = screen.getByTestId("adaptive-thresholds");
    expect(within(table).getByLabelText("Status (heating)")).toHaveTextContent(
      "Learning: 4/7 days, 6/10 cycles"
    );
    expect(within(table).getByLabelText("Status (cooling)")).toHaveTextContent("Adaptive");
  });

  it("warns instead of showing made-up numbers when the fetch fails", async () => {
    setup({ thermoOn: true });
    vi.mocked(api.getRoomAdaptive).mockRejectedValue(new Error("down"));
    await openEdit();
    expect(
      await screen.findByText(
        "Couldn't load the thresholds in use, so none are shown. Reload the page to try again."
      )
    ).toBeInTheDocument();
    expect(screen.queryByTestId("adaptive-thresholds")).toBeNull();
    expect(screen.queryByText("Loading the thresholds in use…")).toBeNull();
    // The switch still works, and saving is not blocked.
    expect(roomSwitch()).toBeEnabled();
  });

  it("drops a fetch that settles after the form has closed", async () => {
    setup({ thermoOn: true });
    let resolve: (v: api.RoomAdaptive) => void = () => {};
    let reject: (e: Error) => void = () => {};
    vi.mocked(api.getRoomAdaptive)
      .mockReturnValueOnce(
        new Promise((res) => {
          resolve = res;
        })
      )
      .mockReturnValueOnce(
        new Promise((_res, rej) => {
          reject = rej;
        })
      );
    await openEdit();
    fireEvent.click(screen.getByRole("button", { name: /^Cancel$/ }));
    await waitFor(() => expect(screen.queryByTestId("room-settings")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: /Settings/i }));
    await screen.findByTestId("room-settings");
    fireEvent.click(screen.getByRole("button", { name: /^Cancel$/ }));
    await waitFor(() => expect(screen.queryByTestId("room-settings")).toBeNull());
    await act(async () => {
      resolve(roomAdaptive());
      reject(new Error("late"));
    });
    // Neither late answer reached a form: the list is intact, no warning.
    expect(screen.getByText("Back bedroom")).toBeInTheDocument();
    expect(screen.queryByText(/Couldn't load the thresholds/)).toBeNull();
  });
});

describe("Rooms — pre-cool/pre-heat under adaptive control (#808)", () => {
  const note = () => screen.queryByTestId("room-ambient-adaptive-note");

  it("notes the adaptive cycle type but keeps the control while the other type learns", async () => {
    setup({ thermoOn: true, room: { adaptive_vent_enabled: true } });
    vi.mocked(api.getRoomAdaptive).mockResolvedValue(
      roomAdaptive({ cycle_types: { heat: learningType(), cool: adaptiveType() } })
    );
    await openEdit();
    await screen.findByTestId("adaptive-thresholds");
    expect(note()).toHaveTextContent("Adaptive vent control decides this for cooling now.");
    expect(ambientBox()).toBeEnabled();
    expect(screen.getByLabelText("When to apply")).toBeEnabled();
  });

  it("disables the controls when both cycle types are adaptive", async () => {
    setup({ thermoOn: true, room: { adaptive_vent_enabled: true } });
    vi.mocked(api.getRoomAdaptive).mockResolvedValue(
      roomAdaptive({ cycle_types: { heat: adaptiveType(), cool: adaptiveType() } })
    );
    await openEdit();
    await screen.findByTestId("adaptive-thresholds");
    expect(note()).toHaveTextContent(
      "Adaptive vent control decides this for heating and cooling now."
    );
    expect(ambientBox()).toBeDisabled();
    expect(screen.getByLabelText("When to apply")).toBeDisabled();

    // Turning the room's switch off hands pre-cool/pre-heat back.
    fireEvent.click(roomSwitch());
    expect(note()).toBeNull();
    expect(ambientBox()).toBeEnabled();
    expect(screen.getByLabelText("When to apply")).toBeEnabled();
  });

  it("adds no note while the thermostat's switch is off, even for a learned room", async () => {
    setup({ thermoOn: false, room: { adaptive_vent_enabled: true } });
    vi.mocked(api.getRoomAdaptive).mockResolvedValue(
      roomAdaptive({ cycle_types: { heat: adaptiveType(), cool: adaptiveType() } })
    );
    await openEdit();
    await screen.findByTestId("adaptive-thresholds");
    expect(note()).toBeNull();
    expect(ambientBox()).toBeEnabled();
  });

  it("adds no note while every cycle type is still learning", async () => {
    setup({ thermoOn: true, room: { adaptive_vent_enabled: true } });
    await openEdit();
    await screen.findByTestId("adaptive-thresholds");
    expect(note()).toBeNull();
  });
});

describe("Rooms — large temperature offset (#808)", () => {
  const warning = () => screen.queryByTestId("room-offset-warning");

  it("warns above 2°F in either direction, and not at it", async () => {
    setup();
    await openEdit();
    const offset = screen.getByLabelText(/Temperature offset/);
    expect(warning()).toBeNull();
    fireEvent.change(offset, { target: { value: "2" } });
    expect(warning()).toBeNull();
    fireEvent.change(offset, { target: { value: "2.5" } });
    expect(warning()).toHaveTextContent(OFFSET_WARNING);
    expect(screen.getByText(OFFSET_WARNING)).toBeInTheDocument();
    fireEvent.change(offset, { target: { value: "-3" } });
    expect(warning()).toHaveTextContent(OFFSET_WARNING);
    fireEvent.change(offset, { target: { value: "" } });
    expect(warning()).toBeNull();
  });

  it("compares in °F when the form holds °C", async () => {
    // 1.5 °F stored shows as 0.83 °C: no warning.
    setup({ room: { temp_offset: 1.5 } });
    await openEdit("C");
    const offset = screen.getByLabelText(/Temperature offset/) as HTMLInputElement;
    expect(offset.value).toBe("0.83");
    expect(warning()).toBeNull();
    // 1.11 °C = 2.0 °F: at the threshold, not above it.
    fireEvent.change(offset, { target: { value: "1.11" } });
    expect(warning()).toBeNull();
    // 1.2 °C = 2.16 °F: above it. A raw 1.2 would never pass a °F check.
    fireEvent.change(offset, { target: { value: "1.2" } });
    expect(warning()).toHaveTextContent(OFFSET_WARNING);
  });

  it("warns on load for a room already saved with a large offset", async () => {
    setup({ room: { temp_offset: 3 } });
    await openEdit();
    expect(warning()).toHaveTextContent(OFFSET_WARNING);
    expect(
      screen.getByText(/Sensor correction only: added to the room’s sensor reading/)
    ).toBeInTheDocument();
  });
});
