// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import VersionCard from "./VersionCard";
import * as api from "../api";
import { TimeZoneContext, buildTimeZoneContext } from "../contexts";
import { notifyStateChanged, onStateChanged } from "../stateEvents";

vi.mock("../api");

const tz = buildTimeZoneContext("America/New_York");

function check(over: Partial<api.UpdateCheck> = {}): api.UpdateCheck {
  return {
    current_version: "0.45.0",
    channel: "stable",
    latest_version: "0.45.0",
    update_available: false,
    checked_at: "2025-06-04T14:00:00+00:00",
    status: "ok",
    dismissed_version: null,
    dismissed: false,
    ...over,
  };
}

function renderCard() {
  return render(
    <TimeZoneContext.Provider value={tz}>
      <VersionCard />
    </TimeZoneContext.Provider>
  );
}

describe("VersionCard (Issue #828)", () => {
  beforeEach(() => vi.clearAllMocks());

  it("shows Loading until the first check answers", () => {
    vi.mocked(api.getUpdateCheck).mockReturnValue(new Promise(() => {}));
    renderCard();
    expect(screen.getByText("Loading…")).toBeInTheDocument();
  });

  it("shows the running version, channel and when it was checked", async () => {
    vi.mocked(api.getUpdateCheck).mockResolvedValue(check());
    renderCard();
    expect(await screen.findByText("0.45.0")).toBeInTheDocument();
    expect(screen.getByText("(stable)")).toBeInTheDocument();
    expect(screen.getByTestId("version-summary")).toHaveTextContent("This is the latest version.");
    const checked = screen.getByText(`Checked ${tz.format("2025-06-04T14:00:00+00:00")}`);
    expect(checked).toHaveAttribute("title", tz.tooltip("2025-06-04T14:00:00+00:00"));
    expect(api.getUpdateCheck).toHaveBeenCalledWith(false);
  });

  it("says an update is available, and that its banner was dismissed", async () => {
    vi.mocked(api.getUpdateCheck).mockResolvedValue(
      check({
        latest_version: "0.46.0",
        update_available: true,
        dismissed: true,
        dismissed_version: "0.46.0",
      })
    );
    renderCard();
    expect(await screen.findByTestId("version-summary")).toHaveTextContent(
      "Plenum 0.46.0 is available. Update it from the add-on's page in Home Assistant. You dismissed the banner for this version."
    );
  });

  it("says an update is available without the dismissed note", async () => {
    vi.mocked(api.getUpdateCheck).mockResolvedValue(
      check({
        channel: "beta",
        current_version: "0.46.0-beta.2",
        latest_version: "0.46.0-beta.3",
        update_available: true,
      })
    );
    renderCard();
    expect(await screen.findByTestId("version-summary")).toHaveTextContent(
      "Plenum (Beta) 0.46.0-beta.3 is available. Update it from the add-on's page in Home Assistant."
    );
    expect(screen.getByText("(beta)")).toBeInTheDocument();
  });

  it("says GitHub could not be reached", async () => {
    vi.mocked(api.getUpdateCheck).mockResolvedValue(
      check({ status: "unavailable", latest_version: null })
    );
    renderCard();
    expect(await screen.findByTestId("version-summary")).toHaveTextContent(
      "Could not reach GitHub to check for a newer version. Plenum keeps running normally; try again later."
    );
  });

  it("explains a dev build and disables Check now", async () => {
    vi.mocked(api.getUpdateCheck).mockResolvedValue(
      check({
        current_version: "dev",
        channel: null,
        latest_version: null,
        checked_at: null,
        status: "not_applicable",
      })
    );
    renderCard();
    expect(await screen.findByTestId("version-summary")).toHaveTextContent(
      "This is a development build, so Plenum does not check GitHub for updates."
    );
    expect(screen.queryByText(/^Checked /)).not.toBeInTheDocument();
    expect(screen.queryByText("(stable)")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Check now" })).toBeDisabled();
  });

  it("warns when the version cannot be loaded", async () => {
    vi.mocked(api.getUpdateCheck).mockRejectedValue(new Error("HTTP 500"));
    renderCard();
    expect(await screen.findByText("Could not load the running version.")).toBeInTheDocument();
  });

  it("Check now skips the cache, shows progress and tells the banner", async () => {
    vi.mocked(api.getUpdateCheck).mockResolvedValueOnce(check());
    renderCard();
    await screen.findByText("0.45.0");
    let resolve: (value: api.UpdateCheck) => void = () => {};
    vi.mocked(api.getUpdateCheck).mockReturnValueOnce(new Promise((r) => (resolve = r)));
    vi.mocked(api.getUpdateCheck).mockResolvedValue(
      check({ latest_version: "0.46.0", update_available: true })
    );
    const heard = vi.fn();
    const off = onStateChanged("update-check", heard);
    fireEvent.click(screen.getByRole("button", { name: "Check now" }));
    expect(screen.getByRole("button", { name: "Checking…" })).toBeDisabled();
    expect(api.getUpdateCheck).toHaveBeenLastCalledWith(true);
    await act(async () => resolve(check({ latest_version: "0.46.0", update_available: true })));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Check now" })).not.toBeDisabled()
    );
    expect(heard).toHaveBeenCalled();
    expect(screen.getByTestId("version-summary")).toHaveTextContent("Plenum 0.46.0 is available.");
    off();
  });

  it("a failed Check now after a good load keeps a warning, and a later success clears it", async () => {
    vi.mocked(api.getUpdateCheck).mockRejectedValueOnce(new Error("HTTP 500"));
    renderCard();
    expect(await screen.findByText("Could not load the running version.")).toBeInTheDocument();
    vi.mocked(api.getUpdateCheck).mockResolvedValue(check());
    fireEvent.click(screen.getByRole("button", { name: "Check now" }));
    expect(await screen.findByText("0.45.0")).toBeInTheDocument();
    expect(screen.queryByText("Could not load the running version.")).not.toBeInTheDocument();
  });

  it("refetches when the banner is dismissed", async () => {
    vi.mocked(api.getUpdateCheck).mockResolvedValueOnce(
      check({ latest_version: "0.46.0", update_available: true })
    );
    renderCard();
    await screen.findByText("0.45.0");
    vi.mocked(api.getUpdateCheck).mockResolvedValueOnce(
      check({ latest_version: "0.46.0", update_available: true, dismissed: true })
    );
    act(() => notifyStateChanged("update-check"));
    expect(await screen.findByText(/You dismissed the banner/)).toBeInTheDocument();
  });

  it("ignores a response that a newer request overtook, success or failure", async () => {
    let resolveFirst: (value: api.UpdateCheck) => void = () => {};
    let rejectSecond: (e: Error) => void = () => {};
    vi.mocked(api.getUpdateCheck)
      .mockReturnValueOnce(new Promise((resolve) => (resolveFirst = resolve)))
      .mockReturnValueOnce(new Promise((_resolve, reject) => (rejectSecond = reject)))
      .mockResolvedValueOnce(check({ current_version: "0.45.1" }));
    renderCard();
    act(() => notifyStateChanged("update-check"));
    act(() => notifyStateChanged("update-check"));
    await waitFor(() => expect(api.getUpdateCheck).toHaveBeenCalledTimes(3));
    expect(await screen.findByText("0.45.1")).toBeInTheDocument();
    await act(async () => resolveFirst(check({ current_version: "0.40.0" })));
    await act(async () => rejectSecond(new Error("late")));
    expect(screen.getByText("0.45.1")).toBeInTheDocument();
    expect(screen.queryByText("Could not load the running version.")).not.toBeInTheDocument();
  });
});
