// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, act, within } from "@testing-library/react";
import Logs from "./Logs";
import * as api from "../api";
import { TimeZoneContext, buildTimeZoneContext } from "../contexts";
import { addDays, zonedDayBounds } from "../time";

vi.mock("../api");

// The round-2 Logs page: one HOUSE-local day at a time, picked from a strip of
// per-day counts, under a sticky day header, with a filter sheet. The house
// here is New York and "now" is Sat 2026-12-05 11:00 EST, while vitest's own
// zone is Tokyo — a page that slipped back to the browser zone would bucket
// days nine hours off and fail these.
const NY = "America/New_York";
const NOW = Date.UTC(2026, 11, 5, 16, 0); // Sat Dec 5 2026, 11:00 EST
const TODAY = "2026-12-05";

const retention: api.LogRetentionSettings = {
  event_log_retention_days: 7,
  cycle_log_retention_days: 30,
  metrics_retention_days: 365,
};

function evt(over: Partial<api.EventLogEntry> = {}): api.EventLogEntry {
  return {
    id: 1,
    timestamp: "2026-12-05T15:00:00", // 10:00 AM EST
    level: "info",
    category: "system",
    message: "System started",
    details: null,
    ...over,
  };
}

function cycle(over: Partial<api.CycleLog> = {}): api.CycleLog {
  return {
    id: "c1",
    thermostat_entity_id: "climate.test",
    started_at: "2026-12-05T15:00:00",
    ended_at: "2026-12-05T15:30:00",
    ended_reason: "completed",
    mode: "cooling",
    rooms: { r1: { name: "Bedroom", target: 70, source: "schedule" } },
    ...over,
  };
}

/** Days of the strip, oldest first, ending today. */
function stripDays(n = 14): string[] {
  return Array.from({ length: n }, (_, i) => {
    const d = new Date(Date.UTC(2026, 11, 5 - (n - 1 - i)));
    return d.toISOString().slice(0, 10);
  });
}

function eventSummary(over: Partial<api.EventLogSummary> = {}): api.EventLogSummary {
  const days = stripDays();
  return {
    start: days[0],
    end: TODAY,
    day: TODAY,
    days: days.map((date) => ({
      date,
      total: date === TODAY ? 1383 : 10,
      info: date === TODAY ? 1284 : 10,
      warning: date === TODAY ? 96 : 0,
      error: date === TODAY ? 3 : 0,
      all: date === TODAY ? 1383 : 10,
    })),
    facets: {
      level: [
        { value: "info", label: "Info", count: 1284 },
        { value: "warning", label: "Warning", count: 96 },
        { value: "error", label: "Error", count: 3 },
      ],
      category: [{ value: "engine", label: "engine", count: 812 }],
      thermostat: [{ value: "climate.up", label: "Upstairs", count: 1102 }],
      room: [{ value: "room-bed", label: "Bedroom", count: 38 }],
    },
    ...over,
  };
}

function cycleSummary(): api.CycleLogSummary {
  const days = stripDays();
  return {
    start: days[0],
    end: TODAY,
    day: TODAY,
    days: days.map((date) => ({
      date,
      total: date === TODAY ? 2 : 1,
      run_seconds: date === TODAY ? 3900 : 600,
      all: date === TODAY ? 2 : 1,
    })),
    facets: {
      mode: [{ value: "cooling", label: "Cooling", count: 2 }],
      outcome: [{ value: "completed", label: "Completed", count: 2 }],
      thermostat: [{ value: "climate.test", label: "Upstairs", count: 2 }],
      room: [{ value: "r1", label: "Bedroom", count: 2 }],
    },
  };
}

/** Answer every event summary with 10 events a day across the range asked for. */
function echoEventSummary() {
  vi.mocked(api.getEventLogSummary).mockImplementation(async (r) => {
    const days: string[] = [];
    for (let d = r.start!; d <= r.end!; d = addDays(d, 1)) days.push(d);
    return eventSummary({
      start: r.start!,
      end: r.end!,
      days: days.map((date) => ({ date, total: 10, info: 10, warning: 0, error: 0, all: 10 })),
    });
  });
}

function renderLogs() {
  return render(
    <TimeZoneContext.Provider value={buildTimeZoneContext(NY)}>
      <Logs />
    </TimeZoneContext.Provider>
  );
}

const lastEventCall = () => vi.mocked(api.getEventLogs).mock.lastCall![0]!;
const lastCycleCall = () => vi.mocked(api.getLogs).mock.lastCall![0]!;

let wsHandler: ((e: { type: string; data: unknown }) => void) | null = null;

describe("Logs page (one day at a time)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    // clearAllMocks keeps queued mockResolvedValueOnce values, so a test that
    // fails before using them would hand them to the next test.
    vi.mocked(api.getEventLogs).mockReset();
    vi.mocked(api.getLogs).mockReset();
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(NOW);
    vi.mocked(api.getEventLogs).mockResolvedValue([evt()]);
    vi.mocked(api.getEventLogSummary).mockResolvedValue(eventSummary());
    vi.mocked(api.getLogs).mockResolvedValue([cycle()]);
    vi.mocked(api.getCycleLogSummary).mockResolvedValue(cycleSummary());
    vi.mocked(api.getLogRetention).mockResolvedValue(retention);
    vi.mocked(api.getCycleDetail).mockResolvedValue({
      cycle: cycle(),
      rooms: [],
      vent_events: [],
      setpoint_history: [],
    });
    wsHandler = null;
    vi.mocked(api.connectWS).mockImplementation((h) => {
      wsHandler = h as typeof wsHandler;
      return () => {};
    });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  // -------------------------------------------------------------------------
  // Tabs, today, the strip and the day header
  // -------------------------------------------------------------------------

  it("opens on today's events, bounded by the house's day, newest first", async () => {
    renderLogs();
    expect(await screen.findByText("System started")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Today · Saturday, Dec 5" })).toBeInTheDocument();
    expect(await screen.findByText("1,383 events")).toBeInTheDocument();

    expect(lastEventCall()).toEqual(
      expect.objectContaining({ limit: 200, offset: 0, ...zonedDayBounds(NY, TODAY) })
    );
    expect(api.getEventLogSummary).toHaveBeenCalledWith(
      { start: "2026-11-22", end: TODAY, day: TODAY },
      expect.objectContaining({ levels: [], categories: [], q: "" })
    );
    // The hour divider says which hour the rows below it belong to.
    expect(screen.getByText("10 AM")).toBeInTheDocument();
  });

  it("switches between Events, Cycles and Retention", async () => {
    renderLogs();
    await screen.findByText("System started");
    fireEvent.click(screen.getByRole("button", { name: "Cycles" }));
    expect(await screen.findByText("climate.test")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retention" }));
    expect(await screen.findByText("Data Retention")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Events" }));
    expect(await screen.findByText("System started")).toBeInTheDocument();
  });

  it("picks a day from the strip and loads that day", async () => {
    renderLogs();
    const strip = await screen.findByRole("group", { name: "events per day" });
    const today = within(strip).getByRole("button", { name: /^Today/ });
    expect(today).toHaveAttribute("aria-pressed", "true");
    // Warnings + errors draw as an orange cap on the bar.
    expect(today.querySelector(".log-strip-alert")).not.toBeNull();

    fireEvent.click(within(strip).getByRole("button", { name: "Thu Dec 3: 10 events" }));
    expect(await screen.findByRole("heading", { name: "Thursday, Dec 3" })).toBeInTheDocument();
    await waitFor(() =>
      expect(lastEventCall()).toEqual(expect.objectContaining(zonedDayBounds(NY, "2026-12-03")))
    );
  });

  it("steps days from the header, never past today or the oldest retained day", async () => {
    renderLogs();
    await screen.findByText("System started");
    expect(screen.getByRole("button", { name: "Next day" })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "Previous day" }));
    expect(
      await screen.findByRole("heading", { name: "Yesterday · Friday, Dec 4" })
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Next day" }));
    expect(
      await screen.findByRole("heading", { name: "Today · Saturday, Dec 5" })
    ).toBeInTheDocument();

    // 7-day event retention: the strip offers Nov 29 → Dec 5 and no older page.
    expect(
      await screen.findByRole("button", { name: "Sun Nov 29: 10 events" })
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Sat Nov 28: 10 events" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Older days" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Sun Nov 29: 10 events" }));
    await screen.findByRole("heading", { name: "Sunday, Nov 29" });
    expect(screen.getByRole("button", { name: "Previous day" })).toBeDisabled();
  });

  it("browses back through the whole retention window, not just the strip's 14 days", async () => {
    // Prod regression: with 365-day retention the page still stopped at the
    // strip's first day (two weeks back), so nothing older could be opened.
    vi.mocked(api.getLogRetention).mockResolvedValue({
      ...retention,
      event_log_retention_days: 365,
    });
    echoEventSummary();
    renderLogs();
    await screen.findByText("System started");

    // Page the strip two weeks back; the picked day stays put meanwhile.
    fireEvent.click(await screen.findByRole("button", { name: "Older days" }));
    const nov8 = await screen.findByRole("button", { name: "Sun Nov 8: 10 events" });
    expect(screen.queryByRole("button", { name: "Sat Dec 5: 10 events" })).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Today · Saturday, Dec 5" })).toBeInTheDocument();
    expect(vi.mocked(api.getEventLogSummary).mock.lastCall![0]).toEqual({
      start: "2026-11-08",
      end: TODAY,
      day: TODAY,
    });

    fireEvent.click(nov8);
    expect(await screen.findByRole("heading", { name: "Sunday, Nov 8" })).toBeInTheDocument();
    expect(lastEventCall()).toEqual(expect.objectContaining(zonedDayBounds(NY, "2026-11-08")));
    // Not the floor any more: the header and the list keep going back.
    expect(screen.getByRole("button", { name: "Previous day" })).toBeEnabled();
    expect(
      await screen.findByRole("button", { name: "Continue to Saturday ›" })
    ).toBeInTheDocument();

    // Page further back, then step forward from the header: the strip
    // follows the picked day past its right edge too.
    fireEvent.click(screen.getByRole("button", { name: "Older days" }));
    await screen.findByRole("button", { name: "Sun Oct 25: 10 events" });
    fireEvent.click(screen.getByRole("button", { name: "Next day" }));
    expect(await screen.findByRole("heading", { name: "Monday, Nov 9" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Mon Nov 9: 10 events" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Previous day" }));
    await screen.findByRole("heading", { name: "Sunday, Nov 8" });
    // Stepping back inside the strip leaves the strip where it is.
    expect(screen.getByRole("button", { name: "Mon Nov 9: 10 events" })).toBeInTheDocument();

    // Stepping past the strip's LEFT edge drags the strip back with it: from
    // its first day (Oct 27) to Oct 26, after which the strip is the 14 days
    // ending Nov 8 and Nov 9 has dropped off its right end.
    fireEvent.click(screen.getByRole("button", { name: "Tue Oct 27: 10 events" }));
    await screen.findByRole("heading", { name: "Tuesday, Oct 27" });
    expect(screen.queryByRole("button", { name: "Mon Oct 26: 10 events" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Previous day" }));
    expect(await screen.findByRole("heading", { name: "Monday, Oct 26" })).toBeInTheDocument();
    expect(
      await screen.findByRole("button", { name: "Mon Oct 26: 10 events" })
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sun Nov 8: 10 events" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Mon Nov 9: 10 events" })).not.toBeInTheDocument();

    // And the strip pages forward again, back to today.
    fireEvent.click(screen.getByRole("button", { name: "Newer days" }));
    fireEvent.click(await screen.findByRole("button", { name: "Newer days" }));
    expect(
      await screen.findByRole("button", { name: "Today Dec 5: 10 events" })
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Newer days" })).not.toBeInTheDocument();
  });

  it("asks for the strip alone once the strip is over 92 days from the picked day", async () => {
    vi.mocked(api.getLogRetention).mockResolvedValue({
      ...retention,
      event_log_retention_days: 365,
    });
    echoEventSummary();
    renderLogs();
    await screen.findByText("System started");
    // Seven pages back: Aug 16 → Aug 29, while today stays picked.
    for (let i = 0; i < 7; i++) {
      fireEvent.click(await screen.findByRole("button", { name: "Older days" }));
    }
    await waitFor(() =>
      expect(vi.mocked(api.getEventLogSummary).mock.lastCall![0]).toEqual({
        start: "2026-08-16",
        end: "2026-08-29",
        day: TODAY,
      })
    );
  });

  it("falls back to the strip's own 14 days when retention cannot be read", async () => {
    vi.mocked(api.getLogRetention).mockRejectedValue(new Error("boom"));
    renderLogs();
    await screen.findByText("System started");
    await waitFor(() => expect(api.getLogRetention).toHaveBeenCalled());
    fireEvent.click(screen.getByRole("button", { name: "Sun Nov 22: 10 events" }));
    await screen.findByRole("heading", { name: "Sunday, Nov 22" });
    expect(screen.getByRole("button", { name: "Previous day" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Older days" })).not.toBeInTheDocument();
  });

  it("lets the Cycles tab use its whole display window when metrics are kept forever", async () => {
    vi.mocked(api.getLogRetention).mockResolvedValue({
      event_log_retention_days: 7,
      cycle_log_retention_days: 20,
      metrics_retention_days: 0,
    });
    renderLogs();
    await screen.findByText("System started");
    fireEvent.click(screen.getByRole("button", { name: "Cycles" }));
    await screen.findByText("climate.test");
    fireEvent.click(await screen.findByRole("button", { name: "Older days" }));
    await waitFor(() =>
      expect(vi.mocked(api.getCycleLogSummary).mock.lastCall![0].start).toBe("2026-11-16")
    );
  });

  it("stops the Cycles tab at its display window, capped by metrics retention", async () => {
    vi.mocked(api.getLogRetention).mockResolvedValue({
      event_log_retention_days: 7,
      cycle_log_retention_days: 365,
      metrics_retention_days: 20,
    });
    renderLogs();
    await screen.findByText("System started");
    fireEvent.click(screen.getByRole("button", { name: "Cycles" }));
    await screen.findByText("climate.test");
    // 20 days of metrics: Nov 16 is the oldest day, one page back.
    fireEvent.click(await screen.findByRole("button", { name: "Older days" }));
    await waitFor(() =>
      expect(vi.mocked(api.getCycleLogSummary).mock.lastCall![0].start).toBe("2026-11-16")
    );
    expect(screen.queryByRole("button", { name: "Older days" })).not.toBeInTheDocument();
  });

  it("still lists the day when the summary cannot be loaded", async () => {
    vi.mocked(api.getEventLogSummary).mockRejectedValue(new Error("boom"));
    renderLogs();
    expect(await screen.findByText("System started")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "events per day" })).not.toBeInTheDocument();
  });

  // -------------------------------------------------------------------------
  // Filters
  // -------------------------------------------------------------------------

  it("filters from the sheet, shows the active filter as a chip, and resets", async () => {
    vi.mocked(api.getEventLogSummary).mockImplementation(async (_r, f) =>
      f?.levels?.length
        ? eventSummary({
            days: eventSummary().days.map((d) => ({ ...d, total: d.date === TODAY ? 99 : 0 })),
          })
        : eventSummary()
    );
    renderLogs();
    await screen.findByText("System started");

    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    const sheet = await screen.findByRole("dialog", { name: "Filter events" });
    // Every value carries that day's count; a fixed value with none is still offered.
    expect(within(sheet).getByRole("button", { name: "Warning 96" })).toBeInTheDocument();
    expect(within(sheet).getByRole("button", { name: "presence 0" })).toHaveClass("empty");
    expect(within(sheet).getByRole("button", { name: "Upstairs 1,102" })).toBeInTheDocument();

    fireEvent.click(within(sheet).getByRole("button", { name: "Warning 96" }));
    fireEvent.click(within(sheet).getByRole("button", { name: "Bedroom 38" }));
    fireEvent.click(within(sheet).getByRole("button", { name: "Upstairs 1,102" }));
    fireEvent.click(within(sheet).getByRole("button", { name: "engine 812" }));
    expect(within(sheet).getByRole("button", { name: "Warning 96" })).toHaveAttribute(
      "aria-pressed",
      "true"
    );
    await waitFor(() =>
      expect(lastEventCall()).toEqual(
        expect.objectContaining({
          levels: ["warning"],
          rooms: ["room-bed"],
          thermostats: ["climate.up"],
          categories: ["engine"],
        })
      )
    );
    fireEvent.click(within(sheet).getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    expect(screen.getByRole("button", { name: "Filters · 4" })).toBeInTheDocument();
    expect(await screen.findByText("99 shown of 1,383")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Remove filter Room: Bedroom" }));
    await waitFor(() => expect(lastEventCall().rooms).toEqual([]));

    fireEvent.click(screen.getByRole("button", { name: "Filters · 3" }));
    fireEvent.click(screen.getByRole("button", { name: "Reset" }));
    await waitFor(() => expect(lastEventCall().levels).toEqual([]));
    // Clicking the backdrop closes the sheet too.
    fireEvent.click(document.querySelector(".log-sheet-backdrop")!);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("keeps a picked value in the sheet on a day that has none of it", async () => {
    renderLogs();
    await screen.findByText("System started");
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    fireEvent.click(screen.getByRole("button", { name: "Bedroom 38" }));
    vi.mocked(api.getEventLogSummary).mockResolvedValue(
      eventSummary({ facets: { ...eventSummary().facets, room: [], thermostat: [] } })
    );
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    fireEvent.click(screen.getByRole("button", { name: "Previous day" }));
    await screen.findByRole("heading", { name: /Yesterday/ });
    fireEvent.click(screen.getByRole("button", { name: "Filters · 1" }));
    const sheet = screen.getByRole("dialog");
    await waitFor(() =>
      expect(within(sheet).getByRole("button", { name: "Bedroom 0" })).toBeInTheDocument()
    );
    expect(within(sheet).getByText("None on this day")).toBeInTheDocument();
  });

  it("searches messages as you type, once the typing stops", async () => {
    renderLogs();
    await screen.findByText("System started");
    fireEvent.change(screen.getByRole("searchbox", { name: "Search messages" }), {
      target: { value: "  unavailable " },
    });
    await waitFor(() => expect(lastEventCall().q).toBe("unavailable"));
    expect(await screen.findByText("1,383 shown of 1,383")).toBeInTheDocument();
  });

  // -------------------------------------------------------------------------
  // Rows: folding, details, sources, hours
  // -------------------------------------------------------------------------

  it("folds a burst of the same event into one row and unfolds it on request", async () => {
    vi.mocked(api.getEventLogs).mockResolvedValue([
      evt({
        id: 3,
        message: "Opened vent cover.bed_vent",
        category: "engine",
        timestamp: "2026-12-05T15:00:02",
      }),
      evt({
        id: 2,
        message: "Opened vent cover.den_vent",
        category: "engine",
        timestamp: "2026-12-05T15:00:01",
      }),
      evt({
        id: 1,
        message: "Opened vent cover.gym_vent",
        category: "engine",
        timestamp: "2026-12-05T15:00:00",
      }),
      evt({
        id: 0,
        message: "Opened vent cover.old_vent",
        category: "engine",
        timestamp: "2026-12-05T14:00:00",
      }),
    ]);
    renderLogs();
    expect(await screen.findByText("Opened vent cover.bed_vent")).toBeInTheDocument();
    expect(screen.queryByText("Opened vent cover.den_vent")).not.toBeInTheDocument();
    // An hour earlier is not the same burst.
    expect(screen.getByText("Opened vent cover.old_vent")).toBeInTheDocument();
    expect(screen.getByText("9 AM")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "+2 more like this" }));
    expect(screen.getByText("Opened vent cover.den_vent")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Hide" }));
    expect(screen.queryByText("Opened vent cover.den_vent")).not.toBeInTheDocument();

    // Folding can be switched off in the sheet.
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    fireEvent.click(screen.getByRole("checkbox", { name: /Fold repeated rows/ }));
    expect(screen.getByText("Opened vent cover.den_vent")).toBeInTheDocument();
  });

  it("expands an event's details and names what the event is about", async () => {
    vi.mocked(api.getEventLogs).mockResolvedValue([
      evt({ id: 4, message: "Drift", details: { room_name: "Bedroom", thermostat: "climate.up" } }),
      evt({ id: 3, message: "Setpoint", details: { thermostat: "climate.up" } }),
      evt({ id: 2, message: "Opened", details: { entity_id: "cover.x", count: 3 } }),
      evt({
        id: 1,
        message: "Odd",
        level: "debug" as api.EventLogEntry["level"],
        details: { thermostat: 7 },
      }),
    ]);
    renderLogs();
    const drift = await screen.findByText("Drift");
    const row = drift.closest(".event-entry") as HTMLElement;
    expect(within(row).getByText("Bedroom")).toBeInTheDocument();
    expect(screen.getByText("climate.up")).toBeInTheDocument();
    expect(screen.getByText("cover.x")).toBeInTheDocument();

    fireEvent.click(screen.getByText("Opened"));
    expect(document.querySelector(".event-details")).toHaveTextContent('"count": 3');
    // A non-string thermostat names no source, but the details still expand.
    const odd = screen.getByText("Odd").closest(".event-entry") as HTMLElement;
    expect(within(odd).queryByText("7")).toBeNull();
    expect(within(odd).getByRole("button")).not.toBeDisabled();
  });

  it("disables the row button for an event without details", async () => {
    renderLogs();
    expect((await screen.findByText("System started")).closest("button")).toBeDisabled();
  });

  // -------------------------------------------------------------------------
  // Paging through a busy day, and on into the day before
  // -------------------------------------------------------------------------

  it("loads a busy day in pages, then continues into the previous day", async () => {
    const page = (start: number, n: number) =>
      Array.from({ length: n }, (_, i) =>
        evt({ id: start - i, message: `Row ${start - i}`, timestamp: "2026-12-05T15:00:00" })
      );
    vi.mocked(api.getEventLogs)
      .mockResolvedValueOnce(page(1000, 200))
      .mockResolvedValueOnce([...page(801, 1), ...page(800, 5)]) // overlaps by one (#302)
      .mockResolvedValueOnce([
        evt({ id: 5, message: "Friday row", timestamp: "2026-12-04T15:00:00" }),
      ]);
    renderLogs();
    await screen.findByText("Row 1000");

    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    expect(await screen.findByText("Row 796")).toBeInTheDocument();
    expect(lastEventCall().offset).toBe(200);
    expect(screen.getAllByText("Row 801")).toHaveLength(1);

    fireEvent.click(screen.getByRole("button", { name: "Continue to Friday ›" }));
    expect(await screen.findByText("Friday row")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Yesterday · Friday, Dec 4" })).toBeInTheDocument();
    expect(lastEventCall()).toEqual(expect.objectContaining(zonedDayBounds(NY, "2026-12-04")));
  });

  // Two full pages of cycle cards are slow to render under coverage.
  it("pages through a busy cycle day and continues into the day before", async () => {
    const page = (day: string, n: number, tag: string) =>
      Array.from({ length: n }, (_, i) =>
        cycle({
          id: `${tag}${i}`,
          thermostat_entity_id: `climate.${tag}${i}`,
          started_at: `${day}T15:00:00`,
          ended_at: `${day}T15:10:00`,
        })
      );
    vi.mocked(api.getLogs)
      .mockResolvedValueOnce(page("2026-12-05", 200, "sat"))
      .mockResolvedValueOnce(page("2026-12-05", 1, "sat-more"))
      .mockResolvedValueOnce(page("2026-12-04", 200, "fri"))
      .mockResolvedValueOnce(page("2026-12-04", 1, "fri-more"));
    renderLogs();
    fireEvent.click(await screen.findByRole("button", { name: "Cycles" }));
    await screen.findByText("climate.sat0");

    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    expect(await screen.findByText("climate.sat-more0")).toBeInTheDocument();
    expect(lastCycleCall().offset).toBe(200);

    fireEvent.click(screen.getByRole("button", { name: "Continue to Friday ›" }));
    expect(await screen.findByText("climate.fri0")).toBeInTheDocument();
    // Friday's header carries its own count and runtime (600 s → minutes).
    expect(screen.getByText("1 cycles · 10 m running")).toBeInTheDocument();

    // Loading more of the older day leaves today's section alone.
    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    expect(await screen.findByText("climate.fri-more0")).toBeInTheDocument();
    expect(screen.getByText("climate.sat-more0")).toBeInTheDocument();
    expect(lastCycleCall()).toEqual(
      expect.objectContaining({ ...zonedDayBounds(NY, "2026-12-04"), offset: 200 })
    );
  }, 30_000);

  it("loads the next page, then the day before, as the list's end scrolls into view", async () => {
    // jsdom has no IntersectionObserver; stand one in that we can fire by hand.
    const observers: { el: Element; cb: IntersectionObserverCallback; off: boolean }[] = [];
    class FakeObserver {
      cb: IntersectionObserverCallback;
      entry?: { el: Element; cb: IntersectionObserverCallback; off: boolean };
      constructor(cb: IntersectionObserverCallback) {
        this.cb = cb;
      }
      observe(el: Element) {
        this.entry = { el, cb: this.cb, off: false };
        observers.push(this.entry);
      }
      disconnect() {
        if (this.entry) this.entry.off = true;
      }
    }
    vi.stubGlobal("IntersectionObserver", FakeObserver);
    // The page attaches its observer in a passive effect, which can run after
    // the awaited text is already on screen, so wait for the observer itself.
    const scrollTo = async (name: string, isIntersecting = true) => {
      const live = () => observers.find((x) => !x.off && x.el.textContent === name);
      await waitFor(() => expect(live()).toBeDefined());
      const o = live()!;
      act(() =>
        o.cb(
          [{ isIntersecting } as IntersectionObserverEntry],
          o as unknown as IntersectionObserver
        )
      );
    };
    try {
      const page = (start: number, n: number) =>
        Array.from({ length: n }, (_, i) =>
          evt({ id: start - i, message: `Row ${start - i}`, timestamp: "2026-12-05T15:00:00" })
        );
      vi.mocked(api.getEventLogs)
        .mockResolvedValueOnce(page(1000, 200))
        .mockResolvedValueOnce(page(800, 3))
        .mockResolvedValueOnce([
          evt({ id: 5, message: "Friday row", timestamp: "2026-12-04T15:00:00" }),
        ]);
      renderLogs();
      await screen.findByText("Row 1000");

      // Approaching, but not yet within the margin: nothing loads.
      await scrollTo("Load more", false);
      expect(api.getEventLogs).toHaveBeenCalledTimes(1);

      await scrollTo("Load more");
      expect(await screen.findByText("Row 798")).toBeInTheDocument();
      expect(lastEventCall().offset).toBe(200);

      await scrollTo("Continue to Friday ›");
      expect(await screen.findByText("Friday row")).toBeInTheDocument();
      expect(lastEventCall()).toEqual(expect.objectContaining(zonedDayBounds(NY, "2026-12-04")));
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("shows an empty day, and a failed page as an empty day", async () => {
    vi.mocked(api.getEventLogs).mockResolvedValueOnce([]);
    renderLogs();
    expect(await screen.findByText("No events on this day.")).toBeInTheDocument();

    vi.mocked(api.getEventLogs).mockRejectedValueOnce(new Error("down"));
    fireEvent.click(screen.getByRole("button", { name: "Previous day" }));
    expect(await screen.findByText("No events on this day.")).toBeInTheDocument();
  });

  it("drops a response for a day the user already left (#302)", async () => {
    let resolveSlow!: (rows: api.EventLogEntry[]) => void;
    vi.mocked(api.getEventLogs)
      .mockReturnValueOnce(new Promise((r) => (resolveSlow = r)))
      .mockResolvedValueOnce([evt({ id: 9, message: "Fresh" })]);
    renderLogs();
    fireEvent.click(await screen.findByRole("button", { name: "Previous day" }));
    expect(await screen.findByText("Fresh")).toBeInTheDocument();
    await act(async () => resolveSlow([evt({ id: 8, message: "Stale" })]));
    expect(screen.queryByText("Stale")).not.toBeInTheDocument();
  });

  // -------------------------------------------------------------------------
  // Live events
  // -------------------------------------------------------------------------

  it("adds a matching live event to the top of today, once", async () => {
    renderLogs();
    await screen.findByText("System started");
    const live = evt({ id: 50, message: "Live one", level: "warning" });
    act(() => wsHandler!({ type: "log_event", data: live }));
    act(() => wsHandler!({ type: "log_event", data: live }));
    act(() => wsHandler!({ type: "zone_status", data: {} }));
    expect(screen.getAllByText("Live one")).toHaveLength(1);
    const rows = document.querySelectorAll(".event-msg");
    expect(rows[0]).toHaveTextContent("Live one");
  });

  it("ignores live events while paused, filtered out, or when today is not shown", async () => {
    renderLogs();
    await screen.findByText("System started");
    fireEvent.click(screen.getByRole("button", { name: "⏸ Pause" }));
    act(() => wsHandler!({ type: "log_event", data: evt({ id: 60, message: "While paused" }) }));
    expect(screen.queryByText("While paused")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "▶ Resume" }));

    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    fireEvent.click(screen.getByRole("button", { name: "Error 3" }));
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    await waitFor(() => expect(lastEventCall().levels).toEqual(["error"]));
    act(() => wsHandler!({ type: "log_event", data: evt({ id: 61, message: "Just info" }) }));
    expect(screen.queryByText("Just info")).not.toBeInTheDocument();
    act(() =>
      wsHandler!({ type: "log_event", data: evt({ id: 62, level: "error", message: "An error" }) })
    );
    expect(await screen.findByText("An error")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Previous day" }));
    await screen.findByRole("heading", { name: /Yesterday/ });
    act(() =>
      wsHandler!({ type: "log_event", data: evt({ id: 63, level: "error", message: "Not here" }) })
    );
    expect(screen.queryByText("Not here")).not.toBeInTheDocument();
  });

  it.each([
    ["category", { categories: ["engine"] }, evt({ category: "ha" })],
    ["search", { q: "drift" }, evt({ message: "Something else" })],
    [
      "thermostat",
      { thermostats: ["climate.up"] },
      evt({ details: { thermostat: "climate.down" } }),
    ],
    ["room", { rooms: ["room-bed"] }, evt({ details: { entity_id: "cover.bed_vent" } })],
  ])("keeps a live event out when the %s filter excludes it", async (_n, _f, entry) => {
    vi.mocked(api.getEventLogs).mockResolvedValue([]);
    renderLogs();
    await screen.findByText("No events on this day.");
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    if ("categories" in _f) fireEvent.click(screen.getByRole("button", { name: "engine 812" }));
    if ("thermostats" in _f)
      fireEvent.click(screen.getByRole("button", { name: "Upstairs 1,102" }));
    if ("rooms" in _f) fireEvent.click(screen.getByRole("button", { name: "Bedroom 38" }));
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    if ("q" in _f) fireEvent.change(screen.getByRole("searchbox"), { target: { value: "drift" } });
    await waitFor(() => expect(api.getEventLogs).toHaveBeenCalledTimes(2));
    act(() => wsHandler!({ type: "log_event", data: { ...entry, id: 70 } }));
    expect(screen.queryByText(entry.message)).not.toBeInTheDocument();
  });

  // -------------------------------------------------------------------------
  // Clearing
  // -------------------------------------------------------------------------

  it("clears the event log after confirmation and reloads the day", async () => {
    vi.mocked(api.clearEventLogs).mockResolvedValue({ cleared: true });
    renderLogs();
    await screen.findByText("System started");
    vi.mocked(api.getEventLogs).mockResolvedValue([]);
    fireEvent.click(screen.getByRole("button", { name: "Clear logs" }));
    fireEvent.click(await screen.findByRole("button", { name: "Clear all logs" }));
    expect(await screen.findByText("No events on this day.")).toBeInTheDocument();
    expect(api.clearEventLogs).toHaveBeenCalled();
  });

  it("cancelling the clear dialog clears nothing", async () => {
    renderLogs();
    await screen.findByText("System started");
    fireEvent.click(screen.getByRole("button", { name: "Clear logs" }));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("button", { name: "Clear all logs" })).not.toBeInTheDocument();
    expect(api.clearEventLogs).not.toHaveBeenCalled();
  });

  // -------------------------------------------------------------------------
  // Cycles tab — same flow
  // -------------------------------------------------------------------------

  it("lists today's cycles as cards with the day's runtime, and expands one", async () => {
    renderLogs();
    fireEvent.click(await screen.findByRole("button", { name: "Cycles" }));
    expect(await screen.findByText("2 cycles · 1 h 5 m running")).toBeInTheDocument();
    expect(screen.getByText("10:00 AM – 10:30 AM")).toBeInTheDocument();
    expect(screen.getByText(/Bedroom ·/)).toBeInTheDocument();
    expect(lastCycleCall()).toEqual(
      expect.objectContaining({ limit: 200, offset: 0, ...zonedDayBounds(NY, TODAY) })
    );

    const head = screen.getByText("10:00 AM – 10:30 AM").closest("button")!;
    fireEvent.click(head);
    expect(head).toHaveAttribute("aria-expanded", "true");
    expect(await screen.findByText("Ended reason")).toBeInTheDocument();
    expect(api.getCycleDetail).toHaveBeenCalledWith("c1");
  });

  it("filters cycles from their own sheet and refreshes on demand", async () => {
    renderLogs();
    fireEvent.click(await screen.findByRole("button", { name: "Cycles" }));
    await screen.findByText("climate.test");
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    const sheet = screen.getByRole("dialog", { name: "Filter cycles" });
    await waitFor(() =>
      expect(within(sheet).getByRole("button", { name: "Cooling 2" })).toBeInTheDocument()
    );
    expect(within(sheet).getByRole("button", { name: "Heating 0" })).toBeInTheDocument();
    fireEvent.click(within(sheet).getByRole("button", { name: "Cooling 2" }));
    fireEvent.click(within(sheet).getByRole("button", { name: "Completed 2" }));
    fireEvent.click(within(sheet).getByRole("button", { name: "Upstairs 2" }));
    fireEvent.click(within(sheet).getByRole("button", { name: "Bedroom 2" }));
    await waitFor(() =>
      expect(lastCycleCall()).toEqual(
        expect.objectContaining({
          modes: ["cooling"],
          outcomes: ["completed"],
          thermostats: ["climate.test"],
          rooms: ["r1"],
        })
      )
    );
    fireEvent.click(within(sheet).getByRole("button", { name: "Reset" }));
    fireEvent.click(within(sheet).getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("dialog", { name: "Filter cycles" })).toBeNull();
    await waitFor(() => expect(lastCycleCall()?.modes ?? []).toEqual([]));

    const calls = vi.mocked(api.getLogs).mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: /Refresh/ }));
    await waitFor(() => expect(vi.mocked(api.getLogs).mock.calls.length).toBe(calls + 1));
  });

  it("shows an empty cycle day and a day with no runtime", async () => {
    vi.mocked(api.getLogs).mockResolvedValue([]);
    vi.mocked(api.getCycleLogSummary).mockResolvedValue({
      ...cycleSummary(),
      days: cycleSummary().days.map((d) => ({ ...d, total: 0, run_seconds: 0, all: 0 })),
    });
    renderLogs();
    fireEvent.click(await screen.findByRole("button", { name: "Cycles" }));
    expect(await screen.findByText("No cycles on this day.")).toBeInTheDocument();
    expect(screen.getByText("0 cycles")).toBeInTheDocument();
  });

  it("still lists cycles when the cycle summary fails", async () => {
    vi.mocked(api.getCycleLogSummary).mockRejectedValue(new Error("down"));
    renderLogs();
    fireEvent.click(await screen.findByRole("button", { name: "Cycles" }));
    expect(await screen.findByText("climate.test")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "cycles per day" })).not.toBeInTheDocument();
  });

  it("names a running cycle's span up to now and a long cycle in hours", async () => {
    vi.mocked(api.getLogs).mockResolvedValue([
      cycle({ id: "run", ended_at: null, ended_reason: null, rooms: {} }),
      cycle({ id: "long", ended_at: "2026-12-05T17:00:00", mode: "heating" }),
    ]);
    renderLogs();
    fireEvent.click(await screen.findByRole("button", { name: "Cycles" }));
    expect(await screen.findByText("10:00 AM – now")).toBeInTheDocument();
    expect(screen.getByText(/No rooms ·/)).toBeInTheDocument();
    expect(screen.getByText("2.0h")).toBeInTheDocument();
  });

  it("updates retention settings", async () => {
    vi.mocked(api.setLogRetention).mockResolvedValue(retention);
    renderLogs();
    fireEvent.click(screen.getByRole("button", { name: "Retention" }));
    fireEvent.change(await screen.findByDisplayValue("7"), { target: { value: "14" } });
    fireEvent.click(screen.getByText("Save"));
    await waitFor(() =>
      expect(api.setLogRetention).toHaveBeenCalledWith(
        expect.objectContaining({ event_log_retention_days: 14 })
      )
    );
  });
});
