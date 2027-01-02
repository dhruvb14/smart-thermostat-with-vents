// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import UpdateBanner from "./UpdateBanner";
import { productName } from "../updateCheck";
import * as api from "../api";
import { notifyStateChanged, onStateChanged } from "../stateEvents";

vi.mock("../api");

function check(over: Partial<api.UpdateCheck> = {}): api.UpdateCheck {
  return {
    current_version: "0.45.0",
    channel: "stable",
    latest_version: "0.46.0",
    update_available: true,
    checked_at: "2025-06-04T14:00:00+00:00",
    status: "ok",
    dismissed_version: null,
    dismissed: false,
    ...over,
  };
}

describe("UpdateBanner (Issue #828)", () => {
  beforeEach(() => vi.clearAllMocks());

  it("shows the new version and the running one", async () => {
    vi.mocked(api.getUpdateCheck).mockResolvedValue(check());
    render(<UpdateBanner />);
    expect(await screen.findByText("⬆ Plenum 0.46.0 is available")).toBeInTheDocument();
    expect(
      screen.getByText(
        "You're running 0.45.0. Update it from the add-on's page in Home Assistant (Settings → Add-ons)."
      )
    ).toBeInTheDocument();
    expect(api.getUpdateCheck).toHaveBeenCalledWith();
  });

  it("names the beta add-on on the beta channel", async () => {
    vi.mocked(api.getUpdateCheck).mockResolvedValue(
      check({ channel: "beta", current_version: "0.46.0-beta.2", latest_version: "0.46.0-beta.3" })
    );
    render(<UpdateBanner />);
    expect(
      await screen.findByText("⬆ Plenum (Beta) 0.46.0-beta.3 is available")
    ).toBeInTheDocument();
  });

  it.each([
    ["no update", check({ update_available: false, latest_version: "0.45.0" })],
    [
      "GitHub unreachable",
      check({ status: "unavailable", latest_version: null, update_available: false }),
    ],
    [
      "a dev build",
      check({
        status: "not_applicable",
        channel: null,
        latest_version: null,
        update_available: false,
      }),
    ],
    ["a dismissed version", check({ dismissed: true, dismissed_version: "0.46.0" })],
  ])("shows nothing for %s", async (_label, value) => {
    vi.mocked(api.getUpdateCheck).mockResolvedValue(value);
    const { container } = render(<UpdateBanner />);
    await waitFor(() => expect(api.getUpdateCheck).toHaveBeenCalled());
    await act(async () => {});
    expect(container).toBeEmptyDOMElement();
  });

  it("shows nothing when the check request fails", async () => {
    vi.mocked(api.getUpdateCheck).mockRejectedValue(new Error("HTTP 500"));
    const { container } = render(<UpdateBanner />);
    await act(async () => {});
    expect(container).toBeEmptyDOMElement();
  });

  it("dismisses this version and tells the Settings card", async () => {
    vi.mocked(api.getUpdateCheck).mockResolvedValueOnce(check());
    // After the dismissal the backend reports it, so the refetch the signal
    // triggers stays hidden too.
    vi.mocked(api.getUpdateCheck).mockResolvedValue(
      check({ dismissed: true, dismissed_version: "0.46.0" })
    );
    vi.mocked(api.dismissUpdate).mockResolvedValue(
      check({ dismissed: true, dismissed_version: "0.46.0" })
    );
    const heard = vi.fn();
    const off = onStateChanged("update-check", heard);
    render(<UpdateBanner />);
    fireEvent.click(await screen.findByRole("button", { name: "Dismiss" }));
    await waitFor(() => expect(screen.queryByTestId("update-banner")).not.toBeInTheDocument());
    expect(api.dismissUpdate).toHaveBeenCalledWith("0.46.0");
    expect(heard).toHaveBeenCalled();
    off();
  });

  it("keeps the banner and re-enables Dismiss when dismissing fails", async () => {
    vi.mocked(api.getUpdateCheck).mockResolvedValue(check());
    vi.mocked(api.dismissUpdate).mockRejectedValue(new Error("HTTP 500"));
    render(<UpdateBanner />);
    const button = await screen.findByRole("button", { name: "Dismiss" });
    fireEvent.click(button);
    expect(button).toBeDisabled();
    await waitFor(() => expect(button).not.toBeDisabled());
    expect(screen.getByTestId("update-banner")).toBeInTheDocument();
  });

  it("refetches when the update check changes elsewhere", async () => {
    vi.mocked(api.getUpdateCheck).mockResolvedValueOnce(check({ update_available: false }));
    render(<UpdateBanner />);
    await waitFor(() => expect(api.getUpdateCheck).toHaveBeenCalledTimes(1));
    vi.mocked(api.getUpdateCheck).mockResolvedValueOnce(check());
    act(() => notifyStateChanged("update-check"));
    expect(await screen.findByTestId("update-banner")).toBeInTheDocument();
  });

  it("lets only the newest response land", async () => {
    let resolveFirst: (value: api.UpdateCheck) => void = () => {};
    vi.mocked(api.getUpdateCheck)
      .mockReturnValueOnce(new Promise((resolve) => (resolveFirst = resolve)))
      .mockResolvedValueOnce(check({ dismissed: true }));
    render(<UpdateBanner />);
    act(() => notifyStateChanged("update-check"));
    await waitFor(() => expect(api.getUpdateCheck).toHaveBeenCalledTimes(2));
    await act(async () => resolveFirst(check()));
    expect(screen.queryByTestId("update-banner")).not.toBeInTheDocument();
  });

  it("productName follows the channel", () => {
    expect(productName(check({ channel: "stable" }))).toBe("Plenum");
    expect(productName(check({ channel: "beta" }))).toBe("Plenum (Beta)");
    expect(productName(check({ channel: null }))).toBe("Plenum");
  });
});
