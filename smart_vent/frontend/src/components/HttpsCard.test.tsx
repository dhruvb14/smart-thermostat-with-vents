// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import HttpsCard, { DEFAULT_CERTFILE, DEFAULT_KEYFILE, httpsAddress } from "./HttpsCard";
import { TimeZoneContext, buildTimeZoneContext } from "../contexts";
import * as api from "../api";

vi.mock("../api");

const status = (over: Partial<api.HttpsStatus> = {}): api.HttpsStatus => ({
  enabled: false,
  serving_https: false,
  certfile: "/ssl/fullchain.pem",
  keyfile: "/ssl/privkey.pem",
  default_certfile: "/ssl/fullchain.pem",
  default_keyfile: "/ssl/privkey.pem",
  trial_until: null,
  trial_seconds: 300,
  last_error: null,
  certificate: null,
  supervisor: true,
  web_host_port: 8099,
  mcp_host_port: 9099,
  request_secure: false,
  external_url_insecure: false,
  ...over,
});

const renderCard = async (over: Partial<api.HttpsStatus> = {}) => {
  vi.mocked(api.getHttpsStatus).mockResolvedValue(status(over));
  let view: ReturnType<typeof render> | undefined;
  // Render inside an async act() so the load's answer, the render it causes
  // and that render's effects all run before the test goes on. Waiting for the
  // inputs alone is not enough: the DOM can show them while React has not yet
  // run the effect that starts the trial poll, and a test that then advances
  // the fake clock moves it past a timer that does not exist yet, so the poll
  // it waits for never comes (about 1 run in 3 under load).
  await act(async () => {
    view = render(
      <TimeZoneContext.Provider value={buildTimeZoneContext("America/New_York")}>
        <HttpsCard />
      </TimeZoneContext.Provider>
    );
  });
  await screen.findByLabelText("Certificate file");
  return view!;
};

describe("httpsAddress", () => {
  const loc = { hostname: "ha.example.test", port: "8123" };

  it("uses the Supervisor's published port under ingress", () => {
    expect(httpsAddress({ web_host_port: 18099 }, loc, true)).toBe(
      "https://ha.example.test:18099/"
    );
  });

  it("has no address under ingress when the port is unpublished", () => {
    expect(httpsAddress({ web_host_port: null }, loc, true)).toBeNull();
  });

  it("stays on the page's own port when opened directly", () => {
    expect(httpsAddress({ web_host_port: null }, { hostname: "p.test", port: "8099" }, false)).toBe(
      "https://p.test:8099/"
    );
    expect(httpsAddress({ web_host_port: null }, { hostname: "p.test", port: "" }, false)).toBe(
      "https://p.test/"
    );
  });
});

describe("HttpsCard", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("shows a spinner and no inputs until the setting loads", () => {
    vi.mocked(api.getHttpsStatus).mockReturnValue(new Promise(() => {}));
    render(<HttpsCard />);
    expect(screen.getByText("Loading HTTPS setting…")).toBeInTheDocument();
    expect(screen.queryByLabelText("Certificate file")).toBeNull();
  });

  it("says plainly that both ports switch together", async () => {
    await renderCard();
    expect(screen.getByTestId("https-card")).toHaveTextContent(
      "They always switch together: the MCP server cannot stay on HTTP while the web UI uses HTTPS."
    );
    expect(screen.getByText("Serving HTTP")).toBeInTheDocument();
  });

  it("prefills the HAOS default paths", async () => {
    await renderCard();
    expect(screen.getByLabelText("Certificate file")).toHaveValue("/ssl/fullchain.pem");
    expect(screen.getByLabelText("Private key file")).toHaveValue("/ssl/privkey.pem");
  });

  it("warns that the paths are defaults when the load fails", async () => {
    vi.mocked(api.getHttpsStatus).mockRejectedValue(new Error("down"));
    render(<HttpsCard />);
    expect(
      await screen.findByText(
        `Could not load the HTTPS setting. The paths below are Plenum's defaults (${DEFAULT_CERTFILE} and ${DEFAULT_KEYFILE}), not necessarily what is saved.`
      )
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Certificate file")).toHaveValue(DEFAULT_CERTFILE);
  });

  it("turns HTTPS on with the typed paths after the confirm dialog", async () => {
    await renderCard();
    vi.mocked(api.setHttps).mockResolvedValue(
      status({
        enabled: true,
        serving_https: true,
        certfile: "/share/certs/full.pem",
        trial_until: "2099-01-01T12:05:00+00:00",
      })
    );
    fireEvent.change(screen.getByLabelText("Certificate file"), {
      target: { value: "/share/certs/full.pem" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Turn on HTTPS" }));
    expect(screen.getByText("Turn on HTTPS?")).toBeInTheDocument();
    const buttons = screen.getAllByRole("button", { name: "Turn on HTTPS" });
    fireEvent.click(buttons[buttons.length - 1]);
    await waitFor(() =>
      expect(api.setHttps).toHaveBeenCalledWith(true, "/share/certs/full.pem", "/ssl/privkey.pem")
    );
    expect(await screen.findByTestId("https-trial")).toHaveTextContent(
      "You have 5 minutes to check that HTTPS works."
    );
    expect(screen.getByText("HTTPS on trial — waiting for Keep HTTPS")).toBeInTheDocument();
    // Loaded over HTTP: Keep HTTPS is not offered here.
    expect(screen.queryByRole("button", { name: "Keep HTTPS" })).toBeNull();
    expect(screen.getByRole("link", { name: /^https:\/\// })).toBeInTheDocument();
  });

  it("can cancel the confirm dialog", async () => {
    await renderCard();
    fireEvent.click(screen.getByRole("button", { name: "Turn on HTTPS" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByText("Turn on HTTPS?")).toBeNull();
    expect(api.setHttps).not.toHaveBeenCalled();
  });

  it("closes the dialog on a backdrop click", async () => {
    const { container } = await renderCard();
    fireEvent.click(screen.getByRole("button", { name: "Turn on HTTPS" }));
    fireEvent.click(container.ownerDocument.querySelector(".modal-backdrop") as Element);
    expect(screen.queryByText("Turn on HTTPS?")).toBeNull();
  });

  it("shows a refused certificate's message", async () => {
    await renderCard();
    vi.mocked(api.setHttps).mockRejectedValue(new Error("The certificate file does not exist."));
    fireEvent.click(screen.getByRole("button", { name: "Turn on HTTPS" }));
    const buttons = screen.getAllByRole("button", { name: "Turn on HTTPS" });
    fireEvent.click(buttons[buttons.length - 1]);
    expect(await screen.findByText("The certificate file does not exist.")).toBeInTheDocument();
  });

  it("offers Keep HTTPS on an HTTPS page and confirms", async () => {
    await renderCard({
      enabled: true,
      serving_https: true,
      trial_until: "2099-01-01T12:05:00+00:00",
      request_secure: true,
    });
    vi.mocked(api.confirmHttps).mockResolvedValue(
      status({ enabled: true, serving_https: true, request_secure: true })
    );
    fireEvent.click(screen.getByRole("button", { name: "Keep HTTPS" }));
    expect(await screen.findByText("HTTPS kept")).toBeInTheDocument();
    expect(screen.getByText("Serving HTTPS")).toBeInTheDocument();
    expect(screen.queryByTestId("https-trial")).toBeNull();
  });

  it("shows a failed Keep HTTPS", async () => {
    await renderCard({
      enabled: true,
      serving_https: true,
      trial_until: "2099-01-01T12:05:00+00:00",
      request_secure: true,
    });
    vi.mocked(api.confirmHttps).mockRejectedValue(new Error("No HTTPS trial is running."));
    fireEvent.click(screen.getByRole("button", { name: "Keep HTTPS" }));
    expect(await screen.findByText("No HTTPS trial is running.")).toBeInTheDocument();
  });

  it("links to the published web UI port", async () => {
    await renderCard({
      enabled: true,
      trial_until: "2099-01-01T12:05:00+00:00",
      web_host_port: 18099,
    });
    expect(screen.getByRole("link")).toHaveAttribute("href", expect.stringMatching(/:18099\/$/));
  });

  it("re-reads the setting during a trial and notices a rollback", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await renderCard({ enabled: true, trial_until: "2099-01-01T12:05:00+00:00" });
    vi.mocked(api.getHttpsStatus).mockResolvedValue(
      status({ last_error: "HTTPS was turned off because it was not confirmed within 5 minutes." })
    );
    await act(async () => {
      vi.advanceTimersByTime(5100);
    });
    expect(
      await screen.findByText("HTTPS was turned off because it was not confirmed within 5 minutes.")
    ).toBeInTheDocument();
    expect(screen.queryByTestId("https-trial")).toBeNull();
  });

  it("says when the old address stops answering", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await renderCard({ enabled: true, trial_until: "2099-01-01T12:05:00+00:00" });
    vi.mocked(api.getHttpsStatus).mockRejectedValue(new Error("Failed to fetch"));
    await act(async () => {
      vi.advanceTimersByTime(5100);
    });
    expect(
      await screen.findByText(
        "This page can no longer reach Plenum at its old address. Open the HTTPS address to continue."
      )
    ).toBeInTheDocument();
  });

  it("turns HTTPS off", async () => {
    await renderCard({ enabled: true, serving_https: true });
    vi.mocked(api.setHttps).mockResolvedValue(status());
    fireEvent.click(screen.getByRole("button", { name: "Turn off HTTPS" }));
    await waitFor(() =>
      expect(api.setHttps).toHaveBeenCalledWith(false, "/ssl/fullchain.pem", "/ssl/privkey.pem")
    );
    expect(await screen.findByText("Saved")).toBeInTheDocument();
  });

  it("offers Switch to these files when paths change while on", async () => {
    await renderCard({ enabled: true, serving_https: true });
    expect(screen.queryByRole("button", { name: "Switch to these files" })).toBeNull();
    fireEvent.change(screen.getByLabelText("Private key file"), {
      target: { value: "/share/k.pem" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Switch to these files" }));
    expect(screen.getByText("Switch to these files?")).toBeInTheDocument();
    expect(screen.queryByText("Turn on HTTPS?")).toBeNull();
    expect(
      screen.getByText(
        "Plenum restarts the web UI port and the MCP server port with the certificate in these files. Anything connected to either port is disconnected."
      )
    ).toBeInTheDocument();
    vi.mocked(api.setHttps).mockResolvedValue(
      status({ enabled: true, keyfile: "/share/k.pem", trial_until: "2099-01-01T12:05:00+00:00" })
    );
    const buttons = screen.getAllByRole("button", { name: "Switch to these files" });
    fireEvent.click(buttons[buttons.length - 1]);
    await waitFor(() =>
      expect(api.setHttps).toHaveBeenCalledWith(true, "/ssl/fullchain.pem", "/share/k.pem")
    );
  });

  it("warns in the dialog when there will be no HTTPS address to open", async () => {
    const original = api.isIngress;
    Object.defineProperty(api, "isIngress", { value: true, configurable: true });
    try {
      await renderCard({ web_host_port: null });
      fireEvent.click(screen.getByRole("button", { name: "Turn on HTTPS" }));
      expect(screen.getByTestId("https-confirm-no-address")).toHaveTextContent(
        "The web UI port (8099/tcp) is not published, so there will be no HTTPS address to open"
      );
    } finally {
      Object.defineProperty(api, "isIngress", { value: original, configurable: true });
    }
  });

  it("says during a trial that there is no HTTPS address to open", async () => {
    const original = api.isIngress;
    Object.defineProperty(api, "isIngress", { value: true, configurable: true });
    try {
      await renderCard({
        enabled: true,
        web_host_port: null,
        trial_until: "2099-01-01T12:05:00+00:00",
      });
      expect(screen.getByTestId("https-trial")).toHaveTextContent(
        "The web UI port is not published, so there is no HTTPS address to open."
      );
      expect(screen.queryByRole("link")).toBeNull();
    } finally {
      Object.defineProperty(api, "isIngress", { value: original, configurable: true });
    }
  });

  it("does not warn in the dialog when the HTTPS address is known", async () => {
    await renderCard({ web_host_port: 18099 });
    fireEvent.click(screen.getByRole("button", { name: "Turn on HTTPS" }));
    expect(screen.queryByTestId("https-confirm-no-address")).toBeNull();
  });

  it("offers Save paths when paths change while off", async () => {
    await renderCard();
    vi.mocked(api.setHttps).mockResolvedValue(status({ certfile: "/share/c.pem" }));
    fireEvent.change(screen.getByLabelText("Certificate file"), {
      target: { value: "/share/c.pem" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save paths" }));
    await waitFor(() =>
      expect(api.setHttps).toHaveBeenCalledWith(false, "/share/c.pem", "/ssl/privkey.pem")
    );
  });

  it("shows the loaded certificate and an expiry warning", async () => {
    await renderCard({
      enabled: true,
      serving_https: true,
      certificate: {
        subject: "plenum.example.test",
        names: ["*.example.test"],
        not_after: "2099-02-01T00:00:00+00:00",
        expired: false,
        expires_soon: true,
      },
    });
    expect(screen.getByTestId("https-certificate")).toHaveTextContent(
      "Serving the certificate for *.example.test"
    );
    expect(
      screen.getByText(
        "This certificate expires within 14 days. Check that its renewal is working."
      )
    ).toBeInTheDocument();
  });

  it("shows a certificate found at the saved path before HTTPS is on", async () => {
    await renderCard({
      certificate: {
        subject: "*.example.test",
        names: ["*.example.test"],
        not_after: "2099-02-01T00:00:00+00:00",
        expired: false,
        expires_soon: false,
      },
    });
    expect(screen.getByTestId("https-certificate")).toHaveTextContent(
      "Found a certificate at this path for *.example.test"
    );
  });

  it("falls back to the subject when the certificate has no names", async () => {
    await renderCard({
      enabled: true,
      serving_https: true,
      certificate: {
        subject: "only-cn.example.test",
        names: [],
        not_after: "2099-02-01T00:00:00+00:00",
        expired: false,
        expires_soon: false,
      },
    });
    expect(screen.getByTestId("https-certificate")).toHaveTextContent("only-cn.example.test");
  });

  it("says when the certificate has already expired", async () => {
    await renderCard({
      certificate: {
        subject: "plenum.example.test",
        names: ["plenum.example.test"],
        not_after: "2020-02-01T00:00:00+00:00",
        expired: true,
        expires_soon: false,
      },
    });
    expect(screen.getByTestId("https-certificate")).toHaveTextContent(
      "Found a certificate at this path for plenum.example.test, expired"
    );
    expect(
      screen.getByText(
        "This certificate has expired. Browsers and MCP clients refuse it until it is renewed."
      )
    ).toBeInTheDocument();
    expect(screen.queryByText(/expires within 14 days/)).toBeNull();
  });

  it("leaves out the names when the certificate has none", async () => {
    await renderCard({
      certificate: {
        subject: "",
        names: [],
        not_after: "2099-02-01T00:00:00+00:00",
        expired: false,
        expires_soon: false,
      },
    });
    const text = screen.getByTestId("https-certificate").textContent ?? "";
    expect(text.startsWith("Found a certificate at this path, expires")).toBe(true);
    expect(text).not.toContain(" for ");
  });

  it("drops a poll that answers after the trial ends", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await renderCard({
      enabled: true,
      serving_https: true,
      trial_until: "2099-01-01T12:05:00+00:00",
      request_secure: true,
    });
    // A poll goes out and is still in flight ...
    let answer: (s: api.HttpsStatus) => void = () => {};
    vi.mocked(api.getHttpsStatus).mockReturnValue(new Promise((r) => (answer = r)));
    await act(async () => {
      vi.advanceTimersByTime(5100);
    });
    // ... when Keep HTTPS ends the trial.
    vi.mocked(api.confirmHttps).mockResolvedValue(
      status({ enabled: true, serving_https: true, request_secure: true })
    );
    fireEvent.click(screen.getByRole("button", { name: "Keep HTTPS" }));
    expect(await screen.findByText("HTTPS kept")).toBeInTheDocument();
    // The stale answer, still on trial, must not reopen the trial panel.
    await act(async () => {
      answer(
        status({
          enabled: true,
          serving_https: true,
          trial_until: "2099-01-01T12:05:00+00:00",
          request_secure: true,
        })
      );
    });
    expect(screen.queryByTestId("https-trial")).toBeNull();
    expect(screen.getByText("Serving HTTPS")).toBeInTheDocument();
  });

  it("drops a poll that answers in the same moment as Keep HTTPS", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await renderCard({
      enabled: true,
      serving_https: true,
      trial_until: "2099-01-01T12:05:00+00:00",
      request_secure: true,
    });
    let answer: (s: api.HttpsStatus) => void = () => {};
    vi.mocked(api.getHttpsStatus).mockReturnValue(new Promise((r) => (answer = r)));
    await act(async () => {
      vi.advanceTimersByTime(5100);
    });
    expect(api.getHttpsStatus).toHaveBeenCalledTimes(2);
    let kept: (s: api.HttpsStatus) => void = () => {};
    vi.mocked(api.confirmHttps).mockReturnValue(new Promise((r) => (kept = r)));
    fireEvent.click(screen.getByRole("button", { name: "Keep HTTPS" }));
    // Both answers land before React has re-rendered, so the trial poll's
    // effect is still the trial's one and has not been cleaned up yet.
    await act(async () => {
      kept(status({ enabled: true, serving_https: true, request_secure: true }));
      answer(
        status({
          enabled: true,
          serving_https: true,
          trial_until: "2099-01-01T12:05:00+00:00",
          request_secure: true,
        })
      );
    });
    expect(screen.queryByTestId("https-trial")).toBeNull();
    expect(screen.getByText("Serving HTTPS")).toBeInTheDocument();
  });

  it("drops a failed poll that answers after the trial ends", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await renderCard({ enabled: true, trial_until: "2099-01-01T12:05:00+00:00" });
    let fail: (e: Error) => void = () => {};
    vi.mocked(api.getHttpsStatus).mockReturnValue(new Promise((_r, j) => (fail = j)));
    await act(async () => {
      vi.advanceTimersByTime(5100);
    });
    // The trial ends with the poll still out, and a new one starts.
    vi.mocked(api.setHttps).mockResolvedValue(status());
    fireEvent.click(screen.getByRole("button", { name: "Turn off HTTPS" }));
    expect(await screen.findByText("Saved")).toBeInTheDocument();
    vi.mocked(api.setHttps).mockResolvedValue(
      status({ enabled: true, trial_until: "2099-01-01T13:05:00+00:00" })
    );
    fireEvent.click(screen.getByRole("button", { name: "Turn on HTTPS" }));
    const buttons = screen.getAllByRole("button", { name: "Turn on HTTPS" });
    fireEvent.click(buttons[buttons.length - 1]);
    expect(await screen.findByTestId("https-trial")).toBeInTheDocument();
    // The old poll's failure says nothing about the new trial.
    await act(async () => {
      fail(new Error("Failed to fetch"));
    });
    expect(screen.queryByText(/can no longer reach Plenum/)).toBeNull();
  });

  it("warns about an http:// external URL", async () => {
    await renderCard({ enabled: true, serving_https: true, external_url_insecure: true });
    expect(screen.getByTestId("https-card")).toHaveTextContent(
      "plenum_external_url option still starts with http://"
    );
  });

  it("ignores a late load after unmount", async () => {
    let resolve: (s: api.HttpsStatus) => void = () => {};
    vi.mocked(api.getHttpsStatus).mockReturnValue(new Promise((r) => (resolve = r)));
    const { unmount } = render(<HttpsCard />);
    unmount();
    resolve(status());
    let reject: (e: Error) => void = () => {};
    vi.mocked(api.getHttpsStatus).mockReturnValue(new Promise((_r, j) => (reject = j)));
    const second = render(<HttpsCard />);
    second.unmount();
    reject(new Error("late"));
    await Promise.resolve();
  });
});
