// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect, vi, beforeEach } from "vitest";
import { useState } from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import FanSettings from "./FanSettings";
import * as api from "../api";
import { TimeZoneContext, buildTimeZoneContext } from "../contexts";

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

function Harness({ initial }: { initial: Partial<api.ThermostatConfig> }) {
  const [form, setForm] = useState(
    () => ({ thermostat_entity_id: ENTITY, ...initial }) as api.ThermostatConfig
  );
  latest = form;
  return <FanSettings entityId={ENTITY} form={form} setForm={setForm} />;
}

const renderFan = async (initial: Partial<api.ThermostatConfig> = FAN_DEFAULTS) => {
  const view = render(
    <TimeZoneContext.Provider value={buildTimeZoneContext("America/New_York")}>
      <Harness initial={initial} />
    </TimeZoneContext.Provider>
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

beforeEach(() => {
  vi.clearAllMocks();
  reports({ fan_modes: ["on", "auto"], fan_mode: "auto" });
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
      "Home Assistant reports no fan modes for this thermostat, so Plenum cannot run its fan: these settings do nothing until it does."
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
