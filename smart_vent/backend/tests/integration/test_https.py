# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTPS on the direct ports, end to end over real sockets (Issue #817).

A throwaway self-signed certificate is made per test. The web UI and MCP ports
really switch between HTTP and HTTPS, the ingress/loopback port stays HTTP, and
Keep HTTPS only counts over HTTPS.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
from collections.abc import AsyncIterator
from pathlib import Path

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient

import backend.main as main_mod
from backend import scopes, tls
from backend.api import routes as routes_mod
from backend.api.ws_handler import WSManager
from backend.mqtt import config as mqtt_config

from ..tls_certs import write_pair

HEADERS = {"X-Requested-With": "XMLHttpRequest"}


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = int(s.getsockname()[1])
    s.close()
    return port


class _Stack:
    def __init__(self, app: web.Application, runner: web.AppRunner, ports: dict[str, int]):
        self.app = app
        self.runner = runner
        self.ports = ports
        self.listeners: main_mod.DirectListeners | None = None
        self.session = aiohttp.ClientSession()

    def url(self, which: str, path: str, scheme: str = "http") -> str:
        return f"{scheme}://127.0.0.1:{self.ports[which]}{path}"

    async def request(self, method: str, url: str, **kw) -> tuple[int, object]:
        async with self.session.request(method, url, ssl=False, headers=HEADERS, **kw) as resp:
            text = await resp.text()
            try:
                return resp.status, json.loads(text)
            except ValueError:
                return resp.status, text

    async def wait_for(self, method: str, url: str, status: int) -> object:
        last: object = None
        for _ in range(150):
            try:
                got, body = await self.request(method, url)
                if got == status:
                    return body
                last = (got, body)
            except aiohttp.ClientError as exc:
                last = exc
            await asyncio.sleep(0.03)
        raise AssertionError(f"{url} never answered {status}: {last!r}")


@pytest_asyncio.fixture
async def stack(app: web.Application, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Stack]:
    ports = {"web": _free_port(), "mcp": _free_port(), "ingress": _free_port()}
    monkeypatch.setattr(main_mod, "MCP_PORT", ports["mcp"])
    monkeypatch.setattr(main_mod, "INGRESS_PORT", ports["ingress"])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, main_mod.internal_host(app), ports["ingress"]).start()
    s = _Stack(app, runner, ports)
    manager: tls.TlsManager = app["tls"]
    s.listeners = main_mod.DirectListeners(app, runner, port=ports["web"])
    await s.listeners.start(await manager.boot())
    manager.start(s.listeners.apply)
    try:
        yield s
    finally:
        await manager.stop()
        await s.listeners.stop()
        await s.session.close()
        await runner.cleanup()


class TestSwitchingProtocols:
    async def test_turn_on_trial_confirm_and_turn_off(self, stack: _Stack, tmp_path: Path):
        cert, key = write_pair(tmp_path)

        # Starts on HTTP everywhere.
        await stack.wait_for("GET", stack.url("web", "/api/healthz"), 200)
        await stack.wait_for("GET", stack.url("mcp", "/mcp"), 503)

        status, body = await stack.request(
            "POST",
            stack.url("web", "/api/settings/https"),
            json={"enabled": True, "certfile": cert, "keyfile": key},
        )
        assert status == 200, body
        assert isinstance(body, dict)
        assert body["enabled"] is True and body["serving_https"] is True
        assert body["trial_until"] is not None
        assert body["certificate"]["names"] == ["plenum.example.test", "*.example.test"]

        # Both direct ports now speak TLS; the ingress port is still HTTP.
        await stack.wait_for("GET", stack.url("web", "/api/healthz", "https"), 200)
        await stack.wait_for("GET", stack.url("mcp", "/mcp", "https"), 503)
        with pytest.raises(aiohttp.ClientError):
            await stack.request("GET", stack.url("web", "/api/healthz"))
        await stack.wait_for("GET", stack.url("ingress", "/api/healthz"), 200)

        # Keep HTTPS is refused over HTTP (here: the ingress port) ...
        status, body = await stack.request(
            "POST", stack.url("ingress", "/api/settings/https/confirm")
        )
        assert status == 409
        assert body == {"error": routes_mod.HTTPS_CONFIRM_NOT_SECURE}

        # ... and accepted over HTTPS.
        status, body = await stack.request(
            "POST", stack.url("web", "/api/settings/https/confirm", "https")
        )
        assert status == 200, body
        assert isinstance(body, dict) and body["trial_until"] is None
        assert body["request_secure"] is True

        # A second confirm has no trial to end.
        status, body = await stack.request(
            "POST", stack.url("web", "/api/settings/https/confirm", "https")
        )
        assert status == 409
        assert body == {"error": routes_mod.HTTPS_NO_TRIAL}

        # Off is immediate.
        status, body = await stack.request(
            "POST", stack.url("web", "/api/settings/https", "https"), json={"enabled": False}
        )
        assert status == 200
        await stack.wait_for("GET", stack.url("web", "/api/healthz"), 200)
        await stack.wait_for("GET", stack.url("mcp", "/mcp"), 503)

    async def test_an_unconfirmed_trial_rolls_back_to_http(
        self, stack: _Stack, tmp_path: Path
    ) -> None:
        cert, key = write_pair(tmp_path)
        stack.app["tls"]._trial_seconds = 0.2
        status, _ = await stack.request(
            "POST",
            stack.url("web", "/api/settings/https"),
            json={"enabled": True, "certfile": cert, "keyfile": key},
        )
        assert status == 200
        await stack.wait_for("GET", stack.url("web", "/api/healthz"), 200)
        _, body = await stack.request("GET", stack.url("web", "/api/settings/https"))
        assert isinstance(body, dict)
        assert body["enabled"] is False
        assert body["last_error"] == tls.ERROR_MESSAGES["trial_expired"]


class TestHttpsApi:
    async def test_defaults(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
        resp = await client.get("/api/settings/https")
        body = await resp.json()
        assert body["enabled"] is False
        assert body["certfile"] == "/ssl/fullchain.pem"
        assert body["keyfile"] == "/ssl/privkey.pem"
        assert body["supervisor"] is False
        assert body["web_host_port"] is None
        assert body["request_secure"] is False
        assert body["external_url_insecure"] is False

    async def test_host_ports_come_from_the_supervisor(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SUPERVISOR_TOKEN", "t")
        seen: list[str] = []

        def _get(path: str):
            seen.append(path)
            return {"network": {"8099/tcp": 18099, "9099/tcp": None}}

        monkeypatch.setattr(mqtt_config, "supervisor_get", _get)
        body = await (await client.get("/api/settings/https")).json()
        await client.get("/api/settings/https")  # cached: no second Supervisor call
        assert seen == ["/addons/self/info"]
        assert body["supervisor"] is True
        assert body["web_host_port"] == 18099
        assert body["mcp_host_port"] is None

    @pytest.mark.parametrize(
        "payload",
        [{}, {"enabled": "yes"}, ["enabled"]],
    )
    async def test_enabled_is_required(self, client: TestClient, payload) -> None:
        resp = await client.post("/api/settings/https", json=payload, headers=HEADERS)
        assert resp.status == 400

    async def test_paths_must_be_strings(self, client: TestClient) -> None:
        resp = await client.post(
            "/api/settings/https", json={"enabled": False, "certfile": 5}, headers=HEADERS
        )
        assert resp.status == 400
        assert (await resp.json()) == {"error": tls.ERROR_MESSAGES["path_invalid"]}

    async def test_a_missing_cert_gets_a_fixed_message(self, client: TestClient, tmp_path) -> None:
        resp = await client.post(
            "/api/settings/https",
            json={"enabled": True, "certfile": str(tmp_path / "a.pem"), "keyfile": "/k.pem"},
            headers=HEADERS,
        )
        assert resp.status == 400
        assert (await resp.json()) == {"error": tls.ERROR_MESSAGES["cert_missing"]}

    async def test_turning_on_warns_about_an_http_external_url(
        self, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cert, key = write_pair(tmp_path)
        monkeypatch.setenv("PLENUM_EXTERNAL_URL", "http://plenum.example.test:8099")
        client.app["tls"]._apply = None  # the test server has no direct listeners to swap
        resp = await client.post(
            "/api/settings/https",
            json={"enabled": True, "certfile": f" {cert} ", "keyfile": key},
            headers=HEADERS,
        )
        body = await resp.json()
        assert resp.status == 200, body
        assert body["certfile"] == cert  # trimmed
        assert body["external_url_insecure"] is True

    async def test_saving_paths_while_off(self, client: TestClient) -> None:
        resp = await client.post(
            "/api/settings/https",
            json={"enabled": False, "certfile": "/share/c.pem", "keyfile": "/share/k.pem"},
            headers=HEADERS,
        )
        body = await resp.json()
        assert body["certfile"] == "/share/c.pem"
        assert body["enabled"] is False

    def test_changing_https_needs_a_destructive_token(self) -> None:
        assert scopes.required_scope("POST", "/api/settings/https") == scopes.DESTRUCTIVE
        assert scopes.required_scope("POST", "/api/settings/https/confirm") == scopes.DESTRUCTIVE
        assert scopes.required_scope("GET", "/api/settings/https") == scopes.READ


class TestInternalHost:
    def test_supervisor_present_binds_all_interfaces(self) -> None:
        assert main_mod.internal_host({"supervisor_ip": "172.30.32.2"}) == "0.0.0.0"  # type: ignore[arg-type]
        assert main_mod.internal_host({"supervisor_ip": None}) == "127.0.0.1"  # type: ignore[arg-type]


class TestWsCloseAll:
    async def test_closes_every_client_and_survives_a_failure(self) -> None:
        manager = WSManager()
        closed: list[int] = []

        class _WS:
            async def close(self, code: int) -> None:
                closed.append(code)

        class _Broken:
            async def close(self, code: int) -> None:
                raise RuntimeError("gone")

        good, bad = _WS(), _Broken()
        manager._clients.add(good)  # type: ignore[arg-type]
        manager._clients.add(bad)  # type: ignore[arg-type]
        await manager.close_all()
        assert closed == [aiohttp.WSCloseCode.GOING_AWAY]
        with contextlib.suppress(Exception):
            del good, bad


class TestCloseDirectConnections:
    def test_only_connections_on_the_direct_port_are_closed(self) -> None:
        closed: list[str] = []

        class _Transport:
            def __init__(self, sockname):
                self._sockname = sockname

            def get_extra_info(self, key):
                return self._sockname

        class _Handler:
            def __init__(self, name, transport):
                self.name = name
                self.transport = transport

            def close(self):
                closed.append(self.name)

        class _Server:
            connections = [
                _Handler("direct", _Transport(("127.0.0.1", 8099))),
                _Handler("ingress", _Transport(("172.30.33.5", 8098))),
                _Handler("gone", None),
                _Handler("unix", _Transport("/tmp/sock")),
            ]

        class _Runner:
            server = _Server()

        listeners = main_mod.DirectListeners({}, _Runner(), port=8099)  # type: ignore[arg-type]
        listeners._close_direct_connections()
        assert closed == ["direct"]

    def test_no_server_yet(self) -> None:
        class _Runner:
            server = None

        listeners = main_mod.DirectListeners({}, _Runner(), port=8099)  # type: ignore[arg-type]
        listeners._close_direct_connections()

    async def test_stop_before_start_is_a_no_op(self) -> None:
        listeners = main_mod.DirectListeners({}, None, port=8099)  # type: ignore[arg-type]
        await listeners.stop()
