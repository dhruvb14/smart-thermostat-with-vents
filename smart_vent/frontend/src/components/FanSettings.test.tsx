// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect, vi, beforeEach } from "vitest";
import { useState } from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import FanSettings from "./FanSettings";
import * as api from "../api";
import { TimeZoneContext, UnitContext, buildTimeZoneContext, buildUnitContext } from "../contexts";

vi.mock("../api");

const ENTITY = "climate.upstairs";

/** The fan fields at the backend's defaults (models.py ThermostatConfig). */
const FAN_DEFAULTS = {
  fan_purge_heat_min: 0,
  fan_purge_cool_min: 0,
  fan_purge_max_humidity: 60,
  fan_circulation_min: 0,
  fan_circulation_idle_min: 60,
  fan_circulation_quiet_start: null,
  fan_circulation_quiet_end: null,
  fan_circulation_in_vacation: false,
  fan_on_mode: null,
};

/** The latest form the component handed back through setForm. */
let latest: api.ThermostatConfig;

function Harness({
  initial,
  lockoutSectionId,
}: {
  initial: Partial<api.ThermostatConfig>;
  lockoutSectionId?: string;
}) {
  const [form, setForm] = useState(
    () => ({ thermostat_entity_id: ENTITY, ...initial }) as api.ThermostatConfig
  );
  latest = form;
  return (
    <FanSettings
      entityId={ENTITY}
      form={form}
      setForm={setForm}
      lockoutSectionId={lockoutSectionId}
    />
  );
}

const renderFan = async (
  initial: Partial<api.ThermostatConfig> = FAN_DEFAULTS,
  { unit = "F", lockoutSectionId }: { unit?: "F" | "C"; lockoutSectionId?: string } = {}
) => {
  const view = render(
    <UnitContext.Provider value={buildUnitContext(unit)}>
      <TimeZoneContext.Provider value={buildTimeZoneContext("America/New_York")}>
        <Harness initial={initial} lockoutSectionId={lockoutSectionId} />
      </TimeZoneContext.Provider>
    </UnitContext.Provider>
  );
  await act(async () => {});
  return view;
};

const field = (suffix: string) =>
  document.getElementById(`thermo-${ENTITY}-fan-${suffix}`) as HTMLInputElement;

const reports = (attributes: Record<string, unknown>) =>
  vi.mocked(api.getEntityStates).mockResolvedValue({
    [ENTITY]: { state: "heat", numeric: null, unit: "", attributes },
  });

/** Answer each getEntityStates call per entity: the thermostat plus `others`. */
const live = (
  attributes: Record<string, unknown>,
  others: Record<string, api.EntityState | null>
) =>
  vi.mocked(api.getEntityStates).mockImplementation(async (ids) => {
    const all: Record<string, api.EntityState | null> = {
      [ENTITY]: { state: "heat", numeric: null, unit: "", attributes },
      ...others,
    };
    return Object.fromEntries(ids.map((i) => [i, all[i] ?? null]));
  });

const SENSOR = "sensor.hall_humidity";
const SWITCH = "switch.hvac_fan";
const humidityAt = (value: number | null): api.EntityState => ({
  state: value === null ? "unavailable" : String(value),
  numeric: value,
  unit: "%",
  attributes: { device_class: "humidity" },
});
const switchAt = (state: string): api.EntityState => ({
  state,
  numeric: null,
  unit: "",
  attributes: {},
});

/** Type into an EntityPicker and pick the option showing `entityId`. */
const pick = async (input: HTMLInputElement, entityId: string) => {
  fireEvent.focus(input);
  fireEvent.change(input, { target: { value: entityId } });
  fireEvent.mouseDown(await screen.findByText(entityId));
  await act(async () => {});
};

beforeEach(() => {
  vi.clearAllMocks();
  reports({ fan_modes: ["on", "auto"], fan_mode: "auto" });
  vi.mocked(api.getHAEntities).mockResolvedValue([
    { entity_id: SENSOR, state: "48", friendly_name: "Hall humidity" },
    { entity_id: SWITCH, state: "off", friendly_name: "HVAC fan" },
  ]);
});

describe("FanSettings (#779) — inputs", () => {
  it("shows the defaults, with the dependent inputs off until their feature is on", async () => {
    await renderFan();
    expect(api.getEntityStates).toHaveBeenCalledWith([ENTITY]);
    expect(field("heat").value).toBe("0");
    expect(field("cool").value).toBe("0");
    expect(field("humidity").value).toBe("60");
    expect(field("circulation").value).toBe("0");
    expect(field("idle").value).toBe("60");
    expect(field("humidity")).toBeDisabled();
    expect(field("idle")).toBeDisabled();
    expect(field("quiet-start")).toBeDisabled();
    expect(field("quiet-end")).toBeDisabled();
    expect(field("vacation")).toBeDisabled();
    // A thermostat with an "on" mode and nothing configured has nothing to say.
    expect(screen.queryByTestId("fan-notice")).not.toBeInTheDocument();
  });

  it("stores what is typed, unconverted, and enables the dependent inputs", async () => {
    await renderFan();
    fireEvent.change(field("heat"), { target: { value: "5" } });
    fireEvent.change(field("cool"), { target: { value: "4" } });
    fireEvent.change(field("circulation"), { target: { value: "10" } });
    fireEvent.change(field("idle"), { target: { value: "90" } });
    expect(latest.fan_purge_heat_min).toBe(5);
    expect(latest.fan_purge_cool_min).toBe(4);
    expect(latest.fan_circulation_min).toBe(10);
    expect(latest.fan_circulation_idle_min).toBe(90);
    expect(field("humidity")).toBeEnabled();
    expect(field("idle")).toBeEnabled();
    expect(field("vacation")).toBeEnabled();
  });

  it("shows a cleared minutes input as empty and keeps NaN for Save to refuse", async () => {
    await renderFan({ ...FAN_DEFAULTS, fan_purge_heat_min: 5 });
    fireEvent.change(field("heat"), { target: { value: "" } });
    expect(latest.fan_purge_heat_min).toBeNaN();
    expect(field("heat").value).toBe("");
  });

  it("treats a blank humidity limit as no limit", async () => {
    await renderFan({ ...FAN_DEFAULTS, fan_purge_cool_min: 5 });
    fireEvent.change(field("humidity"), { target: { value: "" } });
    expect(latest.fan_purge_max_humidity).toBeNull();
    expect(field("humidity").value).toBe("");
    expect(field("humidity")).toHaveAttribute("placeholder", "No limit");
    fireEvent.change(field("humidity"), { target: { value: "55" } });
    expect(latest.fan_purge_max_humidity).toBe(55);
  });

  it("shows the backend default humidity limit when an older backend sends none", async () => {
    const older: Partial<api.ThermostatConfig> = { ...FAN_DEFAULTS };
    delete older.fan_purge_max_humidity;
    await renderFan(older);
    expect(field("humidity").value).toBe("60");
  });

  it("sets and clears the quiet hours", async () => {
    await renderFan({ ...FAN_DEFAULTS, fan_circulation_min: 10 });
    expect(screen.queryByRole("button", { name: "No quiet hours" })).not.toBeInTheDocument();
    fireEvent.change(field("quiet-start"), { target: { value: "22:00" } });
    fireEvent.change(field("quiet-end"), { target: { value: "07:00" } });
    expect(latest.fan_circulation_quiet_start).toBe("22:00");
    expect(latest.fan_circulation_quiet_end).toBe("07:00");
    fireEvent.click(screen.getByRole("button", { name: "No quiet hours" }));
    expect(latest.fan_circulation_quiet_start).toBeNull();
    expect(latest.fan_circulation_quiet_end).toBeNull();
    // A cleared time input sends null, not "".
    fireEvent.change(field("quiet-start"), { target: { value: "23:00" } });
    fireEvent.change(field("quiet-start"), { target: { value: "" } });
    expect(latest.fan_circulation_quiet_start).toBeNull();
    fireEvent.change(field("quiet-end"), { target: { value: "06:30" } });
    fireEvent.change(field("quiet-end"), { target: { value: "" } });
    expect(latest.fan_circulation_quiet_end).toBeNull();
  });

  it("says the quiet hours are house time", async () => {
    await renderFan();
    expect(screen.getByRole("button", { name: /Times are in E[SD]T/ })).toBeInTheDocument();
  });

  it("toggles circulation during vacation", async () => {
    await renderFan({ ...FAN_DEFAULTS, fan_circulation_min: 10 });
    fireEvent.click(field("vacation"));
    expect(latest.fan_circulation_in_vacation).toBe(true);
  });

  it("falls back to off and the default idle time for fields an older backend omits", async () => {
    await renderFan({});
    expect(field("heat").value).toBe("0");
    expect(field("idle").value).toBe("60");
    expect(field("vacation")).not.toBeChecked();
    expect(field("quiet-start").value).toBe("");
  });
});

describe("FanSettings (#779) — fan mode", () => {
  it("lists the thermostat's fan modes after Auto-detect", async () => {
    await renderFan();
    const select = field("mode") as unknown as HTMLSelectElement;
    const options = within(select)
      .getAllByRole("option")
      .map((o) => [o.getAttribute("value"), o.textContent]);
    expect(options).toEqual([
      ["", "Auto-detect (on)"],
      ["on", "on"],
      ["auto", "auto"],
    ]);
    fireEvent.change(select, { target: { value: "on" } });
    expect(latest.fan_on_mode).toBe("on");
    fireEvent.change(select, { target: { value: "" } });
    expect(latest.fan_on_mode).toBeNull();
  });

  it("names the mode auto-detect will use, whatever its case", async () => {
    reports({ fan_modes: ["On", "Auto"] });
    await renderFan();
    expect(screen.getByRole("option", { name: "Auto-detect (On)" })).toBeInTheDocument();
    expect(screen.queryByTestId("fan-notice")).not.toBeInTheDocument();
  });

  it("asks for a mode when the thermostat has none called on", async () => {
    reports({ fan_modes: ["low", "high", "auto"] });
    await renderFan();
    expect(screen.getByTestId("fan-notice")).toHaveTextContent(
      'This thermostat has no fan mode called "on" (it reports low, high, auto). Pick the mode that runs its fan below.'
    );
  });

  it("keeps a saved mode the thermostat no longer reports, and says so", async () => {
    await renderFan({ ...FAN_DEFAULTS, fan_on_mode: "turbo" });
    expect(screen.getByRole("option", { name: "turbo (not reported)" })).toBeInTheDocument();
    expect((field("mode") as unknown as HTMLSelectElement).value).toBe("turbo");
    expect(screen.getByTestId("fan-notice")).toHaveTextContent(
      'This thermostat does not report the fan mode "turbo", so fan runs wait until it does. Pick another mode below.'
    );
  });

  it("does not repeat a saved mode the thermostat does report", async () => {
    await renderFan({ ...FAN_DEFAULTS, fan_on_mode: "on" });
    expect(screen.getAllByRole("option", { name: "on" })).toHaveLength(1);
    expect(screen.queryByTestId("fan-notice")).not.toBeInTheDocument();
  });
});

describe("FanSettings (#779) — what the thermostat reports", () => {
  it("says plainly when the thermostat reports no fan modes", async () => {
    reports({});
    await renderFan();
    const notice = screen.getByTestId("fan-notice");
    expect(notice).toHaveTextContent(
      "Home Assistant reports no fan modes for this thermostat, so Plenum cannot run its fan through it. Pick a switch that runs the fan below, or these settings do nothing."
    );
    // Nothing is switched on, so it is a hint, not a warning.
    expect(notice).toHaveClass("form-hint");
  });

  it("turns that note into a warning once a fan feature is on", async () => {
    reports({ fan_modes: "on" });
    await renderFan({ ...FAN_DEFAULTS, fan_circulation_min: 10 });
    expect(screen.getByRole("alert")).toHaveTextContent(/reports no fan modes/);
  });

  it("ignores fan modes that are not text", async () => {
    reports({ fan_modes: [1, "", null, "auto"] });
    await renderFan();
    expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Auto-detect (on)",
      "auto",
    ]);
  });

  it("treats an entity Home Assistant does not know as reporting nothing", async () => {
    vi.mocked(api.getEntityStates).mockResolvedValue({ [ENTITY]: null });
    await renderFan();
    expect(screen.getByTestId("fan-notice")).toHaveTextContent(/reports no fan modes/);
  });

  it("says when the fan modes could not be read", async () => {
    vi.mocked(api.getEntityStates).mockRejectedValue(new Error("HA down"));
    await renderFan({ ...FAN_DEFAULTS, fan_on_mode: "on" });
    expect(screen.getByTestId("fan-notice")).toHaveTextContent(
      "Couldn't read this thermostat's fan modes from Home Assistant, so the fan mode list only shows the saved choice."
    );
    expect(screen.getByRole("option", { name: "on (not reported)" })).toBeInTheDocument();
  });

  it("shows the indoor humidity the thermostat reads, to help pick a limit", async () => {
    reports({ fan_modes: ["on", "auto"], current_humidity: 41.6 });
    await renderFan();
    expect(screen.getByTestId("fan-humidity-now")).toHaveTextContent(
      "This thermostat reads 42% indoor humidity right now."
    );
  });

  it("shows no humidity line when the reading is not a number", async () => {
    reports({ fan_modes: ["on", "auto"], current_humidity: "42" });
    await renderFan();
    expect(screen.queryByTestId("fan-humidity-now")).not.toBeInTheDocument();
  });

  it("drops a read that lands after the settings were closed", async () => {
    let resolve!: (v: Record<string, api.EntityState | null>) => void;
    let reject!: (e: Error) => void;
    vi.mocked(api.getEntityStates)
      .mockReturnValueOnce(new Promise((r) => (resolve = r)))
      .mockReturnValueOnce(new Promise((_r, j) => (reject = j)));
    const first = await renderFan();
    first.unmount();
    const second = await renderFan();
    second.unmount();
    await act(async () => {
      resolve({ [ENTITY]: { state: "heat", numeric: null, unit: "", attributes: {} } });
      reject(new Error("late"));
    });
    // Nothing was rendered, so nothing could be written; no React warning either.
    expect(screen.queryByTestId("fan-settings-group")).not.toBeInTheDocument();
  });
});

describe("FanSettings (#779) — humidity sensor", () => {
  it("reads the thermostat until a sensor is picked, and only offers humidity sensors", async () => {
    await renderFan({ ...FAN_DEFAULTS, fan_purge_cool_min: 5 });
    expect(api.getHAEntities).toHaveBeenCalledWith("sensor", {
      hasAttribute: undefined,
      excludeIcon: undefined,
      deviceClass: "humidity",
    });
    const input = field("humidity-sensor");
    expect(input).toHaveAttribute("placeholder", "The thermostat (search for a sensor)");
    expect(input).toBeEnabled();
    expect(latest.fan_humidity_entity_id ?? null).toBeNull();
  });

  it("is off until the fan runs after cooling", async () => {
    await renderFan();
    expect(field("humidity-sensor")).toBeDisabled();
  });

  it("picks a sensor, shows its reading and goes back to the thermostat", async () => {
    live({ fan_modes: ["on", "auto"], current_humidity: 44 }, { [SENSOR]: humidityAt(51.4) });
    await renderFan({ ...FAN_DEFAULTS, fan_purge_cool_min: 5 });
    expect(screen.getByTestId("fan-humidity-now")).toHaveTextContent(
      "This thermostat reads 44% indoor humidity right now."
    );
    await pick(field("humidity-sensor"), SENSOR);
    expect(latest.fan_humidity_entity_id).toBe(SENSOR);
    expect(screen.getByTestId("fan-humidity-sensor")).toHaveTextContent(SENSOR);
    expect(screen.getByTestId("fan-humidity-sensor-now")).toHaveTextContent(
      `${SENSOR} reads 51% right now.`
    );
    // The thermostat's own reading is no longer what the limit uses.
    expect(screen.queryByTestId("fan-humidity-now")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Use the thermostat" }));
    expect(latest.fan_humidity_entity_id).toBeNull();
    expect(screen.queryByTestId("fan-humidity-sensor-now")).not.toBeInTheDocument();
    expect(screen.getByTestId("fan-humidity-now")).toBeInTheDocument();
  });

  it("warns when a picked sensor has no reading", async () => {
    live({ fan_modes: ["on", "auto"] }, { [SENSOR]: humidityAt(null) });
    await renderFan({ ...FAN_DEFAULTS, fan_purge_cool_min: 5, fan_humidity_entity_id: SENSOR });
    expect(screen.getByTestId("fan-humidity-sensor-now")).toHaveTextContent(
      `Home Assistant has no reading from ${SENSOR} right now. The fan does not run after cooling until it reports.`
    );
  });

  it("treats a failed read of the sensor as no reading", async () => {
    vi.mocked(api.getEntityStates).mockImplementation(async (ids) => {
      if (ids[0] === SENSOR) throw new Error("HA down");
      return { [ENTITY]: { state: "heat", numeric: null, unit: "", attributes: {} } };
    });
    await renderFan({ ...FAN_DEFAULTS, fan_purge_cool_min: 5, fan_humidity_entity_id: SENSOR });
    expect(screen.getByTestId("fan-humidity-sensor-now")).toHaveTextContent(
      `Home Assistant has no reading from ${SENSOR} right now.`
    );
  });

  it("never shows an earlier sensor's reading against a new pick", async () => {
    let resolveSecond!: (v: Record<string, api.EntityState | null>) => void;
    vi.mocked(api.getEntityStates).mockImplementation((ids) => {
      if (ids[0] === "sensor.second") return new Promise((r) => (resolveSecond = r));
      return Promise.resolve({
        [ENTITY]: { state: "heat", numeric: null, unit: "", attributes: {} },
        [SENSOR]: humidityAt(48),
      });
    });
    vi.mocked(api.getHAEntities).mockResolvedValue([
      { entity_id: "sensor.second", state: "50", friendly_name: "Second" },
    ]);
    await renderFan({ ...FAN_DEFAULTS, fan_purge_cool_min: 5, fan_humidity_entity_id: SENSOR });
    expect(screen.getByTestId("fan-humidity-sensor-now")).toHaveTextContent(`${SENSOR} reads 48%`);
    fireEvent.click(screen.getByRole("button", { name: "Use the thermostat" }));
    await pick(field("humidity-sensor"), "sensor.second");
    expect(screen.queryByTestId("fan-humidity-sensor-now")).not.toBeInTheDocument();
    await act(async () => resolveSecond({ "sensor.second": humidityAt(50) }));
    expect(screen.getByTestId("fan-humidity-sensor-now")).toHaveTextContent(
      "sensor.second reads 50% right now."
    );
  });

  it("drops a sensor read that lands after the settings were closed", async () => {
    let resolve!: (v: Record<string, api.EntityState | null>) => void;
    let reject!: (e: Error) => void;
    const pending = [
      new Promise<Record<string, api.EntityState | null>>((r) => (resolve = r)),
      new Promise<Record<string, api.EntityState | null>>((_r, j) => (reject = j)),
    ];
    vi.mocked(api.getEntityStates).mockImplementation((ids) =>
      ids[0] === SENSOR ? pending.shift()! : Promise.resolve({ [ENTITY]: null })
    );
    for (let i = 0; i < 2; i++) {
      const view = await renderFan({ ...FAN_DEFAULTS, fan_humidity_entity_id: SENSOR });
      view.unmount();
    }
    await act(async () => {
      resolve({ [SENSOR]: humidityAt(48) });
      reject(new Error("late"));
    });
    expect(screen.queryByTestId("fan-humidity-sensor-now")).not.toBeInTheDocument();
  });

  it("warns when the limit has nothing to read", async () => {
    reports({ fan_modes: ["on", "auto"] });
    await renderFan({ ...FAN_DEFAULTS, fan_purge_cool_min: 5 });
    expect(screen.getByTestId("fan-humidity-missing")).toHaveTextContent(
      "This thermostat reports no humidity, so the 60% limit does nothing and the fan runs after cooling whatever the humidity. Pick a humidity sensor below to use the limit."
    );
  });

  it.each([
    ["the fan does not run after cooling", { fan_purge_cool_min: 0 }],
    ["there is no limit", { fan_purge_cool_min: 5, fan_purge_max_humidity: null }],
    ["a sensor is picked", { fan_purge_cool_min: 5, fan_humidity_entity_id: SENSOR }],
  ])("does not warn about missing humidity when %s", async (_why, fields) => {
    live({ fan_modes: ["on", "auto"] }, { [SENSOR]: humidityAt(48) });
    await renderFan({ ...FAN_DEFAULTS, ...fields });
    expect(screen.queryByTestId("fan-humidity-missing")).not.toBeInTheDocument();
  });

  it("does not warn before the thermostat has been read", async () => {
    vi.mocked(api.getEntityStates).mockReturnValue(new Promise(() => {}));
    await renderFan({ ...FAN_DEFAULTS, fan_purge_cool_min: 5 });
    expect(screen.queryByTestId("fan-humidity-missing")).not.toBeInTheDocument();
  });
});

describe("FanSettings (#779) — the thermostat's own fan program", () => {
  it("says so when the thermostat already runs its fan every hour", async () => {
    reports({ fan_modes: ["on", "auto"], fan_min_on_time: 20 });
    await renderFan();
    expect(screen.getByTestId("fan-min-on-time")).toHaveTextContent(
      "This thermostat already runs its fan 20 minutes an hour on its own (its Fan Min On Time setting). Plenum counts those runs as fan time, so circulation here rarely starts; set one of the two to 0 so it is clear which one runs the fan."
    );
  });

  it.each([0, "20", null])("says nothing for a Fan Min On Time of %s", async (value) => {
    reports({ fan_modes: ["on", "auto"], fan_min_on_time: value });
    await renderFan();
    expect(screen.queryByTestId("fan-min-on-time")).not.toBeInTheDocument();
  });
});

describe("FanSettings (#779) — fan switch", () => {
  it("uses the fan mode until a switch is picked, and offers switches, fans and helpers", async () => {
    await renderFan();
    expect(api.getHAEntities).toHaveBeenCalledWith("switch,fan,input_boolean", {
      hasAttribute: undefined,
      excludeIcon: undefined,
      deviceClass: undefined,
    });
    expect(field("switch")).toHaveAttribute("placeholder", "None (search to pick a switch)");
    expect(field("mode")).toBeEnabled();
    expect(screen.queryByTestId("fan-switch-now")).not.toBeInTheDocument();
  });

  it("picks a switch, shows its state and goes back to the fan mode", async () => {
    live({ fan_modes: ["on", "auto"] }, { [SWITCH]: switchAt("off") });
    await renderFan({ ...FAN_DEFAULTS, fan_circulation_min: 10 });
    await pick(field("switch"), SWITCH);
    expect(latest.fan_entity_id).toBe(SWITCH);
    expect(screen.getByTestId("fan-switch")).toHaveTextContent(SWITCH);
    expect(screen.getByTestId("fan-switch-now")).toHaveTextContent(`${SWITCH} is off right now.`);
    // The fan mode no longer applies.
    expect(field("mode")).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "Use the fan mode" }));
    expect(latest.fan_entity_id).toBeNull();
    expect(field("mode")).toBeEnabled();
    expect(screen.queryByTestId("fan-switch-now")).not.toBeInTheDocument();
  });

  it("shows a switch that is on", async () => {
    live({ fan_modes: ["on", "auto"] }, { [SWITCH]: switchAt("on") });
    await renderFan({ ...FAN_DEFAULTS, fan_entity_id: SWITCH });
    expect(screen.getByTestId("fan-switch-now")).toHaveTextContent(`${SWITCH} is on right now.`);
  });

  it.each([
    ["unavailable", switchAt("unavailable")],
    ["unknown to Home Assistant", null],
  ])("says fan runs wait while the switch is %s", async (_why, state) => {
    live({ fan_modes: ["on", "auto"] }, { [SWITCH]: state });
    await renderFan({ ...FAN_DEFAULTS, fan_entity_id: SWITCH });
    expect(screen.getByTestId("fan-switch-now")).toHaveTextContent(
      `Home Assistant has no state for ${SWITCH} right now, so fan runs wait until it reports.`
    );
  });

  it("drops the fan mode notices once a switch runs the fan", async () => {
    live({}, { [SWITCH]: switchAt("off") });
    await renderFan({ ...FAN_DEFAULTS, fan_circulation_min: 10 });
    expect(screen.getByTestId("fan-notice")).toHaveTextContent(/Pick a switch that runs the fan/);
    await pick(field("switch"), SWITCH);
    expect(screen.queryByTestId("fan-notice")).not.toBeInTheDocument();
  });

  it("does not warn that the fan modes could not be read while a switch runs the fan", async () => {
    vi.mocked(api.getEntityStates).mockRejectedValue(new Error("HA down"));
    await renderFan({ ...FAN_DEFAULTS, fan_entity_id: SWITCH });
    expect(screen.queryByTestId("fan-notice")).not.toBeInTheDocument();
  });
});

/** The lockout fan fields at the backend's defaults, as the form holds them
 * in °F (the page converts the drop with toDisplayDelta). */
const LOCKOUT_DEFAULTS = {
  ...FAN_DEFAULTS,
  fan_lockout_cooling_enabled: false,
  fan_lockout_cooling_check_min: 10,
  fan_lockout_cooling_min_drop: 0.3,
  fan_lockout_cooling_trial_min: 20,
  fan_lockout_cooling_backoff_min: 60,
  cooling_lockout_below_f: 36,
};

describe("FanSettings (#805) — fan cooling during the cooling lockout", () => {
  it("shows the defaults, all off until ticked", async () => {
    await renderFan(LOCKOUT_DEFAULTS);
    expect(field("lockout").checked).toBe(false);
    expect(field("lockout-check").value).toBe("10");
    expect(field("lockout-drop").value).toBe("0.3");
    expect(field("lockout-trial").value).toBe("20");
    expect(field("lockout-backoff").value).toBe("60");
    for (const suffix of ["lockout-check", "lockout-drop", "lockout-trial", "lockout-backoff"]) {
      expect(field(suffix)).toBeDisabled();
    }
    expect(screen.getByText("Rooms must drop at least (°F)")).toBeInTheDocument();
    expect(screen.queryByTestId("fan-lockout-no-lockout")).not.toBeInTheDocument();
  });

  it("stores what is typed, the drop unconverted, once ticked", async () => {
    await renderFan(LOCKOUT_DEFAULTS, { unit: "C" });
    fireEvent.click(field("lockout"));
    expect(latest.fan_lockout_cooling_enabled).toBe(true);
    fireEvent.change(field("lockout-check"), { target: { value: "8" } });
    fireEvent.change(field("lockout-drop"), { target: { value: "0.5" } });
    fireEvent.change(field("lockout-trial"), { target: { value: "25" } });
    fireEvent.change(field("lockout-backoff"), { target: { value: "30" } });
    expect(latest.fan_lockout_cooling_check_min).toBe(8);
    expect(latest.fan_lockout_cooling_min_drop).toBe(0.5);
    expect(latest.fan_lockout_cooling_trial_min).toBe(25);
    expect(latest.fan_lockout_cooling_backoff_min).toBe(30);
    expect(screen.getByText("Rooms must drop at least (°C)")).toBeInTheDocument();
    fireEvent.change(field("lockout-drop"), { target: { value: "" } });
    expect(field("lockout-drop").value).toBe("");
    expect(latest.fan_lockout_cooling_min_drop).toBeNaN();
  });

  it.each([
    ["F", "0.5°F"],
    ["C", "0.28°C"],
  ] as const)("names the warming limit in the display unit (%s)", async (unit, rise) => {
    await renderFan(LOCKOUT_DEFAULTS, { unit });
    expect(
      screen.getByText((_, el) =>
        Boolean(
          el?.classList.contains("more-hint-body") &&
          el.textContent?.includes(`warms ${rise} above the lowest it read`) &&
          el.textContent.includes("with no limit")
        )
      )
    ).toBeInTheDocument();
  });

  it("shows the default drop in the display unit when an older backend sends none", async () => {
    await renderFan(FAN_DEFAULTS, { unit: "C" });
    expect(field("lockout-drop").value).toBe("0.17");
    expect(field("lockout-check").value).toBe("10");
    expect(field("lockout-trial").value).toBe("20");
    expect(field("lockout-backoff").value).toBe("60");
  });

  it("warns when the cooling lockout itself is off", async () => {
    await renderFan({ ...LOCKOUT_DEFAULTS, cooling_lockout_below_f: null });
    expect(screen.queryByTestId("fan-lockout-no-lockout")).not.toBeInTheDocument();
    fireEvent.click(field("lockout"));
    expect(screen.getByTestId("fan-lockout-no-lockout")).toHaveTextContent(
      "The cooling lockout is off for this thermostat, so it never stops the AC and the fan never runs in its place. Set it under Equipment protection."
    );
  });

  it("links to the cooling lockout setting when it is told where it is", async () => {
    await renderFan(LOCKOUT_DEFAULTS, { lockoutSectionId: "thermo-x-protection" });
    expect(screen.getByRole("link", { name: "Cooling lockout setting" })).toHaveAttribute(
      "href",
      "#thermo-x-protection"
    );
  });
});
