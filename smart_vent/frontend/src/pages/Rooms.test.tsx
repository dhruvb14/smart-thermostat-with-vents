// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect, vi, beforeEach } from "vitest"; // trigger CI
import { ecoThermostatDefaults, ecoRoomDefaults, makeHold } from "../testFixtures";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import Rooms from "./Rooms";
import * as api from "../api";
import { roomAdaptive } from "../adaptiveTestFixtures";
import { SystemContext, UnitContext, buildUnitContext } from "../contexts";

vi.mock("../api");

const mockThermostats: api.ThermostatConfig[] = [
  {
    thermostat_entity_id: "climate.test",
    name: "Test Thermostat",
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
    vacation_hvac_mode: "single" as const,
    vacation_safety_cycles: true,
    min_cycle_runtime_min: 0,
    min_cycle_offtime_min: 0,
    cooling_lockout_below_f: null,
    overflow_during_min_runtime: true,
    unavailable_abort_after_min: 5,
    ...ecoThermostatDefaults,
  },
];

const mockRooms: api.Room[] = [
  {
    id: "room-1",
    name: "Living Room",
    thermostat_entity_id: "climate.test",
    include_thermostat_sensor: false,
    presence_holdover_hours: 2,
    temp_offset: 0,
    deadband_override: null,
    system_wide_temp: 72,
    notes: "",
    ambient_suppression_enabled: false,
    ambient_suppression_mode: "any_presence",
    ambient_suppression_min_differential: 5,
    ambient_suppression_deadband: 2,
    ambient_suppression_off_schedule_window_min: 60,
    ...ecoRoomDefaults,
    sensors: [{ id: "s1", room_id: "room-1", entity_id: "sensor.temp" }],
    vents: [{ id: "v1", room_id: "room-1", entity_id: "cover.vent", control_method: "open_close" }],
    presence_sensors: [{ id: "p1", room_id: "room-1", entity_id: "binary_sensor.existing_motion" }],
  },
];

// The room page's leaky-vent check (#806): nothing to warn about by default.
const NO_LEAKS: api.VentLeaks = {
  room_id: "room-1",
  window_days: 14,
  min_events: 5,
  min_rate: 0.25,
  deadband_f: 0.5,
  counting_since: null,
  modes: [],
};

const mockSystem = {
  enabled: true,
  toggle: async () => {},
};

// File-level defaults for the mount fetches every describe below triggers but
// only some of them stub.
//
// `vi.mock("../api")` makes each export return `undefined`, and the Rooms page
// calls `.then()` on the result of these — so a describe that forgets one only
// survives because an EARLIER describe's `beforeEach` already installed an
// implementation (`vi.clearAllMocks()` clears call history, not implementations,
// so the leftover leaks forward). That made the file order-dependent: under
// `--sequence.shuffle` the "Celsius mode" block could run first and every test
// in it died with "Cannot read properties of undefined (reading 'then')".
//
// This runs before each describe's own `beforeEach`, so any block that wants
// different values still just overrides them.
beforeEach(() => {
  vi.mocked(api.getOutsideTempEntity).mockResolvedValue({
    entity_id: null,
    current_value: null,
  });
  vi.mocked(api.getEntityStates).mockResolvedValue({});
  vi.mocked(api.getHAEntities).mockResolvedValue([]);
  vi.mocked(api.getOverrides).mockResolvedValue([]);
  // The room form's adaptive thresholds (#808): nothing learned yet by default.
  vi.mocked(api.getRoomAdaptive).mockResolvedValue(roomAdaptive());
  vi.mocked(api.getVentLeaks).mockResolvedValue(NO_LEAKS);
});

describe("Rooms Page", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getRooms).mockResolvedValue(mockRooms);
    vi.mocked(api.getThermostats).mockResolvedValue(mockThermostats);
    vi.mocked(api.getRoom).mockImplementation((id: string) =>
      Promise.resolve(mockRooms.find((r) => r.id === id) as api.Room)
    );
    vi.mocked(api.getRoomActiveStatuses).mockResolvedValue({
      "room-1": {
        room_id: "room-1",
        source: "idle",
        target_temp: null,
        ends_in_seconds: null,
        override_respect_eco: null,
        presence_holdover_active: false,
        presence_suppressed: false,
        next_schedule_in_seconds: null,
        next_schedule_target: null,
        next_schedule_label: null,
      },
    });
    vi.mocked(api.getEntityStates).mockResolvedValue({
      "sensor.temp": { state: "72.5", numeric: 72.5, unit: "°F", attributes: {} },
      "cover.vent": {
        state: "open",
        numeric: null,
        unit: "",
        attributes: { current_position: 100 },
      },
    });
    vi.mocked(api.getHAEntities).mockResolvedValue([
      { entity_id: "sensor.another_temp", friendly_name: "Another Temp", state: "" },
      { entity_id: "cover.another_vent", friendly_name: "Another Vent", state: "" },
      { entity_id: "binary_sensor.motion", friendly_name: "Motion", state: "" },
    ]);
    // Default: an outside sensor is configured, so pre-cool/pre-heat is enabled.
    vi.mocked(api.getOutsideTempEntity).mockResolvedValue({
      entity_id: "sensor.outdoor",
      current_value: 80,
    });
  });

  it("renders the rooms list", async () => {
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    expect(await screen.findByText("Living Room")).toBeInTheDocument();
    expect(screen.getByText(/Test Thermostat/)).toBeInTheDocument();
    expect(await screen.findByText("72.5°F")).toBeInTheDocument();
  });

  it("shows validation error for empty room name", async () => {
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    const addBtn = await screen.findByText("+ Add room");
    fireEvent.click(addBtn);

    const createBtn = await screen.findByRole("button", { name: /Create room/i });
    fireEvent.click(createBtn);

    expect(await screen.findByText("Room name is required")).toBeInTheDocument();
  });

  it("shows validation error for negative holdover", async () => {
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    const addBtn = await screen.findByText("+ Add room");
    fireEvent.click(addBtn);

    await screen.findByText("New Room", { selector: ".page-title" });

    const nameInput = screen.getByLabelText(/Room name/i);
    fireEvent.change(nameInput, { target: { value: "New Room" } });

    const thermoSelect = screen.getByRole("combobox", { name: /Thermostat/i });
    fireEvent.change(thermoSelect, { target: { value: "climate.test" } });

    const holdoverInput = screen.getByLabelText(/Presence holdover/i);
    fireEvent.change(holdoverInput, { target: { value: "-1" } });

    const createBtn = screen.getByRole("button", { name: /Create room/i });
    fireEvent.click(createBtn);

    expect(await screen.findByText("Presence holdover must be >= 0")).toBeInTheDocument();
  });

  // Sanitized room-name uniqueness (#519). The backend enforces this too, but
  // the form checks it first so the user finds out while it is still in front
  // of them rather than via an API rejection.
  const openNewRoomForm = async () => {
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );
    fireEvent.click(await screen.findByText("+ Add room"));
    await screen.findByText("New Room", { selector: ".page-title" });
    fireEvent.change(screen.getByRole("combobox", { name: /Thermostat/i }), {
      target: { value: "climate.test" },
    });
  };

  it("rejects a room name that duplicates an existing one", async () => {
    await openNewRoomForm();
    fireEvent.change(screen.getByLabelText(/Room name/i), { target: { value: "Living Room" } });
    fireEvent.click(screen.getByRole("button", { name: /Create room/i }));

    expect(await screen.findByText(/Another room is already called/i)).toBeInTheDocument();
    expect(api.createRoom).not.toHaveBeenCalled();
  });

  it("rejects a name that only differs by case or punctuation", async () => {
    // The rule applies to the sanitized form, so these collide even though the
    // raw strings differ.
    await openNewRoomForm();
    fireEvent.change(screen.getByLabelText(/Room name/i), { target: { value: "living room!" } });
    fireEvent.click(screen.getByRole("button", { name: /Create room/i }));

    expect(await screen.findByText(/Another room is already called/i)).toBeInTheDocument();
    expect(api.createRoom).not.toHaveBeenCalled();
  });

  it("rejects a name with no letters or numbers", async () => {
    await openNewRoomForm();
    fireEvent.change(screen.getByLabelText(/Room name/i), { target: { value: "!!!" } });
    fireEvent.click(screen.getByRole("button", { name: /Create room/i }));

    expect(
      await screen.findByText(/must contain at least one letter or number/i)
    ).toBeInTheDocument();
    expect(api.createRoom).not.toHaveBeenCalled();
  });

  it("allows a name that stays distinct after sanitizing", async () => {
    // The rule must not over-reach: a space survives sanitization, so this is a
    // genuinely different topic segment from "Living Room".
    vi.mocked(api.createRoom).mockResolvedValue({
      id: "room-9",
      name: "Living Rooms",
      thermostat_entity_id: "climate.test",
    } as api.Room);
    await openNewRoomForm();
    fireEvent.change(screen.getByLabelText(/Room name/i), { target: { value: "Living Rooms" } });
    fireEvent.click(screen.getByRole("button", { name: /Create room/i }));

    await waitFor(() => expect(api.createRoom).toHaveBeenCalled());
  });

  it("successfully creates a room", async () => {
    vi.mocked(api.createRoom).mockResolvedValue({
      id: "room-2",
      name: "New Room",
      thermostat_entity_id: "climate.test",
    } as api.Room);

    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    const addBtn = await screen.findByText("+ Add room");
    fireEvent.click(addBtn);

    await screen.findByText("New Room", { selector: ".page-title" });

    const nameInput = screen.getByLabelText(/Room name/i);
    fireEvent.change(nameInput, { target: { value: "New Room" } });

    const thermoSelect = screen.getByRole("combobox", { name: /Thermostat/i });
    fireEvent.change(thermoSelect, { target: { value: "climate.test" } });

    const createBtn = screen.getByRole("button", { name: /Create room/i });
    fireEvent.click(createBtn);

    await waitFor(() => {
      expect(api.createRoom).toHaveBeenCalledWith(
        expect.objectContaining({
          name: "New Room",
          thermostat_entity_id: "climate.test",
        })
      );
    });
  });

  it("handles room editing", async () => {
    vi.mocked(api.updateRoom).mockResolvedValue({ ...mockRooms[0], name: "Edited Name" });

    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    const editBtn = await screen.findByRole("button", { name: /Settings/i });
    fireEvent.click(editBtn);

    const nameInput = screen.getByLabelText(/Room name/i);
    fireEvent.change(nameInput, { target: { value: "Edited Name" } });

    const saveBtn = screen.getByRole("button", { name: /Save changes/i });
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(api.updateRoom).toHaveBeenCalledWith(
        "room-1",
        expect.objectContaining({
          name: "Edited Name",
        })
      );
    });
  });

  it("handles room deletion", async () => {
    vi.mocked(api.deleteRoom).mockResolvedValue({ deleted: "room-1" });

    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    const deleteBtn = await screen.findByRole("button", { name: /Delete/i });
    fireEvent.click(deleteBtn);

    const dialog = await screen.findByTestId("confirm-dialog");
    expect(within(dialog).getByText(/Living Room/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));

    await waitFor(() => {
      expect(api.deleteRoom).toHaveBeenCalledWith("room-1");
    });
  });

  it("does not delete a room when the confirmation dialog is cancelled", async () => {
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    const deleteBtn = await screen.findByRole("button", { name: /Delete/i });
    fireEvent.click(deleteBtn);

    const dialog = await screen.findByTestId("confirm-dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

    expect(screen.queryByTestId("confirm-dialog")).not.toBeInTheDocument();
    expect(api.deleteRoom).not.toHaveBeenCalled();
  });

  it("navigates to configure view and manages entities", async () => {
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    const configBtn = await screen.findByRole("button", { name: /Configure sensors/i });
    fireEvent.click(configBtn);

    expect(await screen.findByText("Temperature Sensors")).toBeInTheDocument();

    // Add a sensor
    const sensorPicker = screen.getByPlaceholderText(/Search temperature sensors/i);
    fireEvent.focus(sensorPicker);
    fireEvent.change(sensorPicker, { target: { value: "another" } });
    const sensorOption = await screen.findByText("Another Temp");
    fireEvent.mouseDown(sensorOption);

    await waitFor(() => {
      expect(api.addSensor).toHaveBeenCalledWith("room-1", "sensor.another_temp");
    });

    // Remove a sensor — requires confirmation naming the entity
    const sensorSection = screen.getByText("Temperature Sensors").closest("div")?.parentElement;
    const removeSensorBtn = within(sensorSection!).getAllByTitle("Remove")[0];
    fireEvent.click(removeSensorBtn);
    let dialog = await screen.findByTestId("confirm-dialog");
    expect(within(dialog).getByText(/sensor\.temp/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove" }));
    await waitFor(() => {
      expect(api.removeSensor).toHaveBeenCalledWith("room-1", "sensor.temp");
    });

    // Test vent
    const testOpenBtn = screen.getByText("Test open");
    fireEvent.click(testOpenBtn);
    expect(api.testVent).toHaveBeenCalledWith("cover.vent", "open_close", "open");

    // Remove vent — requires confirmation naming the entity
    const ventSection = screen.getByText("Vents").closest("div")?.parentElement;
    const removeVentBtn = within(ventSection!).getAllByTitle("Remove")[0];
    fireEvent.click(removeVentBtn);
    dialog = await screen.findByTestId("confirm-dialog");
    expect(within(dialog).getByText(/cover\.vent/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove" }));
    await waitFor(() => {
      expect(api.removeVent).toHaveBeenCalledWith("room-1", "cover.vent");
    });

    // Remove a presence sensor — requires confirmation naming the entity
    const presenceSection = screen
      .getByText("Presence / Motion Sensors")
      .closest("div")?.parentElement;
    const removePresenceBtn = within(presenceSection!).getAllByTitle("Remove")[0];
    fireEvent.click(removePresenceBtn);
    dialog = await screen.findByTestId("confirm-dialog");
    expect(within(dialog).getByText(/binary_sensor\.existing_motion/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove" }));
    await waitFor(() => {
      expect(api.removePresence).toHaveBeenCalledWith("room-1", "binary_sensor.existing_motion");
    });
  });

  it("does not remove sensor, vent, or presence sensor when confirmation is cancelled", async () => {
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: /Configure sensors/i }));
    expect(await screen.findByText("Temperature Sensors")).toBeInTheDocument();

    const sensorSection = screen.getByText("Temperature Sensors").closest("div")?.parentElement;
    fireEvent.click(within(sensorSection!).getAllByTitle("Remove")[0]);
    let dialog = await screen.findByTestId("confirm-dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByTestId("confirm-dialog")).not.toBeInTheDocument());

    const ventSection = screen.getByText("Vents").closest("div")?.parentElement;
    fireEvent.click(within(ventSection!).getAllByTitle("Remove")[0]);
    dialog = await screen.findByTestId("confirm-dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByTestId("confirm-dialog")).not.toBeInTheDocument());

    const presenceSection = screen
      .getByText("Presence / Motion Sensors")
      .closest("div")?.parentElement;
    fireEvent.click(within(presenceSection!).getAllByTitle("Remove")[0]);
    dialog = await screen.findByTestId("confirm-dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

    expect(api.removeSensor).not.toHaveBeenCalled();
    expect(api.removeVent).not.toHaveBeenCalled();
    expect(api.removePresence).not.toHaveBeenCalled();
  });

  it("changes a vent's control method in the configure view", async () => {
    vi.mocked(api.updateVentControlMethod).mockResolvedValue({
      updated: true,
      control_method: "set_position",
    });
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: /Configure sensors/i }));
    await screen.findByText("Vents");

    const methodSelect = screen.getByDisplayValue(/Open \/ close/i);
    fireEvent.change(methodSelect, { target: { value: "set_position" } });

    await waitFor(() => {
      expect(api.updateVentControlMethod).toHaveBeenCalledWith(
        "room-1",
        "cover.vent",
        "set_position"
      );
    });
  });

  it("reports a failure when changing the vent control method errors", async () => {
    vi.mocked(api.updateVentControlMethod).mockRejectedValue(new Error("nope"));
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: /Configure sensors/i }));
    await screen.findByText("Vents");

    const methodSelect = screen.getByDisplayValue(/Open \/ close/i) as HTMLSelectElement;
    fireEvent.change(methodSelect, { target: { value: "toggle" } });

    expect(await screen.findByText(/Save failed: nope/i)).toBeInTheDocument();
    // The optimistic selection is rolled back to what the server still holds —
    // otherwise the row would claim a control method that was never saved.
    expect(methodSelect.value).toBe("open_close");
  });

  it("runs the vent close test in the configure view", async () => {
    vi.mocked(api.testVent).mockResolvedValue({ ok: true });
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: /Configure sensors/i }));
    fireEvent.click(await screen.findByText("Test close"));

    expect(api.testVent).toHaveBeenCalledWith("cover.vent", "open_close", "close");
    expect(await screen.findByText(/Close command accepted/i)).toBeInTheDocument();
  });

  it("adds a presence sensor from the configure view", async () => {
    vi.mocked(api.addPresence).mockResolvedValue({
      id: "p1",
      room_id: "room-1",
      entity_id: "binary_sensor.motion",
    });
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: /Configure sensors/i }));
    const picker = await screen.findByPlaceholderText(/Search motion\/presence sensors/i);
    fireEvent.focus(picker);
    fireEvent.change(picker, { target: { value: "Motion" } });
    fireEvent.mouseDown(await screen.findByText("Motion"));

    await waitFor(() => {
      expect(api.addPresence).toHaveBeenCalledWith("room-1", "binary_sensor.motion");
    });
  });

  it("edits room settings from the configure view, exercising every field", async () => {
    vi.mocked(api.updateRoom).mockResolvedValue(mockRooms[0]);
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: /Configure sensors/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Edit settings/i }));

    fireEvent.change(screen.getByLabelText(/Room name/i), { target: { value: "Renamed" } });
    fireEvent.change(screen.getByLabelText(/Presence holdover/i), { target: { value: "3" } });
    fireEvent.click(screen.getByLabelText(/Include thermostat's built-in sensor/i));
    fireEvent.change(screen.getByLabelText(/Temperature offset/i), { target: { value: "2" } });
    fireEvent.change(screen.getByLabelText(/Deadband override/i), { target: { value: "1.5" } });
    fireEvent.change(screen.getByLabelText(/Notes/i), { target: { value: "hello" } });

    fireEvent.click(screen.getByRole("button", { name: /Save changes/i }));

    await waitFor(() => {
      expect(api.updateRoom).toHaveBeenCalledWith(
        "room-1",
        expect.objectContaining({
          name: "Renamed",
          presence_holdover_hours: 3,
          include_thermostat_sensor: true,
          deadband_override: 1.5,
          notes: "hello",
        })
      );
    });
  });

  it("sends null deadband_override when the field is left blank (inherit)", async () => {
    vi.mocked(api.updateRoom).mockResolvedValue(mockRooms[0]);
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: /Configure sensors/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Edit settings/i }));

    // mockRooms[0] has no deadband_override → the field renders blank and the
    // payload carries null so the room keeps inheriting the thermostat deadband.
    fireEvent.click(screen.getByRole("button", { name: /Save changes/i }));

    await waitFor(() => {
      expect(api.updateRoom).toHaveBeenCalledWith(
        "room-1",
        expect.objectContaining({ deadband_override: null })
      );
    });
  });

  it("clears an existing override back to null when the field is emptied", async () => {
    // The user's "changed my mind" flow: a room that already HAS an override,
    // opened on the settings page (field pre-populated), cleared, saved → null.
    const roomWithOverride = { ...mockRooms[0], deadband_override: 1.5 };
    vi.mocked(api.getRooms).mockResolvedValue([roomWithOverride]);
    vi.mocked(api.getRoom).mockResolvedValue(roomWithOverride);
    vi.mocked(api.updateRoom).mockResolvedValue(roomWithOverride);
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: /Configure sensors/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Edit settings/i }));

    // Field initialises with the stored override (1.5°F → "1.5" in °F mode).
    const overrideInput = screen.getByLabelText(/Deadband override/i) as HTMLInputElement;
    expect(overrideInput.value).toBe("1.5");

    // Clear it and save — no validation error, payload carries null.
    fireEvent.change(overrideInput, { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: /Save changes/i }));

    await waitFor(() => {
      expect(api.updateRoom).toHaveBeenCalledWith(
        "room-1",
        expect.objectContaining({ deadband_override: null })
      );
    });
  });

  it("returns to the room list with the back button", async () => {
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: /Configure sensors/i }));
    fireEvent.click(await screen.findByRole("button", { name: /All rooms/i }));

    // Back on the list view: the "+ Add room" button is present again
    expect(await screen.findByText("+ Add room")).toBeInTheDocument();
  });

  it("closes the settings page via Cancel without saving", async () => {
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: /Settings/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Cancel/i }));

    await waitFor(() => {
      expect(screen.queryByLabelText(/Room name/i)).not.toBeInTheDocument();
    });
    expect(api.updateRoom).not.toHaveBeenCalled();
  });
});

describe("Rooms Page — Celsius mode", () => {
  const renderInCelsius = () =>
    render(
      <UnitContext.Provider value={buildUnitContext("C")}>
        <SystemContext.Provider value={mockSystem}>
          <Rooms />
        </SystemContext.Provider>
      </UnitContext.Provider>
    );

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getRooms).mockResolvedValue(mockRooms);
    vi.mocked(api.getThermostats).mockResolvedValue(mockThermostats);
    vi.mocked(api.getRoom).mockImplementation((id: string) =>
      Promise.resolve(mockRooms.find((r) => r.id === id) as api.Room)
    );
    vi.mocked(api.getRoomActiveStatuses).mockResolvedValue({
      "room-1": {
        room_id: "room-1",
        source: "idle",
        target_temp: null,
        ends_in_seconds: null,
        override_respect_eco: null,
        presence_holdover_active: false,
        presence_suppressed: false,
        next_schedule_in_seconds: null,
        next_schedule_target: null,
        next_schedule_label: null,
      },
    });
    vi.mocked(api.getEntityStates).mockResolvedValue({
      "sensor.temp": { state: "72.5", numeric: 72.5, unit: "°F", attributes: {} },
      "cover.vent": {
        state: "open",
        numeric: null,
        unit: "",
        attributes: { current_position: 100 },
      },
    });
    vi.mocked(api.getHAEntities).mockResolvedValue([]);
  });

  it("keeps a stored 10°F deadband editable in °C instead of wedging the room (#521)", async () => {
    // 10 °F is the documented maximum and the backend accepts it inclusively,
    // but toDisplayDelta(10) is 5.56, which converts back to 10.01 and is
    // refused. Unclamped, the field shows 5.56 in a control capped at 5.55 and
    // every save on the room is rejected — citing a field never touched.
    vi.mocked(api.getRooms).mockResolvedValue([{ ...mockRooms[0], deadband_override: 10 }]);
    vi.mocked(api.getRoom).mockResolvedValue({
      ...mockRooms[0],
      deadband_override: 10,
    } as api.Room);
    renderInCelsius();
    fireEvent.click(await screen.findByRole("button", { name: /Settings/i }));

    const input = screen.getByLabelText(/Deadband override/i);
    expect(input).toHaveValue(5.55);
    expect(input).toHaveAttribute("max", "5.55");
  });

  it("advertises °C bounds the backend accepts (#521)", async () => {
    // toDisplay(40) is 4.4 °C → 39.92 °F, which the backend refuses, so the
    // form must state 4.5 as its minimum rather than the number it cannot save.
    renderInCelsius();
    fireEvent.click(await screen.findByRole("button", { name: /Settings/i }));

    const temp = screen.getByLabelText(/Presence-triggered temperature/i);
    fireEvent.change(temp, { target: { value: "4.4" } });
    fireEvent.click(screen.getByRole("button", { name: /^Save/i }));

    expect(await screen.findByText(/4\.5°C and 32\.2°C/)).toBeInTheDocument();
    expect(api.updateRoom).not.toHaveBeenCalled();
  });

  it("displays live sensor avgTemp converted to °C on room card", async () => {
    // sensor.temp numeric=72.5°F → fmtTemp(72.5) in °C = "22.5°C"
    renderInCelsius();
    expect(await screen.findByText("22.5°C")).toBeInTheDocument();
  });

  it("shows presence temp and offset labels in °C on the settings page", async () => {
    renderInCelsius();
    const editBtn = await screen.findByRole("button", { name: /Settings/i });
    fireEvent.click(editBtn);

    expect(screen.getByText(/Presence-triggered temperature \(°C\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Temperature offset \(°C\)/i)).toBeInTheDocument();
  });

  it("pre-populates system_wide_temp input in °C on the settings page", async () => {
    // mockRooms[0].system_wide_temp = 72°F → toDisplay(72) = 22.2°C
    renderInCelsius();
    const editBtn = await screen.findByRole("button", { name: /Settings/i });
    fireEvent.click(editBtn);

    const sysTempInput = screen.getByLabelText(
      /Presence-triggered temperature/i
    ) as HTMLInputElement;
    expect(parseFloat(sysTempInput.value)).toBeCloseTo(22.2, 1);
  });

  it("sends the user's raw °C system_wide_temp when updating room (#231)", async () => {
    vi.mocked(api.updateRoom).mockResolvedValue({ ...mockRooms[0], system_wide_temp: 71.6 });

    renderInCelsius();
    const editBtn = await screen.findByRole("button", { name: /Settings/i });
    fireEvent.click(editBtn);

    const sysTempInput = screen.getByLabelText(/Presence-triggered temperature/i);
    // Frontend sends display value as-is; backend's _to_f converts °C → °F.
    fireEvent.change(sysTempInput, { target: { value: "22" } });

    fireEvent.click(screen.getByRole("button", { name: /Save changes/i }));

    await waitFor(() => {
      expect(api.updateRoom).toHaveBeenCalledWith(
        "room-1",
        expect.objectContaining({ system_wide_temp: 22 })
      );
    });
  });

  it("sends the user's raw °C deadband_override when updating room (#231)", async () => {
    vi.mocked(api.updateRoom).mockResolvedValue(mockRooms[0]);

    renderInCelsius();
    const editBtn = await screen.findByRole("button", { name: /Settings/i });
    fireEvent.click(editBtn);

    // deadband_override is a delta: the frontend sends the display value as-is
    // and the backend's _delta_to_f converts °C → °F. Asserting the raw value
    // guards against the #231 double-conversion.
    fireEvent.change(screen.getByLabelText(/Deadband override/i), { target: { value: "1" } });

    fireEvent.click(screen.getByRole("button", { name: /Save changes/i }));

    await waitFor(() => {
      expect(api.updateRoom).toHaveBeenCalledWith(
        "room-1",
        expect.objectContaining({ deadband_override: 1 })
      );
    });
  });

  it("sends the user's raw °C eco override fields when updating room (#231, #417)", async () => {
    // eco_cooling_outdoor_threshold is absolute (would wrongly become 86°F if
    // pre-converted); eco_cooling_max_drift is a delta (would wrongly become
    // 3.6°F). Both must arrive as the raw °C number the user typed — the
    // backend's _to_f / _delta_to_f do the conversion at the write boundary.
    vi.mocked(api.updateRoom).mockResolvedValue(mockRooms[0]);

    renderInCelsius();
    const editBtn = await screen.findByRole("button", { name: /Settings/i });
    fireEvent.click(editBtn);

    fireEvent.change(screen.getByLabelText(/Cooling.*outdoor threshold/i), {
      target: { value: "30" },
    });
    fireEvent.change(screen.getByLabelText(/Cooling.*max drift/i), {
      target: { value: "2" },
    });

    fireEvent.click(screen.getByRole("button", { name: /Save changes/i }));

    await waitFor(() => {
      expect(api.updateRoom).toHaveBeenCalled();
    });
    const [, payload] = vi.mocked(api.updateRoom).mock.calls[0];
    expect(payload.eco_cooling_outdoor_threshold).toBe(30);
    expect(payload.eco_cooling_outdoor_threshold).not.toBe(86);
    expect(payload.eco_cooling_max_drift).toBe(2);
    expect(payload.eco_cooling_max_drift).not.toBe(3.6);
  });

  it("sends the user's raw °C ambient-suppression fields when updating room (#231, #417)", async () => {
    // ambient_suppression_min_differential and ambient_suppression_deadband
    // are both deltas — a pre-converted °F payload would send 3.6 instead of
    // the raw 2 the user typed. The checkbox needs an outside sensor to enable.
    vi.mocked(api.getOutsideTempEntity).mockResolvedValue({
      entity_id: "sensor.outdoor",
      current_value: 80,
    });
    vi.mocked(api.updateRoom).mockResolvedValue(mockRooms[0]);

    renderInCelsius();
    const editBtn = await screen.findByRole("button", { name: /Settings/i });
    fireEvent.click(editBtn);

    const ambientCheckbox = (await screen.findByLabelText(
      /Skip presence heating\/cooling/i
    )) as HTMLInputElement;
    await waitFor(() => expect(ambientCheckbox).not.toBeDisabled());
    fireEvent.click(ambientCheckbox);

    fireEvent.change(screen.getByLabelText(/Minimum outside difference \(°C\)/i), {
      target: { value: "2" },
    });
    fireEvent.change(screen.getByLabelText(/Widened deadband \(°C\)/i), {
      target: { value: "2" },
    });

    fireEvent.click(screen.getByRole("button", { name: /Save changes/i }));

    await waitFor(() => {
      expect(api.updateRoom).toHaveBeenCalled();
    });
    const [, payload] = vi.mocked(api.updateRoom).mock.calls[0];
    expect(payload.ambient_suppression_min_differential).toBe(2);
    expect(payload.ambient_suppression_min_differential).not.toBe(3.6);
    expect(payload.ambient_suppression_deadband).toBe(2);
    expect(payload.ambient_suppression_deadband).not.toBe(3.6);
  });
});

describe("Rooms Page — Clear presence button", () => {
  const activePresenceStatus: api.RoomActiveStatus = {
    room_id: "room-1",
    source: "presence",
    target_temp: 72,
    ends_in_seconds: 3600,
    override_respect_eco: null,
    presence_holdover_active: true,
    presence_suppressed: false,
    next_schedule_in_seconds: null,
    next_schedule_target: null,
    next_schedule_label: null,
  };

  const idleStatus: api.RoomActiveStatus = {
    room_id: "room-1",
    source: "idle",
    target_temp: null,
    ends_in_seconds: null,
    override_respect_eco: null,
    presence_holdover_active: false,
    presence_suppressed: false,
    next_schedule_in_seconds: null,
    next_schedule_target: null,
    next_schedule_label: null,
  };

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getRooms).mockResolvedValue(mockRooms);
    vi.mocked(api.getThermostats).mockResolvedValue(mockThermostats);
    vi.mocked(api.getRoom).mockImplementation((id: string) =>
      Promise.resolve(mockRooms.find((r) => r.id === id) as api.Room)
    );
    vi.mocked(api.getEntityStates).mockResolvedValue({});
    vi.mocked(api.getHAEntities).mockResolvedValue([]);
  });

  it("shows Clear presence button when presence_holdover_active is true", async () => {
    vi.mocked(api.getRoomActiveStatuses).mockResolvedValue({ "room-1": activePresenceStatus });

    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    expect(await screen.findByRole("button", { name: /Clear presence/i })).toBeInTheDocument();
  });

  it("does not show Clear presence button when presence_holdover_active is false", async () => {
    vi.mocked(api.getRoomActiveStatuses).mockResolvedValue({ "room-1": idleStatus });

    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    await screen.findByText("Living Room");
    expect(screen.queryByRole("button", { name: /Clear presence/i })).not.toBeInTheDocument();
  });

  it("explains a cleared-but-still-occupied room via the suppression hint (#439)", async () => {
    // Presence was cleared while the occupancy sensor still reads on: no
    // presence demand (source idle, no Clear button), but the hint tells the
    // user why instead of the page looking self-contradictory.
    vi.mocked(api.getRoomActiveStatuses).mockResolvedValue({
      "room-1": { ...idleStatus, presence_suppressed: true },
    });

    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    expect(
      await screen.findByText(/presence cleared — ignored until the room empties/i)
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Clear presence/i })).not.toBeInTheDocument();
  });

  it("does not show the suppression hint when presence is not suppressed", async () => {
    vi.mocked(api.getRoomActiveStatuses).mockResolvedValue({ "room-1": idleStatus });

    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    await screen.findByText("Living Room");
    expect(screen.queryByText(/ignored until the room empties/i)).not.toBeInTheDocument();
  });

  it("calls clearPresenceHoldover and refreshes statuses on click", async () => {
    vi.mocked(api.getRoomActiveStatuses).mockResolvedValue({ "room-1": activePresenceStatus });
    vi.mocked(api.clearPresenceHoldover).mockResolvedValue(undefined);

    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    const btn = await screen.findByRole("button", { name: /Clear presence/i });
    fireEvent.click(btn);

    await waitFor(() => {
      expect(api.clearPresenceHoldover).toHaveBeenCalledWith("room-1");
    });
    // Status refresh triggered — getRoomActiveStatuses called a second time
    await waitFor(() => {
      expect(api.getRoomActiveStatuses).toHaveBeenCalledTimes(2);
    });
  });

  it("shows a stale-sensor badge on the room card when the API reports one (Issue #211)", async () => {
    vi.mocked(api.getSensorHealth).mockResolvedValue({
      stale_after_min: 30,
      rooms: [
        {
          room_id: "room-1",
          room_name: "Living Room",
          thermostat_entity_id: "climate.test",
          ignored_sensors: [],
          stale_sensors: [{ entity_id: "sensor.dead_battery", age_seconds: 7200, reason: "stale" }],
        },
      ],
    });
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );
    const badge = await screen.findByTestId("stale-badge-room-1");
    expect(badge).toHaveTextContent("1 stale sensor");
    // Title attribute carries the per-sensor detail used by browsers as a tooltip.
    expect(badge.getAttribute("title")).toContain("sensor.dead_battery");
  });

  // -------------------------------------------------------------------------
  // Ambient-aware presence suppression / pre-cool (Issue #248, Phase 4)
  // -------------------------------------------------------------------------

  const openNewRoom = async () => {
    fireEvent.click(await screen.findByText("+ Add room"));
    await screen.findByText("New Room", { selector: ".page-title" });
  };

  it("reveals pre-cool/pre-heat controls with worked examples when enabled", async () => {
    vi.mocked(api.getOutsideTempEntity).mockResolvedValue({
      entity_id: "sensor.outdoor",
      current_value: 80,
    });
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );
    await openNewRoom();

    const toggle = await screen.findByLabelText(/pre-cool \/ pre-heat/i);
    await waitFor(() => expect(toggle).not.toBeDisabled());
    fireEvent.click(toggle);

    // The minimum-differential field carries a concrete worked example.
    expect(screen.getByText(/only skips heating when it is at least/i)).toBeInTheDocument();
    // The widened-deadband control and mode select are revealed.
    expect(screen.getByLabelText(/Widened deadband/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/When to apply/i)).toBeInTheDocument();
  });

  it("disables pre-cool/pre-heat without an outside sensor", async () => {
    vi.mocked(api.getOutsideTempEntity).mockResolvedValue({
      entity_id: null,
      current_value: null,
    });
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );
    await openNewRoom();

    const toggle = await screen.findByLabelText(/pre-cool \/ pre-heat/i);
    await waitFor(() => expect(toggle).toBeDisabled());
    expect(screen.getByText(/Add an outside temperature sensor/i)).toBeInTheDocument();
  });

  it("blocks a widened deadband below the thermostat deadband", async () => {
    vi.mocked(api.getOutsideTempEntity).mockResolvedValue({
      entity_id: "sensor.outdoor",
      current_value: 80,
    });
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );
    await openNewRoom();

    fireEvent.change(screen.getByLabelText(/Room name/i), { target: { value: "X" } });
    fireEvent.change(screen.getByRole("combobox", { name: /Thermostat/i }), {
      target: { value: "climate.test" },
    });

    const toggle = await screen.findByLabelText(/pre-cool \/ pre-heat/i);
    await waitFor(() => expect(toggle).not.toBeDisabled());
    fireEvent.click(toggle);

    // Thermostat deadband is 0.5°F; 0.1 is below it -> blocked before any POST.
    fireEvent.change(screen.getByLabelText(/Widened deadband/i), { target: { value: "0.1" } });
    fireEvent.click(screen.getByRole("button", { name: /Create room/i }));

    expect(
      await screen.findByText(/widened deadband must be at least the thermostat's deadband/i)
    ).toBeInTheDocument();
    expect(api.createRoom).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------
// Temporary holds on the room card (Issue #576)
// ---------------------------------------------------------------------------
describe("Rooms Page — temporary holds (#576)", () => {
  const overrideStatus: api.RoomActiveStatus = {
    room_id: "room-1",
    source: "override",
    target_temp: 75,
    ends_in_seconds: 5400,
    override_respect_eco: false,
    presence_holdover_active: false,
    presence_suppressed: false,
    next_schedule_in_seconds: null,
    next_schedule_target: null,
    next_schedule_label: null,
  };

  const idleStatus: api.RoomActiveStatus = {
    ...overrideStatus,
    source: "idle",
    target_temp: null,
    ends_in_seconds: null,
    override_respect_eco: null,
  };

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getRooms).mockResolvedValue(mockRooms);
    vi.mocked(api.getThermostats).mockResolvedValue(mockThermostats);
    vi.mocked(api.getRoom).mockImplementation((id: string) =>
      Promise.resolve(mockRooms.find((r) => r.id === id) as api.Room)
    );
    vi.mocked(api.getRoomActiveStatuses).mockResolvedValue({ "room-1": overrideStatus });
    vi.mocked(api.getOverrides).mockResolvedValue([makeHold()]);
    vi.mocked(api.getEntityStates).mockResolvedValue({});
    vi.mocked(api.getHAEntities).mockResolvedValue([]);
  });

  it("shows via Override with the Eco tag and the hold controls", async () => {
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    expect(await screen.findByText("via Override")).toBeInTheDocument();
    // The default hold runs to its exact target — Eco never adjusts it (#419).
    expect(screen.getByText("ignores Eco")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Cancel hold/i })).toBeInTheDocument();
    // The bottom-row button flips from "Hold" to "Manage hold" for a held room.
    expect(screen.getByRole("button", { name: "Manage hold" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Hold" })).not.toBeInTheDocument();
  });

  it("labels an Eco-opted-in hold as relaxable", async () => {
    vi.mocked(api.getRoomActiveStatuses).mockResolvedValue({
      "room-1": { ...overrideStatus, override_respect_eco: true },
    });

    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    expect(await screen.findByText("Eco may relax")).toBeInTheDocument();
    expect(screen.queryByText("ignores Eco")).not.toBeInTheDocument();
  });

  it("cancels the hold from the status row and refetches statuses + holds", async () => {
    vi.mocked(api.clearOverride).mockResolvedValue({});

    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: /Cancel hold/i }));

    await waitFor(() => {
      expect(api.clearOverride).toHaveBeenCalledWith("room-1");
    });
    // Both the active statuses and the holds list refresh after cancelling.
    await waitFor(() => {
      expect(api.getRoomActiveStatuses).toHaveBeenCalledTimes(2);
      expect(api.getOverrides).toHaveBeenCalledTimes(2);
    });
  });

  it("offers the Hold button on an idle room and opens the modal scoped to it", async () => {
    vi.mocked(api.getRoomActiveStatuses).mockResolvedValue({ "room-1": idleStatus });
    vi.mocked(api.getOverrides).mockResolvedValue([]);

    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: "Hold" }));

    expect(screen.getByTestId("hold-modal")).toBeInTheDocument();
    expect(screen.getByText("Set temporary hold")).toBeInTheDocument();
    // Scoped to the card it was opened from.
    expect(screen.getByLabelText("Room")).toHaveValue("room-1");

    // Close puts the page back without any API call.
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByTestId("hold-modal")).not.toBeInTheDocument();
    expect(api.setOverride).not.toHaveBeenCalled();
  });

  it("opens the modal in replace mode from Manage hold", async () => {
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: "Manage hold" }));

    expect(screen.getByTestId("hold-modal")).toBeInTheDocument();
    // The modal knows about the live hold, so it offers replace + cancel.
    expect(screen.getByText("Temporary hold active")).toBeInTheDocument();
    expect(screen.getByTestId("hold-modal-cancel-hold")).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Eco Mode per-room override (Issue #404)
// ---------------------------------------------------------------------------
describe("Rooms Page — Eco Mode override (#404)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getRooms).mockResolvedValue(mockRooms);
    vi.mocked(api.getThermostats).mockResolvedValue(mockThermostats);
    vi.mocked(api.getRoom).mockImplementation((id: string) =>
      Promise.resolve(mockRooms.find((r) => r.id === id) as api.Room)
    );
    vi.mocked(api.getRoomActiveStatuses).mockResolvedValue({
      "room-1": {
        room_id: "room-1",
        source: "idle",
        target_temp: null,
        ends_in_seconds: null,
        override_respect_eco: null,
        presence_holdover_active: false,
        presence_suppressed: false,
        next_schedule_in_seconds: null,
        next_schedule_target: null,
        next_schedule_label: null,
      },
    });
    vi.mocked(api.getEntityStates).mockResolvedValue({});
    vi.mocked(api.getHAEntities).mockResolvedValue([]);
    // Default: an outside sensor is configured so the "On" option is available.
    vi.mocked(api.getOutsideTempEntity).mockResolvedValue({
      entity_id: "sensor.outdoor",
      current_value: 80,
    });
  });

  it("initializes tri-state enable and per-field overrides from an existing room, then saves them", async () => {
    // A room that forces Eco on and overrides two fields (one absolute, one
    // delta). Exercises the eco state-init branches and the payload builder.
    const ecoRoom: api.Room = {
      ...mockRooms[0],
      eco_mode_enabled: true,
      eco_cooling_outdoor_threshold: 90,
      eco_cooling_max_drift: 6,
    };
    vi.mocked(api.getRooms).mockResolvedValue([ecoRoom]);
    vi.mocked(api.getRoom).mockResolvedValue(ecoRoom);
    vi.mocked(api.updateRoom).mockResolvedValue(ecoRoom);

    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: /Settings/i }));

    // Tri-state enable initialised to "On for this room".
    const ecoSelect = screen.getByLabelText(/^Eco Mode$/) as HTMLSelectElement;
    expect(ecoSelect.value).toBe("on");

    // Wait for the outside-sensor probe to resolve so the save-time guard
    // (Eco on requires a sensor) does not block this legitimate save.
    const onOption = within(ecoSelect).getByRole("option", {
      name: /On for this room/i,
    }) as HTMLOptionElement;
    await waitFor(() => expect(onOption).not.toBeDisabled());

    // Per-field overrides initialised in display units (°F here).
    const threshInput = screen.getByLabelText(/Cooling.*outdoor threshold/i) as HTMLInputElement;
    expect(threshInput.value).toBe("90");
    const driftInput = screen.getByLabelText(/Cooling.*max drift/i) as HTMLInputElement;
    expect(driftInput.value).toBe("6");

    // Fields left blank inherit the thermostat — the placeholder echoes the
    // inherited value (heating threshold defaults to 40°F).
    const heatThresh = screen.getByLabelText(/Heating.*outdoor threshold/i) as HTMLInputElement;
    expect(heatThresh.value).toBe("");
    expect(heatThresh.placeholder).toMatch(/Inherit \(40°F\)/);

    // The worked example renders because a thermostat is selected.
    expect(screen.getByTestId("eco-worked-example")).toBeInTheDocument();

    // Edit an override field (covers the eco onChange handler).
    fireEvent.change(driftInput, { target: { value: "5" } });

    fireEvent.click(screen.getByRole("button", { name: /Save changes/i }));
    await waitFor(() => {
      expect(api.updateRoom).toHaveBeenCalledWith(
        "room-1",
        expect.objectContaining({
          eco_mode_enabled: true,
          eco_cooling_outdoor_threshold: 90,
          eco_cooling_max_drift: 5,
          // Untouched fields stay null (inherit the thermostat).
          eco_heating_outdoor_threshold: null,
        })
      );
    });
  });

  it("initializes to Off for a room that opts out, and saves the tri-state as false", async () => {
    const offRoom: api.Room = { ...mockRooms[0], eco_mode_enabled: false };
    vi.mocked(api.getRooms).mockResolvedValue([offRoom]);
    vi.mocked(api.getRoom).mockResolvedValue(offRoom);
    vi.mocked(api.updateRoom).mockResolvedValue(offRoom);

    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: /Settings/i }));
    const ecoSelect = screen.getByLabelText(/^Eco Mode$/) as HTMLSelectElement;
    expect(ecoSelect.value).toBe("off");

    fireEvent.click(screen.getByRole("button", { name: /Save changes/i }));
    await waitFor(() => {
      expect(api.updateRoom).toHaveBeenCalledWith(
        "room-1",
        expect.objectContaining({ eco_mode_enabled: false })
      );
    });
  });

  // The third leg of the tri-state, and the one that matters most: "inherit"
  // must POST `null`, not `false`. Both non-null values mean "this room has
  // decided for itself", so collapsing inherit to false silently opts every
  // room out of the thermostat's Eco toggle — and neither the "on" nor the
  // "off" case above can see it, since both assert a non-null value.
  it("saves the inherit tri-state as null rather than false (#404)", async () => {
    const inheritRoom: api.Room = { ...mockRooms[0], eco_mode_enabled: null };
    vi.mocked(api.getRooms).mockResolvedValue([inheritRoom]);
    vi.mocked(api.getRoom).mockResolvedValue(inheritRoom);
    vi.mocked(api.updateRoom).mockResolvedValue(inheritRoom);

    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: /Settings/i }));
    const ecoSelect = screen.getByLabelText(/^Eco Mode$/) as HTMLSelectElement;
    expect(ecoSelect.value).toBe("inherit");

    fireEvent.click(screen.getByRole("button", { name: /Save changes/i }));
    await waitFor(() => expect(api.updateRoom).toHaveBeenCalled());
    const [, payload] = vi.mocked(api.updateRoom).mock.calls[0];
    // Explicitly null — `toBeNull` rather than a falsy check, because `false`
    // is exactly the wrong value this guards against.
    expect(payload.eco_mode_enabled).toBeNull();
  });

  // Returning to inherit from an explicit choice is the path an operator takes
  // to hand a room back to the thermostat; it must clear to null too.
  it("clears an explicit Off back to null when switched to inherit (#404)", async () => {
    const offRoom: api.Room = { ...mockRooms[0], eco_mode_enabled: false };
    vi.mocked(api.getRooms).mockResolvedValue([offRoom]);
    vi.mocked(api.getRoom).mockResolvedValue(offRoom);
    vi.mocked(api.updateRoom).mockResolvedValue(offRoom);

    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: /Settings/i }));
    const ecoSelect = screen.getByLabelText(/^Eco Mode$/) as HTMLSelectElement;
    expect(ecoSelect.value).toBe("off");
    fireEvent.change(ecoSelect, { target: { value: "inherit" } });

    fireEvent.click(screen.getByRole("button", { name: /Save changes/i }));
    await waitFor(() => expect(api.updateRoom).toHaveBeenCalled());
    const [, payload] = vi.mocked(api.updateRoom).mock.calls[0];
    expect(payload.eco_mode_enabled).toBeNull();
  });

  it("blocks forcing Eco on without an outside-temperature sensor and shows the hint", async () => {
    vi.mocked(api.getOutsideTempEntity).mockResolvedValue({
      entity_id: null,
      current_value: null,
    });
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByText("+ Add room"));
    await screen.findByText("New Room", { selector: ".page-title" });

    fireEvent.change(screen.getByLabelText(/Room name/i), { target: { value: "Den" } });
    fireEvent.change(screen.getByRole("combobox", { name: /Thermostat/i }), {
      target: { value: "climate.test" },
    });

    // The gating hint is shown when no sensor is configured.
    expect(screen.getByText(/PirateWeather/i)).toBeInTheDocument();

    // Force "on" (the option is disabled in the UI, but the save still guards).
    const ecoSelect = screen.getByLabelText(/^Eco Mode$/) as HTMLSelectElement;
    fireEvent.change(ecoSelect, { target: { value: "on" } });

    fireEvent.click(screen.getByRole("button", { name: /Create room/i }));

    expect(await screen.findByText(/before forcing Eco on for this room/i)).toBeInTheDocument();
    expect(api.createRoom).not.toHaveBeenCalled();
  });

  it("falls back to a neutral worked example when the thermostat carries no eco values", async () => {
    // A thermostat whose eco fields are all null: the inherited values resolve
    // to null so the placeholders read plain "Inherit" and the worked example
    // uses the 0 fallback rather than crashing.
    const bareThermo = {
      ...mockThermostats[0],
      thermostat_entity_id: "climate.bare",
      name: "Bare HVAC",
      eco_cooling_outdoor_threshold: null,
      eco_cooling_full_drift_temp: null,
      eco_cooling_max_drift: null,
      eco_heating_outdoor_threshold: null,
      eco_heating_full_drift_temp: null,
      eco_heating_max_drift: null,
      eco_hysteresis_band: null,
    } as unknown as api.ThermostatConfig;
    const bareRoom: api.Room = { ...mockRooms[0], thermostat_entity_id: "climate.bare" };
    vi.mocked(api.getThermostats).mockResolvedValue([bareThermo]);
    vi.mocked(api.getRooms).mockResolvedValue([bareRoom]);
    vi.mocked(api.getRoom).mockResolvedValue(bareRoom);

    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

    fireEvent.click(await screen.findByRole("button", { name: /Settings/i }));

    // Placeholder is a plain "Inherit" — no inherited value to echo.
    const threshInput = screen.getByLabelText(/Cooling.*outdoor threshold/i) as HTMLInputElement;
    expect(threshInput.placeholder).toBe("Inherit");

    // The worked example still renders (a thermostat is selected).
    expect(screen.getByTestId("eco-worked-example")).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Non-temperature sensors on a room's temperature list (Issue #782)
// ---------------------------------------------------------------------------
describe("Rooms Page: non-temperature sensors (#782)", () => {
  const den: api.Room = {
    ...mockRooms[0],
    sensors: [
      { id: "s1", room_id: "room-1", entity_id: "sensor.temp" },
      { id: "s2", room_id: "room-1", entity_id: "sensor.den_humidity" },
    ],
  };
  const humidity: api.IgnoredSensor = {
    entity_id: "sensor.den_humidity",
    reason: "not_temperature",
    device_class: "humidity",
    unit: "%",
    detail: "measures humidity in %",
  };
  const healthWith = (ignored: api.IgnoredSensor[]): api.SensorHealth => ({
    stale_after_min: 30,
    rooms: ignored.length
      ? [
          {
            room_id: "room-1",
            room_name: "Living Room",
            thermostat_entity_id: "climate.test",
            stale_sensors: [],
            ignored_sensors: ignored,
          },
        ]
      : [],
  });

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getRooms).mockResolvedValue([den]);
    vi.mocked(api.getRoom).mockResolvedValue(den);
    vi.mocked(api.getThermostats).mockResolvedValue(mockThermostats);
    vi.mocked(api.getRoomActiveStatuses).mockResolvedValue({});
    vi.mocked(api.getEntityStates).mockResolvedValue({
      "sensor.temp": { state: "72", numeric: 72, unit: "°F", attributes: {} },
      "sensor.den_humidity": { state: "44", numeric: 44, unit: "%", attributes: {} },
    });
    vi.mocked(api.getSensorHealth).mockResolvedValue(healthWith([humidity]));
    vi.mocked(api.getHAEntities).mockResolvedValue([]);
  });

  const renderRooms = () =>
    render(
      <SystemContext.Provider value={mockSystem}>
        <Rooms />
      </SystemContext.Provider>
    );

  it("leaves the ignored sensor out of the card's temperature and badges it", async () => {
    renderRooms();
    const badge = await screen.findByTestId("ignored-badge-room-1");
    expect(badge).toHaveTextContent("1 sensor ignored");
    expect(badge.getAttribute("title")).toBe("sensor.den_humidity: measures humidity in %");
    // 72 °F, not (72 + 44) / 2 = 58 °F.
    expect(await screen.findByText("72.0°F")).toBeInTheDocument();
    expect(screen.queryByText("58.0°F")).not.toBeInTheDocument();
  });

  it("pluralises the badge", async () => {
    vi.mocked(api.getSensorHealth).mockResolvedValue(
      healthWith([humidity, { ...humidity, entity_id: "sensor.den_battery" }])
    );
    renderRooms();
    expect(await screen.findByTestId("ignored-badge-room-1")).toHaveTextContent(
      "2 sensors ignored"
    );
  });

  it("marks the sensor in the configure view, offers only temperature sensors, and rechecks after removal", async () => {
    const changed = vi.fn();
    window.addEventListener("plenum-room-sensors-changed", changed);
    renderRooms();
    fireEvent.click(await screen.findByRole("button", { name: /Configure sensors/i }));

    const tag = await screen.findByTestId("ignored-sensor-sensor.den_humidity");
    expect(tag).toHaveTextContent("⚠ ignored: measures humidity in %");
    expect(tag.getAttribute("title")).toBe(
      "Not a temperature sensor: it measures humidity in %. Left out of the room temperature."
    );
    expect(api.getHAEntities).toHaveBeenCalledWith("sensor", {
      hasAttribute: undefined,
      excludeIcon: undefined,
      deviceClass: undefined,
      temperatureSensor: true,
    });

    vi.mocked(api.getSensorHealth).mockResolvedValue(healthWith([]));
    vi.mocked(api.removeSensor).mockResolvedValue(undefined as never);
    fireEvent.click(within(tag).getByTitle("Remove"));
    fireEvent.click(await screen.findByRole("button", { name: "Remove" }));

    await waitFor(() =>
      expect(api.removeSensor).toHaveBeenCalledWith("room-1", "sensor.den_humidity")
    );
    await waitFor(() =>
      expect(screen.queryByTestId("ignored-sensor-sensor.den_humidity")).toBeNull()
    );
    expect(changed).toHaveBeenCalled();
    window.removeEventListener("plenum-room-sensors-changed", changed);
  });

  it("shows the backend's reason when an add is refused", async () => {
    vi.mocked(api.getHAEntities).mockResolvedValue([
      { entity_id: "sensor.den_power", friendly_name: "Den Power", state: "" },
    ]);
    vi.mocked(api.addSensor).mockRejectedValue(
      new Error("sensor.den_power is not a temperature sensor: it reports in W, not °F or °C.")
    );
    renderRooms();
    fireEvent.click(await screen.findByRole("button", { name: /Configure sensors/i }));
    const picker = await screen.findByPlaceholderText(/Search temperature sensors/i);
    fireEvent.focus(picker);
    fireEvent.change(picker, { target: { value: "power" } });
    fireEvent.mouseDown(await screen.findByText("Den Power"));

    expect(await screen.findByTestId("room-configure-error")).toHaveTextContent(
      "sensor.den_power is not a temperature sensor: it reports in W, not °F or °C."
    );
  });

  it("still opens the configure view when the health check fails", async () => {
    vi.mocked(api.getSensorHealth).mockRejectedValue(new Error("network blip"));
    vi.mocked(api.addSensor).mockRejectedValue("plain string failure");
    vi.mocked(api.getHAEntities).mockResolvedValue([
      { entity_id: "sensor.x", friendly_name: "X Temp", state: "" },
    ]);
    renderRooms();
    fireEvent.click(await screen.findByRole("button", { name: /Configure sensors/i }));
    expect(await screen.findByText("Temperature Sensors")).toBeInTheDocument();
    expect(screen.queryByTestId("ignored-sensor-sensor.den_humidity")).toBeNull();
    const picker = screen.getByPlaceholderText(/Search temperature sensors/i);
    fireEvent.focus(picker);
    fireEvent.change(picker, { target: { value: "X" } });
    fireEvent.mouseDown(await screen.findByText("X Temp"));
    expect(await screen.findByTestId("room-configure-error")).toHaveTextContent(
      "plain string failure"
    );
  });
});
