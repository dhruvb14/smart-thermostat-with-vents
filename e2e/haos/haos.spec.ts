// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Plenum (Beta) inside a real Home Assistant OS VM (#820). The workflow
// (.github/workflows/haos-nightly.yml) has already booted HAOS, onboarded it,
// installed the add-on with 8099/tcp published on 18099 and 9099/tcp on 19099,
// and written a self-signed certificate for plenum-haos.test to the
// Supervisor's SSL folder. e2e/scripts/haos.py wrote the add-on slug and the
// HA login tokens to the state file this spec reads.
//
// The tests share one add-on, so they run in order and stop at the first
// failure.
import { readFileSync } from "node:fs";
import {
  expect,
  test,
  type FrameLocator,
  type Locator,
  type Page,
} from "@playwright/test";

interface HaosState {
  /** The address Home Assistant answered on (port 80 or 8123 in the VM). */
  ha: string;
  slug: string;
  hassTokens: Record<string, unknown>;
}

const state = JSON.parse(
  readFileSync(process.env.HAOS_STATE ?? "/tmp/haos/state.json", "utf8"),
) as HaosState;

const HA_ORIGIN = state.ha;
const WEB_HTTP = "http://127.0.0.1:18099";
const WEB_HTTPS = "https://127.0.0.1:18099";
const MCP_HTTPS = "https://127.0.0.1:19099/mcp";
const CERT_NAME = "plenum-haos.test";

test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ context }) => {
  // Log in to HA the way its frontend remembers a login, so no test depends on
  // the login form's markup. Only the first load seeds it: the frontend
  // refreshes the token itself after that.
  await context.addInitScript(
    ({ origin, tokens }) => {
      if (location.origin === origin && !localStorage.getItem("hassTokens")) {
        localStorage.setItem("hassTokens", JSON.stringify(tokens));
      }
    },
    { origin: HA_ORIGIN, tokens: state.hassTokens },
  );
});

/** Open Plenum's sidebar panel (ingress) and go to its Settings page. */
async function openSettingsThroughIngress(page: Page): Promise<FrameLocator> {
  await page.goto(`/${state.slug}`);
  const plenum = page.frameLocator("iframe");
  await plenum
    .getByRole("link", { name: "Settings", exact: true })
    .filter({ visible: true })
    .first()
    .click();
  await expect(plenum.getByTestId("https-card")).toBeVisible();
  return plenum;
}

function stateLabel(card: Locator): Locator {
  return card.locator(".mcp-server-state");
}

async function statusOf(page: Page, url: string): Promise<number> {
  try {
    return (await page.request.get(url, { timeout: 10_000 })).status();
  } catch {
    return 0; // refused, reset, or the wrong protocol for the port right now
  }
}

test("the sidebar panel opens and the card finds the certificate in /ssl", async ({
  page,
}) => {
  const plenum = await openSettingsThroughIngress(page);
  const card = plenum.getByTestId("https-card");

  await expect(stateLabel(card)).toHaveText("Serving HTTP");
  // Reading this certificate proves the Supervisor mounted its SSL folder at
  // /ssl, where the default certificate path points.
  const certificate = card.getByTestId("https-certificate");
  await expect(certificate).toContainText(
    "Found a certificate at this path for",
  );
  await expect(certificate).toContainText(CERT_NAME);
});

test("HTTPS turns on, and Keep HTTPS works from the published port", async ({
  page,
}) => {
  const plenum = await openSettingsThroughIngress(page);
  const card = plenum.getByTestId("https-card");

  await card.getByRole("button", { name: "Turn on HTTPS" }).click();
  const modal = plenum.locator(".modal");
  await expect(modal).toBeVisible();
  // 8099/tcp is published, so the dialog must not warn that it is not.
  await expect(plenum.getByTestId("https-confirm-no-address")).toHaveCount(0);
  await modal.getByRole("button", { name: "Turn on HTTPS" }).click();

  const trial = card.getByTestId("https-trial");
  await expect(trial).toBeVisible();
  // The address uses the host port the Supervisor reports for 8099/tcp.
  await expect(
    trial.getByRole("link", { name: `${WEB_HTTPS}/` }),
  ).toHaveAttribute("href", `${WEB_HTTPS}/`);
  // Ingress is plain HTTP, so Keep HTTPS is offered only on the HTTPS address.
  await expect(trial).toContainText("This page was not loaded over HTTPS");

  const direct = await page.context().newPage();
  await expect
    .poll(() => statusOf(direct, `${WEB_HTTPS}/api/healthz`), {
      timeout: 60_000,
    })
    .toBe(200);

  const response = await direct.goto(`${WEB_HTTPS}/settings`);
  expect((await response?.securityDetails())?.subjectName).toBe(CERT_NAME);
  const directCard = direct.getByTestId("https-card");
  await directCard.getByRole("button", { name: "Keep HTTPS" }).click();
  await expect(stateLabel(directCard)).toHaveText("Serving HTTPS");
  await expect(directCard.getByTestId("https-trial")).toHaveCount(0);

  // The MCP port switched with the web UI port and serves the same certificate.
  const mcp = await direct.goto(MCP_HTTPS);
  expect(mcp, "the MCP port answered over HTTPS").not.toBeNull();
  expect((await mcp?.securityDetails())?.subjectName).toBe(CERT_NAME);
  await direct.close();
});

test("the sidebar panel keeps working on HTTPS, and HTTPS turns off", async ({
  page,
}) => {
  const plenum = await openSettingsThroughIngress(page);
  const card = plenum.getByTestId("https-card");

  await expect(stateLabel(card)).toHaveText("Serving HTTPS");
  await expect(card.getByTestId("https-certificate")).toContainText(
    "Serving the certificate",
  );

  await card.getByRole("button", { name: "Turn off HTTPS" }).click();
  await expect(stateLabel(card)).toHaveText("Serving HTTP");
  await expect
    .poll(() => statusOf(page, `${WEB_HTTP}/api/healthz`), { timeout: 60_000 })
    .toBe(200);
});
