// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * The Thermostats page's collapsible sections (Issue #786): default state,
 * summaries, the Edited chip and Save bar, Discard, collapsing a whole card,
 * Expand/Collapse all, the House-wide section, deep links, and the parity
 * check that every rendered section is in `thermostatSections.json` (which
 * is also what the E2E suite takes one golden per entry of).
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import Thermostats from "./Thermostats";
import * as api from "../api";
import { ecoThermostatDefaults } from "../testFixtures";
import sections from "../thermostatSections.json";

vi.mock("../api");

const config = (id: string, name: string, extra: Partial<api.ThermostatConfig> = {}) =>
  ({
    thermostat_entity_id: id,
    name,
    default_temp: null,
    min_setpoint: 60,
    max_setpoint: 80,
    deadband: 0.5,
    max_vent_closed_min: 0,
    total_vents_count: 10,
    has_bypass_damper: false,
    min_open_vents_fraction: 0.333,
    overshoot_delta: 1,
    cycle_timeout_hours: 2,
    reconciliation_interval_min: 0,
    vacation_hvac_mode: "single",
    vacation_safety_cycles: true,
    min_cycle_runtime_min: 0,
    min_cycle_offtime_min: 0,
    cooling_lockout_below_f: null,
    overflow_during_min_runtime: true,
    unavailable_abort_after_min: 5,
    ...ecoThermostatDefaults,
    ...extra,
  }) as api.ThermostatConfig;

const DOWN = "climate.down";
const UP = "climate.up";

beforeEach(() => {
  vi.clearAllMocks();
  window.location.hash = "";
  vi.mocked(api.getEntityStates).mockResolvedValue({});
  vi.mocked(api.getThermostats).mockResolvedValue([
    config(DOWN, "Downstairs"),
    config(UP, "Upstairs", { total_vents_count: null }),
  ]);
  vi.mocked(api.getRooms).mockResolvedValue([
    { id: "r1", name: "Room 1", thermostat_entity_id: DOWN } as api.Room,
    { id: "r2", name: "Room 2", thermostat_entity_id: UP } as api.Room,
    { id: "r3", name: "Room 3", thermostat_entity_id: UP } as api.Room,
  ]);
  vi.mocked(api.getOutsideTempEntity).mockResolvedValue({
    entity_id: "sensor.outside",
    current_value: 70,
  });
  vi.mocked(api.getSensorStaleness).mockResolvedValue({ stale_after_min: 30 });
  vi.mocked(api.getHAEntities).mockResolvedValue([]);
});

afterEach(() => {
  window.location.hash = "";
});

const settled = async () => {
  await screen.findByText("Downstairs");
  for (let i = 0; i < 3; i++) await act(async () => {});
};

// The airflow banner names a thermostat too, so look for the name in a card header.
const cardOf = (name: string) =>
  screen
    .getAllByText(name)
    .find((el) => el.closest(".tsec-card-head"))!
    .closest(".card") as HTMLElement;
const sectionIn = (card: HTMLElement, id: string) =>
  within(card).getByTestId(`thermo-section-${id}`);
// By selector, not role: a section inside a collapsed card is hidden, and
// role queries skip hidden elements.
const toggleOf = (el: HTMLElement) => el.querySelector("h3.tsec-heading > button") as HTMLElement;
const headOf = (name: string) =>
  cardOf(name).querySelector(".tsec-card-head > .tsec-toggle") as HTMLElement;
const openCard = (name: string) => fireEvent.click(headOf(name));

describe("Thermostats — collapsible sections (#786)", () => {
  it("renders exactly the sections in the manifest, all collapsed, in collapsed cards", async () => {
    const { container } = render(<Thermostats />);
    await settled();

    const rendered = new Set(
      [...container.querySelectorAll("[data-testid^='thermo-section-']")].map((el) =>
        el.getAttribute("data-testid")!.replace("thermo-section-", "")
      )
    );
    expect(rendered).toEqual(new Set(sections.map((s) => s.id)));

    for (const toggle of container.querySelectorAll(".tsec > h3 > button")) {
      expect(toggle).toHaveAttribute("aria-expanded", "false");
      const panel = document.getElementById(toggle.getAttribute("aria-controls")!)!;
      expect(panel).not.toBeVisible();
    }
    expect(headOf("Downstairs")).toHaveAttribute("aria-expanded", "false");
    expect(headOf("Upstairs")).toHaveAttribute("aria-expanded", "false");
  });

  it("summarises each section on its header and opens it on click", async () => {
    render(<Thermostats />);
    await settled();
    openCard("Downstairs");
    const limits = sectionIn(cardOf("Downstairs"), "limits");
    expect(limits).toHaveTextContent("60–80°F · deadband 0.5°F · overshoot 1°F");

    const minInput = document.getElementById(`thermo-${DOWN}-min_setpoint`)!;
    expect(minInput).not.toBeVisible();
    fireEvent.click(toggleOf(limits));
    expect(toggleOf(limits)).toHaveAttribute("aria-expanded", "true");
    expect(minInput).toBeVisible();
    fireEvent.click(toggleOf(limits));
    expect(minInput).not.toBeVisible();
  });

  it("keeps a warning on a collapsed section and on a collapsed card", async () => {
    render(<Thermostats />);
    await settled();
    const up = cardOf("Upstairs");
    expect(sectionIn(up, "airflow")).toHaveTextContent("Airflow floor not set");

    const head = headOf("Upstairs");
    expect(head).toHaveAttribute("aria-expanded", "false");
    expect(head).toHaveTextContent("2 rooms · 60–80°F · Eco off · Fan off");
    expect(within(head).getByText("Airflow floor not set")).toBeInTheDocument();
    expect(document.getElementById(`thermo-${UP}-name`)).not.toBeVisible();

    // A collapsed card with nothing wrong shows no chip; one room is singular.
    const downHead = headOf("Downstairs");
    expect(downHead).toHaveTextContent("1 room · 60–80°F");
    expect(downHead.querySelector(".badge")).toBeNull();
    fireEvent.click(head);
    expect(document.getElementById(`thermo-${UP}-name`)).toBeVisible();
  });

  it("marks the edited section, offers Save and Discard, and Discard restores", async () => {
    render(<Thermostats />);
    await settled();
    const card = cardOf("Downstairs");
    expect(within(card).queryByTestId("thermo-save-bar")).toBeNull();

    openCard("Downstairs");
    fireEvent.click(toggleOf(sectionIn(card, "limits")));
    const min = document.getElementById(`thermo-${DOWN}-min_setpoint`) as HTMLInputElement;
    fireEvent.change(min, { target: { value: "62" } });

    expect(within(sectionIn(card, "limits")).getByText("Edited")).toBeInTheDocument();
    expect(within(sectionIn(card, "eco")).queryByText("Edited")).toBeNull();
    const bar = within(card).getByTestId("thermo-save-bar");
    expect(bar).toHaveTextContent("Unsaved changes in Setpoint limits");
    // The summary follows the form as you type.
    expect(sectionIn(card, "limits")).toHaveTextContent("62–80°F");

    // Collapsing the card keeps the edit in view: an Edited chip on its
    // header, and the Save bar (which lives outside the card body).
    openCard("Downstairs");
    expect(within(headOf("Downstairs")).getByText("Edited")).toBeInTheDocument();
    expect(within(card).getByTestId("thermo-save-bar")).toBeVisible();
    openCard("Downstairs");

    fireEvent.click(within(bar).getByRole("button", { name: "Discard" }));
    expect(min.value).toBe("60");
    expect(within(card).queryByTestId("thermo-save-bar")).toBeNull();
  });

  it("names no section when only the friendly name changed", async () => {
    render(<Thermostats />);
    await settled();
    const card = cardOf("Downstairs");
    fireEvent.change(document.getElementById(`thermo-${DOWN}-name`)!, {
      target: { value: "Down" },
    });
    expect(within(card).getByTestId("thermo-save-bar")).toHaveTextContent(/^Unsaved changes/);
    expect(within(card).getByTestId("thermo-save-bar")).not.toHaveTextContent(" in ");
  });

  it("saves from the bar and shows the result there", async () => {
    vi.mocked(api.updateThermostat).mockImplementation(async (_id, body) => ({
      ...config(DOWN, "Downstairs"),
      ...(body as api.ThermostatConfig),
      min_setpoint: 62,
    }));
    render(<Thermostats />);
    await settled();
    const card = cardOf("Downstairs");
    fireEvent.change(document.getElementById(`thermo-${DOWN}-min_setpoint`)!, {
      target: { value: "62" },
    });
    fireEvent.click(within(card).getByRole("button", { name: "Save changes" }));
    expect(await within(card).findByText("Saved!")).toBeInTheDocument();
    // The echo is the new baseline, so nothing is left to discard.
    expect(within(card).queryByRole("button", { name: "Discard" })).toBeNull();
    expect(within(sectionIn(card, "limits")).queryByText("Edited")).toBeNull();
  });

  it("expands and collapses everything from the page header", async () => {
    render(<Thermostats />);
    await settled();
    // One card already open still counts as "not everything open".
    openCard("Upstairs");

    fireEvent.click(screen.getByRole("button", { name: "Expand all" }));
    for (const toggle of document.querySelectorAll(".tsec > h3 > button")) {
      expect(toggle).toHaveAttribute("aria-expanded", "true");
    }
    // Expand all opens every card too.
    expect(document.getElementById(`thermo-${UP}-name`)).toBeVisible();
    expect(document.getElementById(`thermo-${DOWN}-name`)).toBeVisible();

    fireEvent.click(screen.getByRole("button", { name: "Collapse all" }));
    for (const toggle of document.querySelectorAll(".tsec > h3 > button")) {
      expect(toggle).toHaveAttribute("aria-expanded", "false");
    }
    // ...and Collapse all returns the cards to their summary rows.
    expect(document.getElementById(`thermo-${UP}-name`)).not.toBeVisible();
    expect(screen.getByRole("button", { name: "Expand all" })).toBeInTheDocument();
  });

  it("summarises the House-wide settings and keeps the summary current", async () => {
    vi.mocked(api.setSensorStaleness).mockResolvedValue({ stale_after_min: 45 });
    render(<Thermostats />);
    await settled();
    const house = screen.getByTestId("thermo-section-house");
    await waitFor(() =>
      expect(house).toHaveTextContent(
        "Outside sensor: sensor.outside · readings go stale after 30 min"
      )
    );

    fireEvent.click(toggleOf(house));
    const minutes = await screen.findByLabelText(/^Minutes$/i);
    fireEvent.change(minutes, { target: { value: "45" } });
    fireEvent.click(within(house).getByRole("button", { name: /^Save$/i }));
    await waitFor(() => expect(house).toHaveTextContent("readings go stale after 45 min"));
  });

  it("says so when no outside sensor is configured", async () => {
    vi.mocked(api.getOutsideTempEntity).mockResolvedValue({ entity_id: null, current_value: null });
    vi.mocked(api.getSensorStaleness).mockRejectedValue(new Error("down"));
    render(<Thermostats />);
    await settled();
    await waitFor(() =>
      expect(screen.getByTestId("thermo-section-house")).toHaveTextContent("No outside sensor")
    );
    expect(screen.getByTestId("thermo-section-house")).not.toHaveTextContent("stale after");
  });

  it("opens and scrolls to a deep-linked section on load", async () => {
    // test/setup.ts stubs scrollIntoView with a shared vi.fn().
    const scroll = vi.mocked(HTMLElement.prototype.scrollIntoView);
    scroll.mockClear();
    window.location.hash = `#thermostat-${UP}-eco`;
    render(<Thermostats />);
    await settled();
    const eco = sectionIn(cardOf("Upstairs"), "eco");
    await waitFor(() => expect(toggleOf(eco)).toHaveAttribute("aria-expanded", "true"));
    expect(headOf("Upstairs")).toHaveAttribute("aria-expanded", "true");
    expect(headOf("Downstairs")).toHaveAttribute("aria-expanded", "false");
    await waitFor(() => expect(scroll).toHaveBeenCalled());
    expect(toggleOf(sectionIn(cardOf("Downstairs"), "eco"))).toHaveAttribute(
      "aria-expanded",
      "false"
    );
  });

  it("opens a deep-linked section of a collapsed card, and the House-wide section on hashchange", async () => {
    render(<Thermostats />);
    await settled();
    const head = headOf("Upstairs");
    expect(head).toHaveAttribute("aria-expanded", "false");

    await act(async () => {
      window.location.hash = `#thermostat-${UP}-fan`;
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(head).toHaveAttribute("aria-expanded", "true");
    expect(toggleOf(sectionIn(cardOf("Upstairs"), "fan"))).toHaveAttribute("aria-expanded", "true");

    await act(async () => {
      window.location.hash = "#thermostats-house";
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(toggleOf(screen.getByTestId("thermo-section-house"))).toHaveAttribute(
      "aria-expanded",
      "true"
    );

    // An unrelated hash changes nothing.
    await act(async () => {
      window.location.hash = "#somewhere-else";
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(toggleOf(sectionIn(cardOf("Downstairs"), "fan"))).toHaveAttribute(
      "aria-expanded",
      "false"
    );
  });
});
