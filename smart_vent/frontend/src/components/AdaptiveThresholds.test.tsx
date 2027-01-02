// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect } from "vitest";
import { render, screen, within } from "@testing-library/react";
import AdaptiveThresholds from "./AdaptiveThresholds";
import type { AdaptiveDefaultReason, RoomAdaptive } from "../api";
import { UnitContext, buildUnitContext } from "../contexts";
import { adaptiveType, learningType, roomAdaptive } from "../adaptiveTestFixtures";

const renderIn = (unit: "F" | "C", data: RoomAdaptive) =>
  render(
    <UnitContext.Provider value={buildUnitContext(unit)}>
      <AdaptiveThresholds data={data} />
    </UnitContext.Provider>
  );

/** The input and tag of one row for one cycle type. */
const cell = (label: string, type: "heating" | "cooling") => {
  const input = screen.getByLabelText(`${label} (${type})`);
  const tag = input.parentElement!.querySelector(".badge:not(.badge-placeholder)");
  return { value: input.textContent, tag: tag?.textContent ?? null, input };
};

const mixed = roomAdaptive({
  outside_temp_f: 45,
  cycle_types: { heat: learningType(), cool: adaptiveType() },
});

describe("AdaptiveThresholds (#808)", () => {
  it("shows learning defaults and learned values side by side in °F", () => {
    renderIn("F", mixed);
    const table = screen.getByTestId("adaptive-thresholds");
    expect(table).toHaveTextContent("Thresholds in use (read-only)");
    expect(within(table).getByText("Heating")).toBeInTheDocument();
    expect(within(table).getByText("Cooling")).toBeInTheDocument();

    expect(cell("Status", "heating")).toMatchObject({
      value: "Learning: 4/7 days, 6/10 cycles",
      tag: null,
    });
    expect(cell("Status", "cooling")).toMatchObject({ value: "Adaptive", tag: "learned" });

    expect(cell("Closes vent early by (now)", "heating")).toMatchObject({
      value: "0°F",
      tag: "default",
    });
    expect(cell("Closes vent early by (now)", "cooling")).toMatchObject({
      value: "2.4°F (cap 3°F)",
      tag: "learned",
    });
    expect(cell("Delay before room moves", "heating")).toMatchObject({
      value: "—",
      tag: "default",
    });
    expect(cell("Delay before room moves", "cooling")).toMatchObject({
      value: "6 min",
      tag: "learned",
    });
    expect(cell("Carry-over after close", "heating").value).toBe("—");
    expect(cell("Carry-over after close", "cooling").value).toBe("0.6°F");
    expect(cell("Leak with vent closed (per min)", "heating").value).toBe("—");
    expect(cell("Leak with vent closed (per min)", "cooling").value).toBe("-0.06°F/min");
    expect(cell("Open rate (0 / 1 / 2+ others open)", "heating")).toMatchObject({
      value: "—",
      tag: "default",
    });
    expect(cell("Open rate (0 / 1 / 2+ others open)", "cooling")).toMatchObject({
      value: "0.21 / 0.18 / 0.14°F/min",
      tag: "learned",
    });
    const drift = "Idle drift now (per hour, 45.0°F outside)";
    expect(cell(drift, "heating").value).toBe("—");
    expect(cell(drift, "cooling")).toMatchObject({ value: "-1.1°F/h", tag: "learned" });
    expect(cell("Near target when another room cycles", "heating")).toMatchObject({
      value: "Rides along",
      tag: "default",
    });
    expect(cell("Near target when another room cycles", "cooling")).toMatchObject({
      value: "Left out if predicted to reach target",
      tag: "learned",
    });
    // Read-only: every value is read-only text.
    expect(cell("Status", "cooling").input).toHaveAttribute("aria-readonly", "true");
    // A row with no tag keeps an invisible placeholder so every value box has
    // the same width.
    const heatingStatus = cell("Status", "heating").input.parentElement!;
    expect(heatingStatus.querySelector(".badge-placeholder")).toHaveAttribute(
      "aria-hidden",
      "true"
    );
  });

  it("converts every amount and rate as a delta in °C (no 32° offset)", () => {
    renderIn("C", mixed);
    expect(cell("Closes vent early by (now)", "cooling").value).toBe("1.33°C (cap 1.67°C)");
    expect(cell("Carry-over after close", "cooling").value).toBe("0.33°C");
    expect(cell("Leak with vent closed (per min)", "cooling").value).toBe("-0.03°C/min");
    expect(cell("Open rate (0 / 1 / 2+ others open)", "cooling").value).toBe(
      "0.12 / 0.10 / 0.08°C/min"
    );
    // The outside reading is an absolute temperature, converted as one.
    expect(cell("Idle drift now (per hour, 7.2°C outside)", "cooling").value).toBe("-0.61°C/h");
    // Minutes are minutes in either unit.
    expect(cell("Delay before room moves", "cooling").value).toBe("6 min");
  });

  it("labels idle drift without a reading, and marks unobserved values default", () => {
    renderIn(
      "F",
      roomAdaptive({
        cycle_types: {
          heat: adaptiveType({
            early_close_now_f: { value: null, source: "learned" },
            delay_min: { value: 6.25, source: "learned" },
            open_rate_f_per_min: {
              "0": { value: 0.2, source: "learned" },
              "1": { value: null, source: "default" },
              "2": { value: 0, source: "default" },
            },
          }),
          cool: adaptiveType({
            leak_f_per_min: { value: 0, source: "default" },
            open_rate_f_per_min: {
              "0": { value: 0, source: "default" },
              "1": { value: 0, source: "default" },
              "2": { value: 0, source: "default" },
            },
          }),
        },
      })
    );
    const drift = "Idle drift now (per hour)";
    expect(cell(drift, "heating").value).toBe("-1.1°F/h");
    expect(cell("Closes vent early by (now)", "heating").value).toBe("— (cap 3°F)");
    expect(cell("Delay before room moves", "heating").value).toBe("6.3 min");
    expect(cell("Open rate (0 / 1 / 2+ others open)", "heating")).toMatchObject({
      value: "0.20 / — / 0.00°F/min",
      tag: "learned",
    });
    expect(cell("Open rate (0 / 1 / 2+ others open)", "cooling")).toMatchObject({
      value: "0.00 / 0.00 / 0.00°F/min",
      tag: "default",
    });
    expect(cell("Leak with vent closed (per min)", "cooling")).toMatchObject({
      value: "0°F/min",
      tag: "default",
    });
  });

  describe("why idle drift is still the default (#838)", () => {
    const short = {
      code: "quiet_too_short",
      longest_quiet_min: 14.4,
      needed_min: 20,
    } as const;
    const drift = (reason?: AdaptiveDefaultReason) => ({
      value: 0,
      source: "default" as const,
      ...(reason ? { reason } : {}),
    });

    it("says it once when heating and cooling share the reason", () => {
      renderIn(
        "F",
        roomAdaptive({
          cycle_types: {
            heat: adaptiveType({ idle_drift_f_per_hour: drift(short) }),
            cool: adaptiveType({ idle_drift_f_per_hour: drift(short) }),
          },
        })
      );
      const lines = screen.getAllByTestId("adaptive-idle-reason");
      expect(lines).toHaveLength(1);
      expect(lines[0]).toHaveTextContent(
        "Idle drift (heating and cooling) is still the default: the longest quiet stretch " +
          "between cycles so far is 14 min, and 20 min is needed. Fan circulation counts as " +
          "quiet; a cycle, its fan purge and the 20 min after either do not."
      );
      expect(cell("Idle drift now (per hour)", "cooling").tag).toBe("default");
    });

    it("names each cycle type when the reasons differ", () => {
      renderIn(
        "C",
        roomAdaptive({
          cycle_types: {
            heat: adaptiveType({
              idle_drift_f_per_hour: drift({
                code: "no_quiet_samples",
                longest_quiet_min: null,
                needed_min: 20,
              }),
            }),
            cool: adaptiveType({ idle_drift_f_per_hour: drift(short) }),
          },
        })
      );
      const lines = screen.getAllByTestId("adaptive-idle-reason").map((p) => p.textContent);
      expect(lines).toEqual([
        "Idle drift (heating) is still the default: there has been no quiet time between " +
          "cycles yet (20 min in a row is needed). Fan circulation counts as quiet; a cycle, " +
          "its fan purge and the 20 min after either do not.",
        "Idle drift (cooling) is still the default: the longest quiet stretch between cycles " +
          "so far is 14 min, and 20 min is needed. Fan circulation counts as quiet; a cycle, " +
          "its fan purge and the 20 min after either do not.",
      ]);
    });

    it("says nothing when idle drift is learned or still learning", () => {
      renderIn("F", mixed);
      expect(screen.queryByTestId("adaptive-idle-reason")).toBeNull();
    });
  });
});
