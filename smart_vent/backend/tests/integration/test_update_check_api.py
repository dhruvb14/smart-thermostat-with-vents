# SPDX-License-Identifier: AGPL-3.0-or-later
"""REST surface of the running version and the update check (Issue #828)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable

import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from backend import db, version
from backend.api.routes import UPDATE_DISMISS_INVALID, UPDATE_DISMISSED_KEY


class FakeFetch:
    def __init__(self, body: str | Exception) -> None:
        self.body = body
        self.calls = 0

    async def __call__(self, url: str) -> str:
        self.calls += 1
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


@pytest_asyncio.fixture
async def make_update_client(app: web.Application) -> AsyncIterator[Callable]:
    clients: list[TestClient] = []

    async def _make(running: str, body: str | Exception) -> tuple[TestClient, FakeFetch]:
        fetch = FakeFetch(body)
        app["version"] = running
        app["update_checker"] = version.UpdateChecker(running, fetch=fetch)
        c = TestClient(TestServer(app))
        await c.start_server()
        clients.append(c)
        return c, fetch

    yield _make
    for c in clients:
        await c.close()


class TestSystemStatusVersion:
    async def test_status_reports_the_running_version(self, client: TestClient) -> None:
        resp = await client.get("/api/system/status")
        assert resp.status == 200
        assert (await resp.json())["version"] == version.RUNNING_VERSION

    async def test_healthz_does_not_reveal_the_version(self, client: TestClient) -> None:
        # /api/healthz is auth-exempt; the version is only readable after login.
        resp = await client.get("/api/healthz")
        assert await resp.json() == {"ok": True}


class TestUpdateCheck:
    async def test_reports_a_newer_release(self, make_update_client: Callable) -> None:
        client, _ = await make_update_client("0.45.0", 'version: "0.46.0"\n')
        resp = await client.get("/api/system/update-check")
        assert resp.status == 200
        body = await resp.json()
        assert body["current_version"] == "0.45.0"
        assert body["channel"] == "stable"
        assert body["latest_version"] == "0.46.0"
        assert body["update_available"] is True
        assert body["status"] == "ok"
        assert body["dismissed_version"] is None
        assert body["dismissed"] is False

    async def test_result_is_cached_and_refresh_asks_again(
        self, make_update_client: Callable
    ) -> None:
        client, fetch = await make_update_client("0.45.0", 'version: "0.46.0"\n')
        await client.get("/api/system/update-check")
        await client.get("/api/system/update-check")
        assert fetch.calls == 1
        await client.get("/api/system/update-check?refresh=true")
        assert fetch.calls == 2

    async def test_unreachable_github_returns_no_detail(self, make_update_client: Callable) -> None:
        client, _ = await make_update_client("0.45.0", OSError("dns failure for internal-host"))
        resp = await client.get("/api/system/update-check")
        assert resp.status == 200
        text = await resp.text()
        assert "internal-host" not in text
        body = await resp.json()
        assert body["status"] == "unavailable"
        assert body["update_available"] is False
        assert body["dismissed"] is False


class TestDismiss:
    async def test_dismiss_hides_this_version_until_a_newer_one(
        self, make_update_client: Callable
    ) -> None:
        client, fetch = await make_update_client("0.45.0", 'version: "0.46.0"\n')
        resp = await client.post("/api/system/update-check/dismiss", json={"version": "0.46.0"})
        assert resp.status == 200
        body = await resp.json()
        assert body["dismissed_version"] == "0.46.0"
        assert body["dismissed"] is True
        assert body["update_available"] is True

        conn = await client.app["scheduler"].get_db()
        assert await db.get_system_setting(conn, UPDATE_DISMISSED_KEY) == "0.46.0"

        # A newer release brings the banner back.
        fetch.body = 'version: "0.47.0"\n'
        body = await (await client.get("/api/system/update-check?refresh=1")).json()
        assert body["latest_version"] == "0.47.0"
        assert body["dismissed_version"] == "0.46.0"
        assert body["dismissed"] is False

    async def test_dismiss_rejects_a_non_version(self, make_update_client: Callable) -> None:
        client, _ = await make_update_client("0.45.0", 'version: "0.46.0"\n')
        for payload in ({"version": "latest"}, {"version": 46}, {}, ["0.46.0"]):
            resp = await client.post("/api/system/update-check/dismiss", json=payload)
            assert resp.status == 400
            assert (await resp.json())["error"] == UPDATE_DISMISS_INVALID
        conn = await client.app["scheduler"].get_db()
        assert await db.get_system_setting(conn, UPDATE_DISMISSED_KEY) == ""

    async def test_dismiss_rejects_invalid_json(self, make_update_client: Callable) -> None:
        client, _ = await make_update_client("0.45.0", 'version: "0.46.0"\n')
        resp = await client.post(
            "/api/system/update-check/dismiss",
            data="{",
            headers={"Content-Type": "application/json"},
        )
        assert resp.status == 400
        assert (await resp.json())["error"] == "Invalid JSON body"
