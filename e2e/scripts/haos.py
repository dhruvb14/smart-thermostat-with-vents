#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Drive a freshly booted Home Assistant OS VM for the nightly add-on test (#820).

The VM is started by .github/workflows/haos-nightly.yml with user-mode
networking, so everything here talks to 127.0.0.1 on forwarded ports:

    8080  -> Home Assistant on the VM's port 80 (new installs, 2026.8 on)
    8123  -> Home Assistant on 8123 (where it goes if 80 is taken)
    18099 -> Plenum (Beta) web UI   (8099/tcp published as 18099)
    19099 -> Plenum (Beta) MCP      (9099/tcp published as 19099)
    2222  -> the official SSH add-on (22/tcp published as 2222)

Supervisor calls go through Core's ``supervisor/api`` WebSocket command, the
same path the HA frontend uses, so no Supervisor token is needed.

Subcommands, in the order the workflow runs them:

    wait-core   wait until Core has replaced the "Preparing Home Assistant" page,
                and write the address it answered on to --state
    onboard     create the admin user, finish onboarding, add the tokens
    install     add this repository, install Plenum (Beta) and the SSH add-on
    start       start Plenum (Beta) and wait for its web UI port
    check       assert what the Supervisor reports about Plenum
    versions    print the HAOS, Supervisor, Core and Plenum versions
    logs        write Supervisor / Core / add-on logs to --out (on failure)

Usage:
    python3 haos.py wait-core --state /tmp/haos/state.json
    python3 haos.py onboard --state /tmp/haos/state.json
    python3 haos.py install --state /tmp/haos/state.json --ssh-key ~/.ssh/id.pub
    python3 haos.py start --state /tmp/haos/state.json
    python3 haos.py check --state /tmp/haos/state.json
    python3 haos.py logs --state /tmp/haos/state.json --out haos-logs
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import requests
import websocket  # websocket-client package

# Where Core may answer, in the order tried. A new Home Assistant OS install
# serves Core on port 80 since 2026.8, or on 8123 when 80 is taken, and its
# "Preparing Home Assistant" page redirects 8123 to 80. The workflow forwards
# the VM's 80 to 8080 (80 is a privileged port on the runner) and its 8123 to
# 8123; wait-core records the one Core answered on, and every later step uses
# that one (``_use_origin``).
HA_CANDIDATES = ("http://127.0.0.1:8080", "http://127.0.0.1:8123")
HA = HA_CANDIDATES[0]
CLIENT_ID = f"{HA}/"
REPOSITORY = "https://github.com/dhruvb14/smart-thermostat-with-vents"
ADDON_SUFFIX = "_plenum_beta"
SSH_ADDON = "core_ssh"
USERNAME = "haos_ci"
# Throwaway: the VM lives only for one CI job and is reachable only on the
# runner's loopback interface.
PASSWORD = "haos-ci-password"
WEB_HOST_PORT = 18099
MCP_HOST_PORT = 19099
SSH_HOST_PORT = 2222
EXPECTED_INGRESS_PORT = 8098


def log(message: str) -> None:
    print(f"[haos] {message}", flush=True)


def wait_until(what: str, probe, timeout: float, interval: float = 5.0):
    """Call ``probe`` until it returns something truthy; return that value."""
    deadline = time.monotonic() + timeout
    last: object = None
    while time.monotonic() < deadline:
        try:
            value = probe()
            if value:
                return value
            last = value
        except Exception as exc:  # noqa: BLE001 - anything means "not yet"
            last = exc
        time.sleep(interval)
    raise SystemExit(f"ERROR: {what} not ready after {timeout:.0f}s (last: {last!r})")


# ---------------------------------------------------------------------------
# Core: onboarding and tokens
# ---------------------------------------------------------------------------


def _use_origin(origin: str) -> None:
    global HA, CLIENT_ID
    HA = origin
    CLIENT_ID = f"{origin}/"


def _core_at(origin: str) -> tuple[bool, str]:
    """Whether Core answers at ``origin``, and what answered instead.

    Redirects are not followed: the "Preparing" page sends 8123 to port 80 of
    the same host name, and port 80 of the runner is not the VM.
    While Core downloads, that page answers ``/api/`` with 401; only Core
    serves the onboarding API as JSON.
    """
    try:
        r = requests.get(f"{origin}/api/onboarding", timeout=10, allow_redirects=False)
    except requests.RequestException as exc:
        return False, type(exc).__name__
    if r.is_redirect:
        return False, f"{r.status_code} to {r.headers.get('Location')}"
    try:
        if r.status_code == 200 and isinstance(r.json(), list):
            return True, "Core"
    except ValueError:
        pass
    return False, str(r.status_code)


def cmd_wait_core(args: argparse.Namespace) -> None:
    log("Waiting for Home Assistant Core (first boot downloads it) ...")
    deadline = time.monotonic() + args.timeout
    report_at = 0.0
    seen: dict[str, str] = {}
    while time.monotonic() < deadline:
        for origin in HA_CANDIDATES:
            up, seen[origin] = _core_at(origin)
            if up:
                _write_state(args.state, {"ha": origin})
                log(f"Core is up at {origin}.")
                return
        if time.monotonic() >= report_at:
            log("Not yet: " + "; ".join(f"{o} answered {w}" for o, w in seen.items()))
            report_at = time.monotonic() + 60
        time.sleep(10)
    raise SystemExit(f"ERROR: Home Assistant Core not up after {args.timeout:.0f}s: {seen}")


def _token_from_code(code: str) -> dict:
    r = requests.post(
        f"{HA}/auth/token",
        data={"grant_type": "authorization_code", "code": code, "client_id": CLIENT_ID},
        timeout=30,
    )
    r.raise_for_status()
    return r.json()


def cmd_onboard(args: argparse.Namespace) -> None:
    log("Onboarding ...")
    r = requests.post(
        f"{HA}/api/onboarding/users",
        json={
            "client_id": CLIENT_ID,
            "name": "HAOS CI",
            "username": USERNAME,
            "password": PASSWORD,
            "language": "en",
        },
        timeout=60,
    )
    r.raise_for_status()
    tokens = _token_from_code(r.json()["auth_code"])
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    for step, body in (
        ("core_config", {}),
        ("analytics", {}),
        ("integration", {"client_id": CLIENT_ID, "redirect_uri": f"{HA}/?auth_callback=1"}),
    ):
        requests.post(
            f"{HA}/api/onboarding/{step}", json=body, headers=headers, timeout=60
        ).raise_for_status()

    state = _read_state(args.state)
    long_lived = Core(tokens["access_token"]).call(
        {
            "type": "auth/long_lived_access_token",
            "client_name": "haos-nightly",
            "lifespan": 1,
        }
    )
    state |= {
        "token": long_lived,
        # What the HA frontend keeps in localStorage["hassTokens"], so the
        # Playwright spec opens HA already logged in.
        "hassTokens": {
            "access_token": tokens["access_token"],
            "refresh_token": tokens["refresh_token"],
            "token_type": "Bearer",
            "expires_in": tokens["expires_in"],
            "expires": int(time.time() * 1000) + tokens["expires_in"] * 1000,
            "hassUrl": HA,
            "clientId": CLIENT_ID,
        },
    }
    _write_state(args.state, state)
    log("Onboarded.")


def _write_state(path: str, state: dict) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(state, indent=2))


def _read_state(path: str) -> dict:
    data: dict = json.loads(Path(path).read_text())
    return data


class Core:
    """One authenticated Core WebSocket connection."""

    def __init__(self, token: str) -> None:
        self._ws = websocket.create_connection(
            HA.replace("http://", "ws://") + "/api/websocket", timeout=60
        )
        self._id = 0
        if json.loads(self._ws.recv()).get("type") != "auth_required":
            raise SystemExit("ERROR: unexpected first WebSocket message")
        self._ws.send(json.dumps({"type": "auth", "access_token": token}))
        reply = json.loads(self._ws.recv())
        if reply.get("type") != "auth_ok":
            raise SystemExit(f"ERROR: WebSocket auth failed: {reply}")

    def call(self, message: dict, timeout: float | None = 60):
        self._id += 1
        self._ws.settimeout(timeout)
        self._ws.send(json.dumps({"id": self._id, **message}))
        while True:
            reply = json.loads(self._ws.recv())
            if reply.get("id") == self._id and reply.get("type") == "result":
                break
        self._ws.close()
        if not reply.get("success"):
            raise RuntimeError(f"{message.get('endpoint', message['type'])}: {reply.get('error')}")
        return reply.get("result")


def supervisor(
    state: dict, method: str, endpoint: str, data: dict | None = None, timeout: float | None = 60
):
    """One Supervisor API call through Core (``supervisor/api``)."""
    message: dict = {
        "type": "supervisor/api",
        "endpoint": endpoint,
        "method": method,
        # Core's own timeout for the Supervisor call; None waits as long as the
        # Supervisor takes (installs pull images).
        "timeout": None if timeout is None else int(timeout),
    }
    if data is not None:
        message["data"] = data
    return Core(state["token"]).call(message, timeout=None if timeout is None else timeout + 30)


def supervisor_retry(state: dict, method: str, endpoint: str, data=None, attempts: int = 30):
    """A Supervisor call retried while the Supervisor finishes its first boot.

    On a fresh install it may update itself and restart a few minutes in, and
    the store may not be loaded yet.
    """
    for attempt in range(1, attempts + 1):
        try:
            return supervisor(state, method, endpoint, data)
        except Exception as exc:
            if attempt == attempts:
                raise
            log(f"{method.upper()} {endpoint} not ready ({exc}); retry {attempt}/{attempts}")
            time.sleep(10)
    return None


# ---------------------------------------------------------------------------
# Supervisor: install, configure, start, check
# ---------------------------------------------------------------------------


def _find_plenum(state: dict) -> str:
    store = supervisor_retry(state, "get", "/store/addons") or {}
    slugs = [a["slug"] for a in store.get("addons", []) if a["slug"].endswith(ADDON_SUFFIX)]
    if len(slugs) != 1:
        raise SystemExit(f"ERROR: expected one *{ADDON_SUFFIX} add-on in the store, got {slugs}")
    return slugs[0]


def _install(state: dict, slug: str) -> None:
    log(f"Installing {slug} ...")
    supervisor(state, "post", f"/store/addons/{slug}/install", timeout=None)


def _configure(state: dict, slug: str, options: dict, **settings) -> None:
    """Merge ``options`` into the add-on's options and set its other settings."""
    info = supervisor(state, "get", f"/addons/{slug}/info")
    merged = {**info["options"], **options}
    supervisor(state, "post", f"/addons/{slug}/options", {"options": merged, **settings})


def cmd_install(args: argparse.Namespace) -> None:
    state = _read_state(args.state)
    supervisor_retry(state, "get", "/supervisor/info")
    log(f"Adding {REPOSITORY} to the store ...")
    try:
        supervisor_retry(state, "post", "/store/repositories", {"repository": REPOSITORY})
    except RuntimeError as exc:
        log(f"Repository not added ({exc}); continuing in case it is already there")
    supervisor_retry(state, "post", "/store/reload")
    slug = _find_plenum(state)
    state["slug"] = slug
    _write_state(args.state, state)

    _install(state, slug)
    # Plenum's own login is off for the test: the checks open the published
    # port directly, and ingress is always trusted either way.
    _configure(
        state,
        slug,
        {"require_auth": False},
        network={"8099/tcp": WEB_HOST_PORT, "9099/tcp": MCP_HOST_PORT},
        # The spec opens Plenum from its sidebar panel.
        ingress_panel=True,
    )

    _install(state, SSH_ADDON)
    _configure(
        state,
        SSH_ADDON,
        {"authorized_keys": [Path(args.ssh_key).read_text().strip()], "password": ""},
        network={"22/tcp": SSH_HOST_PORT},
    )
    supervisor(state, "post", f"/addons/{SSH_ADDON}/start", timeout=300)
    log("Installed.")


def cmd_start(args: argparse.Namespace) -> None:
    state = _read_state(args.state)
    slug = state["slug"]
    log(f"Starting {slug} ...")
    supervisor(state, "post", f"/addons/{slug}/start", timeout=600)

    def healthy():
        r = requests.get(f"http://127.0.0.1:{WEB_HOST_PORT}/api/healthz", timeout=5)
        return r.status_code == 200

    wait_until("Plenum's web UI port", healthy, args.timeout)
    log("Plenum is up.")


def _rest_text(state: dict, path: str) -> str:
    r = requests.get(
        f"{HA}/api/hassio/{path}",
        headers={"Authorization": f"Bearer {state['token']}", "Accept": "text/plain"},
        timeout=60,
    )
    r.raise_for_status()
    return r.text


def cmd_check(args: argparse.Namespace) -> None:
    state = _read_state(args.state)
    slug = state["slug"]
    info = supervisor(state, "get", f"/addons/{slug}/info")
    failures: list[str] = []

    log(f"{slug} {info.get('version')} state={info.get('state')}")
    if info.get("state") != "started":
        failures.append(f"state is {info.get('state')!r}, not 'started'")
    if info.get("ingress_port") != EXPECTED_INGRESS_PORT:
        failures.append(
            f"ingress_port is {info.get('ingress_port')!r}, not {EXPECTED_INGRESS_PORT}"
        )
    network = info.get("network") or {}
    for port, host in (("8099/tcp", WEB_HOST_PORT), ("9099/tcp", MCP_HOST_PORT)):
        if network.get(port) != host:
            failures.append(f"{port} is published on {network.get(port)!r}, not {host}")

    # Both add-ons in this repository must load: the store skips a config.yaml
    # it cannot read and only logs why.
    repo_hash = slug[: -len(ADDON_SUFFIX)]
    store = supervisor(state, "get", "/store/addons")
    listed = {a["slug"] for a in store.get("addons", [])}
    for expected in (f"{repo_hash}_plenum", slug):
        if expected not in listed:
            failures.append(f"{expected} is not in the add-on store")

    # The Supervisor names an add-on by its name ("Plenum", "Plenum (Beta)")
    # when it checks a config.yaml, and by its file path when it cannot read one.
    supervisor_log = _rest_text(state, "supervisor/logs")
    ours = [
        line.strip()
        for line in supervisor_log.splitlines()
        if "App 'Plenum" in line or "smart_vent" in line or slug in line
    ]
    for line in ours:
        lowered = line.lower()
        if "invalid map entry" in lowered or "can't read" in lowered:
            failures.append(f"Supervisor rejected part of a config.yaml: {line}")
        elif "deprecated" in lowered or "legacy" in lowered:
            # addon_config -> app_config is #819; a notice, not a failure.
            print(f"::notice::{line}", flush=True)

    if failures:
        for failure in failures:
            print(f"::error::{failure}", flush=True)
        raise SystemExit(1)
    log("Supervisor checks passed.")


def cmd_versions(args: argparse.Namespace) -> None:
    """Print one line naming what the run tested, for the notification."""
    state = _read_state(args.state)
    parts = []
    for name, endpoint in (
        ("HAOS", "/os/info"),
        ("Supervisor", "/supervisor/info"),
        ("Core", "/core/info"),
    ):
        try:
            parts.append(f"{name} {supervisor(state, 'get', endpoint).get('version')}")
        except Exception:  # noqa: BLE001 - best effort, this also runs on failure
            parts.append(f"{name} unknown")
    if state.get("slug"):
        try:
            info = supervisor(state, "get", f"/addons/{state['slug']}/info")
            parts.append(f"Plenum (Beta) {info.get('version')}")
        except Exception:  # noqa: BLE001
            parts.append("Plenum (Beta) unknown")
    print(", ".join(parts))


def cmd_logs(args: argparse.Namespace) -> None:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        state = _read_state(args.state)
    except (OSError, ValueError):
        state = {}
    if "token" not in state:
        # Core never came up. The "Preparing Home Assistant" page serves the
        # Supervisor's log without a login, which says why.
        for origin in HA_CANDIDATES:
            try:
                r = requests.get(
                    f"{origin}/supervisor-api/supervisor/logs", timeout=60, allow_redirects=False
                )
                r.raise_for_status()
            except requests.RequestException as exc:
                log(f"No Supervisor log from {origin}: {exc}")
                continue
            (out / "supervisor.log").write_text(r.text)
            log(f"Onboarding never finished; wrote the Supervisor log from {origin}.")
            return
        log("Onboarding never finished and no Supervisor log could be fetched.")
        return
    targets = {"supervisor": "supervisor/logs", "core": "core/logs"}
    if state.get("slug"):
        targets["plenum"] = f"addons/{state['slug']}/logs"
        targets["ssh"] = f"addons/{SSH_ADDON}/logs"
    for name, path in targets.items():
        try:
            (out / f"{name}.log").write_text(_rest_text(state, path))
        except Exception as exc:  # noqa: BLE001 - best effort, this runs on failure
            (out / f"{name}.log").write_text(f"could not fetch {path}: {exc}\n")
    if state.get("slug"):
        try:
            info = supervisor(state, "get", f"/addons/{state['slug']}/info")
            (out / "plenum-info.json").write_text(json.dumps(info, indent=2))
        except Exception as exc:  # noqa: BLE001
            (out / "plenum-info.json").write_text(json.dumps({"error": str(exc)}))
    log(f"Logs written to {out}/")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("wait-core")
    p.add_argument("--state", required=True)
    p.add_argument("--timeout", type=float, default=2400)
    p.set_defaults(func=cmd_wait_core)

    p = sub.add_parser("onboard")
    p.add_argument("--state", required=True)
    p.set_defaults(func=cmd_onboard)

    p = sub.add_parser("install")
    p.add_argument("--state", required=True)
    p.add_argument("--ssh-key", required=True, help="public key for the SSH add-on")
    p.set_defaults(func=cmd_install)

    p = sub.add_parser("start")
    p.add_argument("--state", required=True)
    p.add_argument("--timeout", type=float, default=600)
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("check")
    p.add_argument("--state", required=True)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("versions")
    p.add_argument("--state", required=True)
    p.set_defaults(func=cmd_versions)

    p = sub.add_parser("logs")
    p.add_argument("--state", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_logs)

    args = parser.parse_args()
    if args.command != "wait-core":
        try:
            _use_origin(_read_state(args.state)["ha"])
        except (OSError, ValueError, KeyError):
            pass  # only `logs` runs without one, after a failed wait-core
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
