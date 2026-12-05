// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";

// Both Logs tabs are pinned under CI so the golden screenshots stabilise
// (Issue #442, the Metrics-page pattern applied to Logs):
//
//  * the day strip is pinned to CI_LOGS_DAYS — the seeded demo week — with its
//    last day selected, so the feed and the cycle cards render the REAL
//    demo-flagged rows, and live engine rows (dated "now") fall outside the
//    query, and
//  * the Events feed starts PAUSED, because the initial fetch is deterministic
//    but websocket pushes would append between the update and verify passes.
//
// Nothing else in the suite can see these branches: `ciPinned` reads a
// module-level `isCI` derived from VITE_APP_VERSION, which is not "CI" under
// vitest. Stub the env and re-import with a fresh module registry, exactly as
// ci.test.tsx and Dashboard.ci.test.tsx do.

vi.mock("../api");

describe("Logs — CI build (#442)", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.resetModules();
  });

  const renderUnderCI = async () => {
    vi.resetModules();
    vi.stubEnv("VITE_APP_VERSION", "CI");

    const api = await import("../api");
    vi.mocked(api.getEventLogs).mockResolvedValue([]);
    vi.mocked(api.getLogs).mockResolvedValue([]);
    vi.mocked(api.getEventLogSummary).mockResolvedValue({
      start: "2025-06-01",
      end: "2025-06-07",
      day: "2025-06-07",
      days: [],
      facets: { level: [], category: [], thermostat: [], room: [] },
    });
    vi.mocked(api.getCycleLogSummary).mockResolvedValue({
      start: "2025-06-01",
      end: "2025-06-07",
      day: "2025-06-07",
      days: [],
      facets: { mode: [], outcome: [], thermostat: [], room: [] },
    });
    vi.mocked(api.getLogRetention).mockResolvedValue({
      event_log_retention_days: 7,
      cycle_log_retention_days: 30,
      metrics_retention_days: 365,
    });
    vi.mocked(api.connectWS).mockReturnValue(() => {});

    const { CI_LOGS_DAYS } = await import("../ci");
    const { TimeZoneContext, buildTimeZoneContext } = await import("../contexts");
    const tz = buildTimeZoneContext("America/New_York");
    const Logs = (await import("./Logs")).default;
    render(
      <TimeZoneContext.Provider value={tz}>
        <Logs />
      </TimeZoneContext.Provider>
    );
    return { api, CI_LOGS_DAYS, tz };
  };

  it("starts the Events feed paused so websocket pushes cannot move the golden", async () => {
    await renderUnderCI();
    expect(await screen.findByRole("button", { name: /Resume/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Pause/ })).not.toBeInTheDocument();
  });

  it("asks for the demo week's summary and loads its last day in house time", async () => {
    const { api, CI_LOGS_DAYS, tz } = await renderUnderCI();

    await waitFor(() => expect(api.getEventLogSummary).toHaveBeenCalled());
    expect(vi.mocked(api.getEventLogSummary).mock.calls[0][0]).toEqual({
      start: CI_LOGS_DAYS.start,
      end: CI_LOGS_DAYS.end,
      day: CI_LOGS_DAYS.end,
    });

    await waitFor(() => expect(api.getEventLogs).toHaveBeenCalled());
    const [params] = vi.mocked(api.getEventLogs).mock.calls[0];
    if (!params) throw new Error("getEventLogs was called with no params — the day was not pinned");
    // 2025-06-07 in New York is 04:00Z to 03:59:59.999Z the next morning.
    expect(params.since).toBe("2025-06-07T04:00:00.000Z");
    expect(params.until).toBe("2025-06-08T03:59:59.999Z");
    expect(tz.format(params.since as string, "date")).toBe("6/7/2025");
    // A fixed day in the past can never coincide with a rolling window.
    expect(new Date(params.until as string).getTime()).toBeLessThan(Date.now());
  });

  it("pins the Cycles tab to the same demo day", async () => {
    const { api, CI_LOGS_DAYS } = await renderUnderCI();
    fireEvent.click(await screen.findByRole("button", { name: "Cycles" }));

    await waitFor(() => expect(api.getLogs).toHaveBeenCalled());
    const [params] = vi.mocked(api.getLogs).mock.calls[0];
    if (!params) throw new Error("getLogs was called with no params — the day was not pinned");
    expect(params.since).toBe("2025-06-07T04:00:00.000Z");
    expect(params.until).toBe("2025-06-08T03:59:59.999Z");
    await waitFor(() =>
      expect(vi.mocked(api.getCycleLogSummary).mock.lastCall![0]).toEqual({
        start: CI_LOGS_DAYS.start,
        end: CI_LOGS_DAYS.end,
        day: CI_LOGS_DAYS.end,
      })
    );
  });
});
