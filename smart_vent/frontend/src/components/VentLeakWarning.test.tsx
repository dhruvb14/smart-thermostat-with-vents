// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import VentLeakWarning from "./VentLeakWarning";
import * as api from "../api";
import type { VentLeakMode, VentLeaks } from "../api";
import { UnitContext, buildUnitContext } from "../contexts";

vi.mock("../api");

const mode = (over: Partial<VentLeakMode> = {}): VentLeakMode => ({
  mode: "heating",
  closed_cycles: 18,
  leak_cycles: 7,
  max_past_target_f: 4.5,
  warning: true,
  ...over,
});

const leaks = (modes: VentLeakMode[], deadband_f = 2): VentLeaks => ({
  room_id: "room-1",
  window_days: 14,
  min_events: 5,
  min_rate: 0.25,
  deadband_f,
  modes,
});

const renderIn = (unit: "F" | "C", roomId = "room-1") =>
  render(
    <UnitContext.Provider value={buildUnitContext(unit)}>
      <VentLeakWarning roomId={roomId} />
    </UnitContext.Provider>
  );

/** Let the fetch resolve and React commit whatever it sets. */
const settle = () =>
  act(async () => {
    await new Promise((r) => setTimeout(r, 20));
  });

beforeEach(() => {
  vi.clearAllMocks();
});

describe("VentLeakWarning (#806)", () => {
  it("names the heating leak with counts, band and worst reading", async () => {
    vi.mocked(api.getVentLeaks).mockResolvedValue(
      leaks([mode(), mode({ mode: "cooling", warning: false, leak_cycles: 1 })])
    );
    renderIn("F");
    const card = await screen.findByTestId("vent-leak-heating");
    expect(api.getVentLeaks).toHaveBeenCalledWith("room-1");
    expect(card).toHaveTextContent(
      "⚠ Leaky vent (heating): in 7 of the 18 heating cycles in the last 14 days where this " +
        "room's vent was closed, the room still rose more than 2°F above target (up to 4.5°F). " +
        "Air is getting past the closed vent. Check the vent seal and look for registers " +
        "Plenum doesn't control."
    );
    expect(screen.queryByTestId("vent-leak-cooling")).not.toBeInTheDocument();
  });

  it("says fell below target for cooling, in Celsius deltas", async () => {
    vi.mocked(api.getVentLeaks).mockResolvedValue(
      leaks([mode({ warning: false }), mode({ mode: "cooling", max_past_target_f: 3.6 })], 1.8)
    );
    renderIn("C");
    const card = await screen.findByTestId("vent-leak-cooling");
    // 1.8 °F = 1 °C and 3.6 °F = 2 °C: deltas, no -32.
    expect(card).toHaveTextContent(
      "in 7 of the 18 cooling cycles in the last 14 days where this room's vent was closed, " +
        "the room still fell more than 1°C below target (up to 2°C)."
    );
    expect(screen.queryByTestId("vent-leak-heating")).not.toBeInTheDocument();
  });

  it("shows both cycle types when both leak", async () => {
    vi.mocked(api.getVentLeaks).mockResolvedValue(leaks([mode(), mode({ mode: "cooling" })]));
    renderIn("F");
    expect(await screen.findByTestId("vent-leak-heating")).toBeInTheDocument();
    expect(screen.getByTestId("vent-leak-cooling")).toBeInTheDocument();
  });

  it("renders nothing without a warning", async () => {
    vi.mocked(api.getVentLeaks).mockResolvedValue(leaks([mode({ warning: false })]));
    const { container } = renderIn("F");
    await settle();
    expect(container).toBeEmptyDOMElement();
  });

  it("does not show a warning that has no worst reading", async () => {
    vi.mocked(api.getVentLeaks).mockResolvedValue(leaks([mode({ max_past_target_f: null })]));
    const { container } = renderIn("F");
    await settle();
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing when the request fails", async () => {
    vi.mocked(api.getVentLeaks).mockRejectedValue(new Error("boom"));
    const { container } = renderIn("F");
    await settle();
    expect(container).toBeEmptyDOMElement();
  });

  it("ignores a slow answer for the room it has left", async () => {
    let resolveFirst!: (v: VentLeaks) => void;
    vi.mocked(api.getVentLeaks).mockReturnValueOnce(
      new Promise<VentLeaks>((r) => {
        resolveFirst = r;
      })
    );
    vi.mocked(api.getVentLeaks).mockResolvedValueOnce(leaks([mode({ warning: false })]));
    const { rerender } = renderIn("F", "room-1");
    rerender(
      <UnitContext.Provider value={buildUnitContext("F")}>
        <VentLeakWarning roomId="room-2" />
      </UnitContext.Provider>
    );
    await waitFor(() => expect(api.getVentLeaks).toHaveBeenLastCalledWith("room-2"));
    // room-1's leak arrives late: it must not show on room-2's page.
    resolveFirst(leaks([mode()]));
    await settle();
    expect(screen.queryByTestId("vent-leak-heating")).not.toBeInTheDocument();
  });

  it("refetches for a different room", async () => {
    vi.mocked(api.getVentLeaks).mockResolvedValue(leaks([mode({ warning: false })]));
    const { rerender } = renderIn("F");
    await waitFor(() => expect(api.getVentLeaks).toHaveBeenCalledWith("room-1"));
    vi.mocked(api.getVentLeaks).mockResolvedValue(leaks([mode()]));
    rerender(
      <UnitContext.Provider value={buildUnitContext("F")}>
        <VentLeakWarning roomId="room-2" />
      </UnitContext.Provider>
    );
    expect(await screen.findByTestId("vent-leak-heating")).toBeInTheDocument();
    expect(api.getVentLeaks).toHaveBeenLastCalledWith("room-2");
  });
});
