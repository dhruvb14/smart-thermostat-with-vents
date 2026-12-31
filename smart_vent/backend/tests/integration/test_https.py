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
import ssl
import time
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
from .mcp_wire import RawMcpClient, tool_failed, tool_result_json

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
    manager: tls.TlsManager = app["tls"]
    direct_ctx = await manager.boot()  # as main() does: before any port listens
    await web.TCPSite(runner, main_mod.internal_host(app), ports["ingress"]).start()
    s = _Stack(app, runner, ports)
    s.listeners = main_mod.DirectListeners(app, runner, port=ports["web"])
    await s.listeners.start(direct_ctx)
    manager.start(s.listeners.apply, direct_ctx)
    try:
        yield s
    finally:
        await manager.stop()
        await s.listeners.stop()
        await s.session.close()
        await runner.cleanup()


async def _settings_once(stack: _Stack, done) -> dict:
    """Poll the HTTPS setting over ingress until ``done(body)``; that body."""
    body: object = None
    for _ in range(150):
        _, body = await stack.request("GET", stack.url("ingress", "/api/settings/https"))
        if isinstance(body, dict) and done(body):
            return body
        await asyncio.sleep(0.03)
    raise AssertionError(f"the HTTPS setting never got there: {body!r}")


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
        # Without HSTS: a browser would apply it to every port of the hostname,
        # Home Assistant's own included.
        async with stack.session.get(
            stack.url("web", "/api/healthz", "https"), ssl=False, headers=HEADERS
        ) as resp:
            assert resp.status == 200
            assert resp.url.scheme == "https"
            assert "Strict-Transport-Security" not in resp.headers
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
        body = await _settings_once(stack, lambda b: b["enabled"] is False)
        assert body["last_error"] == tls.ERROR_MESSAGES["trial_expired"]
        await stack.wait_for("GET", stack.url("web", "/api/healthz"), 200)


def _client_tls() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


async def _keepalive_get(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bytes:
    """One keep-alive GET /api/healthz on an open connection; the status line."""
    writer.write(b"GET /api/healthz HTTP/1.1\r\nHost: plenum\r\n\r\n")
    await writer.drain()
    status = await asyncio.wait_for(reader.readline(), 5)
    length = 0
    while (line := await asyncio.wait_for(reader.readline(), 5)) not in (b"\r\n", b""):
        name, _, value = line.decode().partition(":")
        if name.lower() == "content-length":
            length = int(value)
    await reader.readexactly(length)
    return status


class TestTheSwapOverRealConnections:
    async def test_turning_https_on_from_an_mcp_tool_call_answers_the_call(
        self, stack: _Stack, tmp_path: Path
    ) -> None:
        # The MCP server serves the tool call that asks it to restart. The
        # swap must wait for the answer instead of the answer waiting for the
        # swap, which used to hold the call until uvicorn dropped it.
        cert, key = write_pair(tmp_path)
        await stack.app["scheduler"].set_mcp_enabled(True)
        mcp = RawMcpClient(stack.session, stack.url("mcp", "/mcp"))
        await mcp.initialize("2025-06-18")
        started = time.monotonic()
        reply = await mcp.call_tool_raw(
            "post_settings_https", {"enabled": True, "certfile": cert, "keyfile": key}
        )
        elapsed = time.monotonic() - started
        assert not tool_failed(reply), reply
        body = tool_result_json(reply)
        assert body["enabled"] is True and body["trial_until"] is not None
        assert elapsed < 2, f"the tool call took {elapsed:.1f}s"
        await stack.wait_for("GET", stack.url("web", "/api/healthz", "https"), 200)
        await stack.app["scheduler"].set_mcp_enabled(False)  # so /mcp answers a plain 503
        await stack.wait_for("GET", stack.url("mcp", "/mcp", "https"), 503)

    async def test_old_keepalive_connections_close_and_new_ones_stay_open(
        self, stack: _Stack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cert, key = write_pair(tmp_path)
        assert stack.listeners is not None
        web_port = stack.ports["web"]

        # A browser holding a plain-HTTP keep-alive connection to the web UI.
        old_reader, old_writer = await asyncio.open_connection("127.0.0.1", web_port)
        assert b"200" in await _keepalive_get(old_reader, old_writer)

        # A client that connects to the HTTPS listener the moment it is up,
        # before anything else in the swap has run.
        fresh: list[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = []
        real_start = stack.listeners.start

        async def _start_then_connect(ctx: ssl.SSLContext | None) -> None:
            await real_start(ctx)
            if ctx is not None:
                pair = await asyncio.open_connection("127.0.0.1", web_port, ssl=_client_tls())
                assert b"200" in await _keepalive_get(*pair)
                fresh.append(pair)

        monkeypatch.setattr(stack.listeners, "start", _start_then_connect)
        status, _ = await stack.request(
            "POST",
            stack.url("ingress", "/api/settings/https"),
            json={"enabled": True, "certfile": cert, "keyfile": key},
        )
        assert status == 200
        await stack.wait_for("GET", stack.url("web", "/api/healthz", "https"), 200)
        assert fresh, "the HTTPS listener never started"

        # The plain-HTTP connection from before the swap was closed ...
        assert await asyncio.wait_for(old_reader.read(), 5) == b""
        # ... and the one made on the new listener still answers.
        assert b"200" in await _keepalive_get(*fresh[0])
        for _, writer in [(old_reader, old_writer), *fresh]:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def test_a_failed_swap_falls_back_to_http(
        self, stack: _Stack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cert, key = write_pair(tmp_path)
        assert stack.listeners is not None
        real_start = stack.listeners.start

        async def _https_cannot_bind(ctx: ssl.SSLContext | None) -> None:
            if ctx is not None:
                raise OSError(98, "Address already in use")
            await real_start(ctx)

        monkeypatch.setattr(stack.listeners, "start", _https_cannot_bind)
        status, _ = await stack.request(
            "POST",
            stack.url("ingress", "/api/settings/https"),
            json={"enabled": True, "certfile": cert, "keyfile": key},
        )
        assert status == 200
        body = await _settings_once(stack, lambda b: b["enabled"] is False)
        await stack.wait_for("GET", stack.url("web", "/api/healthz"), 200)
        assert body["enabled"] is False
        assert body["serving_https"] is False
        assert body["last_error"] == tls.ERROR_MESSAGES["switch_failed"]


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

    async def test_a_supervisor_blip_is_not_cached(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SUPERVISOR_TOKEN", "t")
        answers: list[dict | None] = [None, {"network": {"8099/tcp": 18099}}]
        monkeypatch.setattr(mqtt_config, "supervisor_get", lambda path: answers.pop(0))
        first = await (await client.get("/api/settings/https")).json()
        assert first["web_host_port"] is None
        second = await (await client.get("/api/settings/https")).json()
        assert second["web_host_port"] == 18099
        assert answers == []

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
        monkeypatch.setenv("PLENUM_EXTERNAL_URL", "  HTTP://plenum.example.test:8099")
        resp = await client.post(
            "/api/settings/https",
            json={"enabled": True, "certfile": f" {cert} ", "keyfile": key},
            headers=HEADERS,
        )
        body = await resp.json()
        assert resp.status == 200, body
        assert body["certfile"] == cert  # trimmed
        assert body["external_url_insecure"] is True
        logged = await (await client.get("/api/logs/events")).json()
        events = logged if isinstance(logged, list) else logged["events"]
        details = [e.get("details") for e in events]
        assert {"certfile": cert, "keyfile": key} in details  # trimmed in the log too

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
    def test_supervisor_present_binds_all_interfaces(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
        assert main_mod.internal_host({"supervisor_ip": "172.30.32.2"}) == "0.0.0.0"  # type: ignore[arg-type]
        assert main_mod.internal_host({"supervisor_ip": None}) == "127.0.0.1"  # type: ignore[arg-type]

    def test_an_add_on_binds_all_interfaces_even_if_the_lookup_failed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SUPERVISOR_TOKEN", "t")
        assert main_mod.internal_host({"supervisor_ip": None}) == "0.0.0.0"  # type: ignore[arg-type]


class TestPortClash:
    def test_three_different_ports_are_fine(self) -> None:
        assert main_mod.port_clash(8099, 8098, 9099) is None

    def test_port_zero_never_clashes(self) -> None:
        # 0 asks the OS for any free port, a different one per listener.
        assert main_mod.port_clash(0, 0, 0) is None

    def test_names_the_first_two_that_clash(self) -> None:
        assert main_mod.port_clash(8098, 8098, 8098) == (
            "PORT and INGRESS_PORT are both 8098. Plenum listens on each of PORT, "
            "INGRESS_PORT and MCP_PORT separately, so give them different numbers."
        )


class TestWsCloseOnPort:
    async def test_closes_only_that_ports_clients_and_survives_a_failure(self) -> None:
        manager = WSManager()
        closed: list[str] = []

        class _WS:
            def __init__(self, name: str) -> None:
                self.name = name

            async def close(self, code: int) -> None:
                assert code == aiohttp.WSCloseCode.GOING_AWAY
                closed.append(self.name)

        class _Broken:
            async def close(self, code: int) -> None:
                raise RuntimeError("gone")

        direct, ingress, bad = _WS("direct"), _WS("ingress"), _Broken()
        for ws, port in ((direct, 8099), (ingress, 8098), (bad, 8099)):
            manager._clients.add(ws)  # type: ignore[arg-type]
            manager._ports[ws] = port  # type: ignore[index]
        await manager.close_on_port(8099)
        assert closed == ["direct"]
        with contextlib.suppress(Exception):
            del direct, ingress, bad

    async def test_a_browser_on_the_direct_port_is_closed_one_on_ingress_is_not(
        self, stack: _Stack, tmp_path: Path
    ) -> None:
        cert, key = write_pair(tmp_path)
        direct = await stack.session.ws_connect(stack.url("web", "/ws"), headers=HEADERS)
        sidebar = await stack.session.ws_connect(stack.url("ingress", "/ws"), headers=HEADERS)
        try:
            status, _ = await stack.request(
                "POST",
                stack.url("ingress", "/api/settings/https"),
                json={"enabled": True, "certfile": cert, "keyfile": key},
            )
            assert status == 200
            ended = (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
            while (msg := await asyncio.wait_for(direct.receive(), 10)).type not in ended:
                assert msg.type == aiohttp.WSMsgType.TEXT  # live events until the swap
            await stack.wait_for("GET", stack.url("web", "/api/healthz", "https"), 200)
            assert not sidebar.closed
        finally:
            await direct.close()
            await sidebar.close()

    def test_local_port_without_a_transport(self) -> None:
        from backend.api import ws_handler

        class _Req:
            transport = None

        assert ws_handler._local_port(_Req()) is None  # type: ignore[arg-type]


class TestCloseDirectConnections:
    async def test_only_connections_on_the_direct_port_are_closed(self) -> None:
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
                closed.append(f"close {self.name}")

            async def shutdown(self, timeout):
                assert timeout == main_mod.DIRECT_CLOSE_TIMEOUT
                closed.append(f"shutdown {self.name}")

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
        await listeners._close_direct_connections()
        assert closed == ["close direct", "shutdown direct"]

    async def test_no_server_yet(self) -> None:
        class _Runner:
            server = None

        listeners = main_mod.DirectListeners({}, _Runner(), port=8099)  # type: ignore[arg-type]
        await listeners._close_direct_connections()

    async def test_stop_before_start_is_a_no_op(self) -> None:
        listeners = main_mod.DirectListeners({}, None, port=8099)  # type: ignore[arg-type]
        await listeners.stop()
