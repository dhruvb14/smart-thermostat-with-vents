// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { buildTimeZoneContext } from "../contexts";
import { DayStrip, type StripDay } from "./LogDayBrowser";

// The strip's paging buttons: what makes the whole retention window
// reachable 14 days at a time. Each renders only where there is somewhere to
// go, so a strip already at both ends (the CI demo week) looks exactly as it
// did before paging existed.
const tz = buildTimeZoneContext("America/New_York");
const days: StripDay[] = [
  { date: "2026-12-04", total: 3, all: 3 },
  { date: "2026-12-05", total: 5, all: 5 },
];

function renderStrip(props: { onOlder?: () => void; onNewer?: () => void }) {
  return render(
    <DayStrip
      tz={tz}
      days={days}
      selected="2026-12-05"
      today="2026-12-05"
      noun="events"
      onSelect={() => {}}
      {...props}
    />
  );
}

describe("DayStrip paging", () => {
  it("renders no paging buttons when neither direction is offered", () => {
    renderStrip({});
    expect(screen.queryByRole("button", { name: "Older days" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Newer days" })).not.toBeInTheDocument();
  });

  it("puts Older first and Newer last, and calls each handler", () => {
    const onOlder = vi.fn();
    const onNewer = vi.fn();
    renderStrip({ onOlder, onNewer });
    const buttons = screen.getAllByRole("button");
    expect(buttons[0]).toHaveAccessibleName("Older days");
    expect(buttons[buttons.length - 1]).toHaveAccessibleName("Newer days");

    fireEvent.click(buttons[0]);
    expect(onOlder).toHaveBeenCalledTimes(1);
    fireEvent.click(buttons[buttons.length - 1]);
    expect(onNewer).toHaveBeenCalledTimes(1);
  });
});
