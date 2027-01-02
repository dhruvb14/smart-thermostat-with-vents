// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import VentLeakWarning from "./VentLeakWarning";
import * as api from "../api";
import type { VentLeakMode, VentLeaks } from "../api";
import { TimeZoneContext, UnitContext, buildTimeZoneContext, buildUnitContext } from "../contexts";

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
  counting_since: null,
  modes,
});

const NY = buildTimeZoneContext("America/New_York");

const renderIn = (unit: "F" | "C", roomId = "room-1") =>
  render(
    <TimeZoneContext.Provider value={NY}>
      <UnitContext.Provider value={buildUnitContext(unit)}>
        <VentLeakWarning roomId={roomId} />
      </UnitContext.Provider>
    </TimeZoneContext.Provider>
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
      <TimeZoneContext.Provider value={NY}>
        <UnitContext.Provider value={buildUnitContext("F")}>
          <VentLeakWarning roomId="room-2" />
        </UnitContext.Provider>
      </TimeZoneContext.Provider>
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
      <TimeZoneContext.Provider value={NY}>
        <UnitContext.Provider value={buildUnitContext("F")}>
          <VentLeakWarning roomId="room-2" />
        </UnitContext.Provider>
      </TimeZoneContext.Provider>
    );
    expect(await screen.findByTestId("vent-leak-heating")).toBeInTheDocument();
    expect(api.getVentLeaks).toHaveBeenLastCalledWith("room-2");
  });

  describe("I fixed it", () => {
    const SINCE = "2027-01-01T23:15:00+00:00";
    const restarted = (over: Partial<VentLeaks> = {}): VentLeaks => ({
      ...leaks([
        mode({ closed_cycles: 3, leak_cycles: 0, max_past_target_f: null, warning: false }),
        mode({
          mode: "cooling",
          closed_cycles: 1,
          leak_cycles: 1,
          max_past_target_f: 2.5,
          warning: false,
        }),
      ]),
      counting_since: SINCE,
      ...over,
    });

    it("asks first, then restarts the count and shows the new tally", async () => {
      vi.mocked(api.getVentLeaks).mockResolvedValue(leaks([mode()]));
      vi.mocked(api.resetVentLeaks).mockResolvedValue(restarted());
      renderIn("F");
      fireEvent.click(
        await screen.findByRole("button", { name: "I fixed it, start counting again" })
      );
      expect(screen.getByTestId("confirm-dialog")).toHaveTextContent(
        "Heating and cooling cycles before now stop counting, so the warning clears."
      );
      expect(api.resetVentLeaks).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: "Restart count" }));
      const note = await screen.findByTestId("vent-leak-restarted");
      expect(api.resetVentLeaks).toHaveBeenCalledWith("room-1");
      expect(screen.queryByTestId("vent-leak-heating")).not.toBeInTheDocument();
      expect(screen.queryByTestId("confirm-dialog")).not.toBeInTheDocument();
      // The restart time is in the house zone (New York), not the browser's.
      const when = NY.format(SINCE);
      expect(when).toContain("6:15");
      expect(note).toHaveTextContent(
        `ℹ Leak count restarted ${when}. Since then, 0 of 3 heating and 1 of 1 cooling cycles ` +
          "with this room's vent closed went more than 2°F past target. The warning comes back " +
          "at 5 or more of one type, if that is also at least 25% of them."
      );
      expect(note.querySelector("p")).toHaveAttribute("title", NY.tooltip(SINCE));
    });

    it("cancel leaves the count alone", async () => {
      vi.mocked(api.getVentLeaks).mockResolvedValue(leaks([mode()]));
      renderIn("F");
      fireEvent.click(
        await screen.findByRole("button", { name: "I fixed it, start counting again" })
      );
      fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
      expect(screen.queryByTestId("confirm-dialog")).not.toBeInTheDocument();
      expect(api.resetVentLeaks).not.toHaveBeenCalled();
      expect(screen.getByTestId("vent-leak-heating")).toBeInTheDocument();
    });

    it("keeps the warning and says so when the restart fails", async () => {
      vi.mocked(api.getVentLeaks).mockResolvedValue(leaks([mode()]));
      let reject!: (e: Error) => void;
      vi.mocked(api.resetVentLeaks).mockReturnValue(
        new Promise<VentLeaks>((_, r) => {
          reject = r;
        })
      );
      renderIn("F");
      const button = await screen.findByRole("button", {
        name: "I fixed it, start counting again",
      });
      fireEvent.click(button);
      fireEvent.click(screen.getByRole("button", { name: "Restart count" }));
      // No second restart while one is in flight.
      await waitFor(() => expect(button).toBeDisabled());
      reject(new Error("boom"));
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "Couldn't restart the count. Try again."
      );
      expect(button).toBeEnabled();
      expect(screen.getByTestId("vent-leak-heating")).toBeInTheDocument();
      expect(screen.queryByTestId("vent-leak-restarted")).not.toBeInTheDocument();
    });

    it("shows the restart note from the first load, beside a warning that came back", async () => {
      vi.mocked(api.getVentLeaks).mockResolvedValue(
        restarted({ modes: [mode({ closed_cycles: 6, leak_cycles: 5 })] })
      );
      renderIn("F");
      expect(await screen.findByTestId("vent-leak-heating")).toBeInTheDocument();
      // A mode missing from the payload counts as zero.
      expect(screen.getByTestId("vent-leak-restarted")).toHaveTextContent(
        "Since then, 5 of 6 heating and 0 of 0 cooling cycles"
      );
    });
  });
});
