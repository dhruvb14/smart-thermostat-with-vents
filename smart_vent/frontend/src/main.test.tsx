// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { waitFor } from "@testing-library/react";

// The entry point mounts <App /> under a router whose basename is the Home
// Assistant ingress prefix when the page is served through ingress. App and
// the zoom guard are stubbed: this file tests only what main.tsx itself does.
const installIosZoomGuard = vi.fn();
vi.mock("./iosZoomGuard", () => ({ installIosZoomGuard }));
// The stub takes react-router from the same module registry as main.tsx (which
// each test re-imports fresh), so it reads the router main.tsx created.
vi.mock("./App", async () => {
  const { Link, useLocation } = await import("react-router");
  return {
    default: function StubApp() {
      const { pathname } = useLocation();
      return (
        <div>
          <span data-testid="route">{pathname}</span>
          <Link to="/rooms">Rooms</Link>
        </div>
      );
    },
  };
});

async function boot(path: string): Promise<HTMLElement> {
  // test/setup.ts stubs the global `location` with a fixed "/"; put jsdom's
  // real one back so the address the test navigates to is the one main.tsx
  // and the router read.
  vi.stubGlobal("location", document.location);
  window.history.pushState({}, "", path);
  const root = document.createElement("div");
  root.id = "root";
  document.body.appendChild(root);
  vi.resetModules();
  await import("./main");
  await waitFor(() => expect(root.querySelector("[data-testid=route]")).not.toBeNull());
  return root;
}

describe("main.tsx entry point", () => {
  beforeEach(() => installIosZoomGuard.mockClear());
  afterEach(() => {
    document.body.innerHTML = "";
    window.history.pushState({}, "", "/");
  });

  it("routes under the ingress prefix when served through Home Assistant ingress", async () => {
    const root = await boot("/api/hassio_ingress/abc123/schedules");
    // The prefix is the router's basename, so the app sees its own path…
    expect(root.querySelector("[data-testid=route]")!.textContent).toBe("/schedules");
    // …and every link it renders keeps the prefix.
    expect(root.querySelector("a")!.getAttribute("href")).toBe("/api/hassio_ingress/abc123/rooms");
    expect(installIosZoomGuard).toHaveBeenCalledTimes(1);
  });

  it("routes from the site root on the direct port", async () => {
    const root = await boot("/schedules");
    expect(root.querySelector("[data-testid=route]")!.textContent).toBe("/schedules");
    expect(root.querySelector("a")!.getAttribute("href")).toBe("/rooms");
    expect(installIosZoomGuard).toHaveBeenCalledTimes(1);
  });
});
