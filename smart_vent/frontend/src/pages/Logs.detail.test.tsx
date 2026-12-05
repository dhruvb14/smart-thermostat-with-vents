// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import Logs from "./Logs";
import * as api from "../api";

vi.mock("../api");

const mockRetention = {
  event_log_retention_days: 7,
  cycle_log_retention_days: 30,
  metrics_retention_days: 365,
};

const mockEventLogs: api.EventLogEntry[] = [
  {
    id: 1,
    timestamp: "2024-01-01T12:00:00",
    message: "System started",
    level: "info",
    category: "system",
    details: null,
  },
];

const mockCycleLogs: api.CycleLog[] = [
  {
    id: "c1",
    thermostat_entity_id: "climate.test",
    started_at: "2024-01-01T12:00:00",
    ended_at: "2024-01-01T13:00:00",
    mode: "cool",
    rooms: { r1: { name: "Living Room", target: 72, source: "schedule" } },
  },
];

const mockCycleDetail: api.CycleDetail = {
  cycle: mockCycleLogs[0],
  rooms: [
    {
      room_id: "r1",
      name: "Living Room",
      source: "schedule",
      target_temp: 72,
      reached_at: "2024-01-01T12:30:00",
      vent_closed_at: "2024-01-01T12:45:00",
      temp_at_start: 78,
      temp_at_end: 72,
      trigger_detail: { source: "schedule", start_time: "12:00:00", end_time: "13:00:00" },
      joined_at: "2024-01-01T12:05:00",
    },
  ],
  vent_events: [
    {
      id: 1,
      timestamp: "2024-01-01T12:01:00",
      entity_id: "cover.living",
      room_id: "r1",
      action: "open",
      reason: "cycle start",
    },
  ],
  setpoint_history: [{ id: 1, timestamp: "2024-01-01T12:00:00", setpoint: 72, reason: "schedule" }],
};

const mockTempSamples: api.CycleTempSample[] = [
  {
    id: 1,
    cycle_id: "c1",
    room_id: "r1",
    timestamp: "2024-01-01T12:00:00",
    room_temp: 78,
    thermostat_temp: 77,
    setpoint: 72,
  },
  {
    id: 2,
    cycle_id: "c1",
    room_id: "r1",
    timestamp: "2024-01-01T12:30:00",
    room_temp: 72,
    thermostat_temp: 73,
    setpoint: 72,
  },
];

// The expanded cycle card: detail sections, the chart modal, overflow and Eco
// Mode. Ported from the pre-redesign Logs.test.tsx; the cards now sit in the
// Cycles tab's day view, but the expanded body is the same CycleExpanded.
describe("Logs — expanded cycle", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getLogs).mockResolvedValue(mockCycleLogs);
    vi.mocked(api.getEventLogs).mockResolvedValue(mockEventLogs);
    vi.mocked(api.getLogRetention).mockResolvedValue(mockRetention);
    vi.mocked(api.connectWS).mockReturnValue(() => {});
    vi.mocked(api.getEventLogSummary).mockResolvedValue({
      start: "2026-11-22",
      end: "2026-12-05",
      day: "2026-12-05",
      days: [],
      facets: { level: [], category: [], thermostat: [], room: [] },
    });
    vi.mocked(api.getCycleLogSummary).mockResolvedValue({
      start: "2026-11-22",
      end: "2026-12-05",
      day: "2026-12-05",
      days: [],
      facets: { mode: [], outcome: [], thermostat: [], room: [] },
    });
  });

  it("loads cycle detail when a cycle row is expanded", async () => {
    vi.mocked(api.getCycleDetail).mockResolvedValue(mockCycleDetail);
    render(<Logs />);

    fireEvent.click(screen.getByRole("button", { name: "Cycles" }));
    const row = await screen.findByText(/climate\.test/i);
    fireEvent.click(row);

    await waitFor(() => {
      expect(api.getCycleDetail).toHaveBeenCalledWith("c1");
    });
    // Detail sections render
    expect(await screen.findByText(/Vent activity/i)).toBeInTheDocument();
    expect(screen.getByText(/Setpoint history/i)).toBeInTheDocument();
    expect(screen.getByText("cover.living")).toBeInTheDocument();
  });

  it("labels a safety-protection room in the cycle detail (Issue #367)", async () => {
    vi.mocked(api.getCycleDetail).mockResolvedValue({
      ...mockCycleDetail,
      rooms: [
        {
          ...mockCycleDetail.rooms[0],
          source: "safety",
          trigger_detail: { source: "safety", target: 75.5 },
        },
      ],
    });
    render(<Logs />);

    fireEvent.click(screen.getByRole("button", { name: "Cycles" }));
    fireEvent.click(await screen.findByText(/climate\.test/i));

    expect(await screen.findByText(/safety protection/i)).toBeInTheDocument();
  });

  it("opens the temperature chart modal for a room", async () => {
    vi.mocked(api.getCycleDetail).mockResolvedValue(mockCycleDetail);
    vi.mocked(api.getCycleTempSamples).mockResolvedValue(mockTempSamples);
    render(<Logs />);

    fireEvent.click(screen.getByRole("button", { name: "Cycles" }));
    fireEvent.click(await screen.findByText(/climate\.test/i));

    const chartBtn = await screen.findByRole("button", { name: "View chart" });
    fireEvent.click(chartBtn);

    await waitFor(() => {
      expect(api.getCycleTempSamples).toHaveBeenCalledWith("c1", "r1");
    });
    expect(await screen.findByText(/Temperature — Living Room/i)).toBeInTheDocument();
    expect(screen.getByText(/Room avg/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => {
      expect(screen.queryByText(/Temperature — Living Room/i)).not.toBeInTheDocument();
    });
  });

  it("shows an empty state when the temp chart has no samples", async () => {
    vi.mocked(api.getCycleDetail).mockResolvedValue(mockCycleDetail);
    vi.mocked(api.getCycleTempSamples).mockResolvedValue([]);
    render(<Logs />);

    fireEvent.click(screen.getByRole("button", { name: "Cycles" }));
    fireEvent.click(await screen.findByText(/climate\.test/i));
    fireEvent.click(await screen.findByRole("button", { name: "View chart" }));

    expect(await screen.findByText(/No temperature samples recorded/i)).toBeInTheDocument();
  });
  it("flags overflow cycles and renders the overflow rooms section (Issue #254)", async () => {
    vi.mocked(api.getLogs).mockResolvedValue([{ ...mockCycleLogs[0], had_overflow: true }]);
    vi.mocked(api.getCycleDetail).mockResolvedValue({
      ...mockCycleDetail,
      cycle: { ...mockCycleLogs[0], had_overflow: true },
      rooms: [
        { ...mockCycleDetail.rooms[0], role: "active" },
        {
          room_id: "r_office",
          name: "Office",
          source: null,
          target_temp: 70,
          reached_at: null,
          vent_closed_at: "2024-01-01T12:50:00",
          temp_at_start: 75,
          temp_at_end: 71,
          trigger_detail: { overflow: true, tier: 1 },
          joined_at: "2024-01-01T12:40:00",
          role: "overflow",
        },
      ],
    });
    render(<Logs />);

    fireEvent.click(screen.getByRole("button", { name: "Cycles" }));
    // The card carries the overflow badge (matched precisely: a bare
    // `findAllByText(/overflow/i)` also matches the expanded section's
    // heading, and `.not.toHaveLength(0)` on it can never fail).
    const badge = await screen.findByTitle(/Redirected surplus air/i);
    expect(badge).toHaveTextContent("overflow");
    expect(badge).toHaveClass("badge-purple");

    fireEvent.click(await screen.findByText(/climate\.test/i));

    // The dedicated overflow section renders with the redirected room + tier.
    expect(await screen.findByText(/Overflow rooms/i)).toBeInTheDocument();
    expect(screen.getByText(/min-runtime redirect/i)).toBeInTheDocument();
    expect(screen.getByText("Office")).toBeInTheDocument();
    expect(screen.getByText(/tier 1/i)).toBeInTheDocument();
  });

  it("flags an eco cycle with a badge and shows the requested→effective target in detail (#404)", async () => {
    vi.mocked(api.getLogs).mockResolvedValue([{ ...mockCycleLogs[0], eco_active: true }]);
    vi.mocked(api.getCycleDetail).mockResolvedValue({
      ...mockCycleDetail,
      cycle: { ...mockCycleLogs[0], eco_active: true },
      rooms: [
        {
          ...mockCycleDetail.rooms[0],
          eco_active: true,
          requested_target: 72,
          effective_target: 74,
          target_temp: 74,
        },
      ],
    });
    render(<Logs />);

    fireEvent.click(screen.getByRole("button", { name: "Cycles" }));
    // The card carries the Eco Mode badge.
    expect(await screen.findByText("Eco Mode")).toBeInTheDocument();

    // Expand → the per-room Target cell shows requested → relaxed effective.
    fireEvent.click(await screen.findByText(/climate\.test/i));
    const cell = await screen.findByTitle(/Eco Mode relaxed this room's target/i);
    expect(cell).toHaveTextContent("72.0°F → 🌿 74.0°F");
  });

  it("shows the outdoor temperature at cycle start → end in the expanded cycle", async () => {
    // The outdoor reading is the Eco Mode input — surfacing it in the summary
    // cards lets the user reconstruct WHY a target was relaxed by how much.
    vi.mocked(api.getLogs).mockResolvedValue([
      {
        ...mockCycleLogs[0],
        eco_active: true,
        outside_temp_at_start: 93,
        outside_temp_at_end: 91.5,
      },
    ]);
    vi.mocked(api.getCycleDetail).mockResolvedValue(mockCycleDetail);
    render(<Logs />);

    fireEvent.click(screen.getByRole("button", { name: "Cycles" }));
    fireEvent.click(await screen.findByText(/climate\.test/i));

    const card = await screen.findByTitle(/Outdoor temperature at cycle start/i);
    // Eco-active cycles flag the card with the leaf so the connection to the
    // relaxed room targets below is visible.
    expect(card).toHaveTextContent("Outside temp 🌿");
    expect(card).toHaveTextContent("93.0°F → 91.5°F");
  });

  it("renders the outside-temp card with dashes when no outdoor reading was captured", async () => {
    vi.mocked(api.getCycleDetail).mockResolvedValue(mockCycleDetail);
    render(<Logs />);

    fireEvent.click(screen.getByRole("button", { name: "Cycles" }));
    fireEvent.click(await screen.findByText(/climate\.test/i));

    const card = await screen.findByTitle(/Outdoor temperature at cycle start/i);
    expect(card).toHaveTextContent("Outside temp");
    expect(card).not.toHaveTextContent("🌿");
    expect(card).toHaveTextContent("— → —");
  });

  it("omits the overflow section for cycles without overflow rooms", async () => {
    vi.mocked(api.getCycleDetail).mockResolvedValue(mockCycleDetail);
    render(<Logs />);

    fireEvent.click(screen.getByRole("button", { name: "Cycles" }));
    fireEvent.click(await screen.findByText(/climate\.test/i));

    expect(await screen.findByText(/Vent activity/i)).toBeInTheDocument();
    expect(screen.queryByText(/Overflow rooms/i)).not.toBeInTheDocument();
  });
});
