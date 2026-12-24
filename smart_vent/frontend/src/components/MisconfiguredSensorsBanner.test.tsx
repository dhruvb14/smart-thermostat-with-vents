// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import MisconfiguredSensorsBanner, {
  MISCONFIGURED_SENSORS_ISSUE_URL,
} from "./MisconfiguredSensorsBanner";
import * as api from "../api";
import type { IgnoredSensor, SensorHealth, StaleRoom } from "../api";
import { notifyStateChanged } from "../stateEvents";

vi.mock("../api");

const humidity: IgnoredSensor = {
  entity_id: "sensor.den_humidity",
  reason: "not_temperature",
  device_class: "humidity",
  unit: "%",
  detail: "measures humidity in %",
};

const room = (over: Partial<StaleRoom> = {}): StaleRoom => ({
  room_id: "room-1",
  room_name: "Den",
  thermostat_entity_id: "climate.downstairs",
  stale_sensors: [],
  ignored_sensors: [humidity],
  ...over,
});

const health = (rooms: StaleRoom[]): SensorHealth => ({ stale_after_min: 30, rooms });

const renderBanner = () =>
  render(
    <MemoryRouter>
      <MisconfiguredSensorsBanner />
    </MemoryRouter>
  );

describe("MisconfiguredSensorsBanner (#782)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("renders nothing when no room has a non-temperature sensor", async () => {
    // A room listed only for a stale sensor is the stale banner's job.
    vi.mocked(api.getSensorHealth).mockResolvedValue(
      health([
        room({
          ignored_sensors: [],
          stale_sensors: [{ entity_id: "sensor.t", age_seconds: 9000, reason: "stale" }],
        }),
      ])
    );
    const { container } = renderBanner();
    await waitFor(() => expect(api.getSensorHealth).toHaveBeenCalled());
    expect(container.firstChild).toBeNull();
  });

  it("names the room, the sensor and what it measures, links Rooms and the issue, and cannot be dismissed", async () => {
    vi.mocked(api.getSensorHealth).mockResolvedValue(health([room()]));
    renderBanner();
    const banner = await screen.findByTestId("misconfigured-sensors-banner");
    expect(banner).toHaveTextContent("A room sensor is not measuring temperature");
    expect(banner).toHaveTextContent("Den: sensor.den_humidity (measures humidity in %)");
    expect(banner).toHaveTextContent("This notice stays until the sensor is removed.");
    expect(screen.getByRole("link", { name: "Rooms" })).toHaveAttribute("href", "/rooms");
    expect(screen.getByRole("link", { name: "Why this changed" })).toHaveAttribute(
      "href",
      MISCONFIGURED_SENSORS_ISSUE_URL
    );
    expect(MISCONFIGURED_SENSORS_ISSUE_URL).toMatch(/\/issues\/782$/);
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("uses plural wording for several sensors", async () => {
    vi.mocked(api.getSensorHealth).mockResolvedValue(
      health([
        room(),
        room({
          room_id: "room-2",
          room_name: "Study",
          ignored_sensors: [
            { ...humidity, entity_id: "sensor.study_battery", detail: "measures battery in %" },
          ],
        }),
      ])
    );
    renderBanner();
    const banner = await screen.findByTestId("misconfigured-sensors-banner");
    expect(banner).toHaveTextContent("2 room sensors are not measuring temperature");
    expect(banner).toHaveTextContent(
      "These sensors are on a room's Temperature Sensors list but do not"
    );
    expect(banner).toHaveTextContent("This notice stays until every one is removed.");
    expect(banner).toHaveTextContent("Study: sensor.study_battery (measures battery in %)");
  });

  it("goes away as soon as a room's sensor list changes and the fix is seen", async () => {
    vi.mocked(api.getSensorHealth).mockResolvedValueOnce(health([room()]));
    renderBanner();
    await screen.findByTestId("misconfigured-sensors-banner");

    vi.mocked(api.getSensorHealth).mockResolvedValueOnce(health([]));
    act(() => notifyStateChanged("room-sensors"));

    await waitFor(() => expect(screen.queryByTestId("misconfigured-sensors-banner")).toBeNull());
  });

  it("keeps what it shows on a failed poll, and drops a stale response", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let resolveSlow: (h: SensorHealth) => void = () => {};
    vi.mocked(api.getSensorHealth)
      .mockResolvedValueOnce(health([room()]))
      .mockRejectedValueOnce(new Error("network blip"))
      .mockReturnValueOnce(new Promise((r) => (resolveSlow = r)))
      .mockResolvedValueOnce(health([]));
    renderBanner();
    await screen.findByTestId("misconfigured-sensors-banner");

    await act(async () => {
      vi.advanceTimersByTime(30_000); // poll fails
    });
    expect(screen.getByTestId("misconfigured-sensors-banner")).toBeInTheDocument();

    await act(async () => {
      vi.advanceTimersByTime(30_000); // slow poll starts
    });
    act(() => notifyStateChanged("room-sensors")); // the fix's recheck overtakes it
    await waitFor(() => expect(screen.queryByTestId("misconfigured-sensors-banner")).toBeNull());

    await act(async () => resolveSlow(health([room()])));
    expect(screen.queryByTestId("misconfigured-sensors-banner")).toBeNull();
  });
});
