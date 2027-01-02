# SPDX-License-Identifier: AGPL-3.0-or-later
"""The CSRF Origin check accepts the origin of plenum_external_url (Issue #827).

Behind a reverse proxy that rewrites ``Host``, the browser's ``Origin`` names
the public address while ``request.host`` names the internal one, so the live
update WebSocket (which cannot carry ``X-Requested-With``) used to get 403. The
operator's declared ``plenum_external_url`` is now accepted as a same-site
origin, by exact match only.
"""

from __future__ import annotations

import contextlib
import logging
import os
import tempfile
from collections.abc import AsyncIterator, Callable

import aiohttp
import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer

from backend.main import build_app, external_origin

from .fake_ha import FakeHomeAssistant

PUBLIC = "https://plenum.example.com"
ROOM = {"name": "Proxy", "thermostat_entity_id": "climate.proxy"}


class TestExternalOrigin:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("https://plenum.example.com", "https://plenum.example.com"),
            ("https://plenum.example.com/", "https://plenum.example.com"),
            ("https://plenum.example.com/plenum/sub/", "https://plenum.example.com"),
            ("https://plenum.example.com/?q=1#frag", "https://plenum.example.com"),
            ("  HTTPS://Plenum.Example.COM  ", "https://plenum.example.com"),
            ("https://plenum.example.com:443", "https://plenum.example.com"),
            ("http://plenum.example.com:80/", "http://plenum.example.com"),
            ("https://plenum.example.com:8443", "https://plenum.example.com:8443"),
            ("http://192.168.1.10:8099", "http://192.168.1.10:8099"),
            ("http://[fe80::1]:8099/", "http://[fe80::1]:8099"),
            ("https://user:secret@plenum.example.com", "https://plenum.example.com"),
        ],
    )
    def test_origin_of_a_valid_url(self, url: str, expected: str) -> None:
        assert external_origin(url) == expected

    @pytest.mark.parametrize(
        "url",
        [
            "",
            "   ",
            "plenum.example.com",  # no scheme
            "ftp://plenum.example.com",
            "wss://plenum.example.com",
            "https://",  # no host
            "https:///path",
            "https://plenum.example.com:notaport",
            "https://plenum.example.com:99999",
        ],
    )
    def test_unusable_value_gives_none(self, url: str) -> None:
        assert external_origin(url) is None


@pytest_asyncio.fixture
async def client_with_url(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Callable]:
    """Factory: a started TestClient whose app was built with
    PLENUM_EXTERNAL_URL set to the given value (or unset for None)."""
    made: list[tuple[TestClient, str]] = []

    async def _make(url: str | None) -> TestClient:
        if url is None:
            monkeypatch.delenv("PLENUM_EXTERNAL_URL", raising=False)
        else:
            monkeypatch.setenv("PLENUM_EXTERNAL_URL", url)
        fd, db = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        app = build_app(FakeHomeAssistant(), db, frontend_dist=None, start_ha=False)  # type: ignore[arg-type]
        c = TestClient(TestServer(app))
        await c.start_server()
        made.append((c, db))
        return c

    yield _make
    for c, db in made:
        await c.close()
        for suffix in ("", "-wal", "-shm"):
            with contextlib.suppress(OSError):
                os.unlink(db + suffix)


class TestAcceptedBehindProxy:
    @pytest.mark.parametrize("url", [PUBLIC, PUBLIC + "/", PUBLIC + "/plenum/"])
    async def test_websocket_from_external_origin_is_accepted(self, client_with_url, url) -> None:
        client = await client_with_url(url)
        # The test server's Host is 127.0.0.1:<port>, so this is the proxied
        # shape: Origin names the public address, Host the internal one.
        async with client.ws_connect("/ws", origin=PUBLIC) as ws:
            assert not ws.closed
            await ws.close()

    async def test_post_from_external_origin_is_accepted(self, client_with_url) -> None:
        client = await client_with_url(PUBLIC)
        resp = await client.post("/api/rooms", json=ROOM, headers={"Origin": PUBLIC})
        assert resp.status == 201
        assert (await resp.json())["name"] == "Proxy"

    async def test_host_match_still_accepted_when_url_is_set(self, client_with_url) -> None:
        client = await client_with_url(PUBLIC)
        origin = str(client.make_url("")).rstrip("/")
        async with client.ws_connect("/ws", origin=origin) as ws:
            assert not ws.closed
            await ws.close()


class TestRejected:
    @pytest.mark.parametrize(
        "origin",
        [
            "http://plenum.example.com",  # scheme differs
            "https://plenum.example.com:8443",  # port differs
            "https://evil.plenum.example.com",  # subdomain
            "https://plenum.example.com.evil.net",  # suffix
            "https://example.com",  # parent domain
            "https://plenum.example.com/",  # not a serialised origin
            "null",
        ],
    )
    async def test_near_miss_origin_is_rejected(self, client_with_url, origin, caplog) -> None:
        client = await client_with_url(PUBLIC)
        with caplog.at_level(logging.WARNING, logger="backend.main"):
            resp = await client.post("/api/rooms", json=ROOM, headers={"Origin": origin})
            with pytest.raises(aiohttp.WSServerHandshakeError) as exc:
                await client.ws_connect("/ws", origin=origin)
        assert resp.status == 403
        # The response stays generic: the configured URL is never echoed back.
        body = await resp.text()
        assert body == "CSRF check failed"
        assert exc.value.status == 403
        assert (
            f"CSRF check failed: Origin {origin} matches neither Host "
            f"{client.host}:{client.port} nor the origin of plenum_external_url"
        ) in caplog.text

    @pytest.mark.parametrize("url", [None, "", "   ", "plenum.example.com"])
    async def test_without_usable_url_behaviour_is_unchanged(
        self, client_with_url, url, caplog
    ) -> None:
        client = await client_with_url(url)
        with (
            caplog.at_level(logging.WARNING, logger="backend.main"),
            pytest.raises(aiohttp.WSServerHandshakeError) as exc,
        ):
            await client.ws_connect("/ws", origin=PUBLIC)
        assert exc.value.status == 403
        assert (
            f"CSRF check failed: Origin {PUBLIC} does not match Host "
            f"{client.host}:{client.port}. If you open Plenum at {PUBLIC} through a "
            "reverse proxy, set plenum_external_url to that address"
        ) in caplog.text
        # Same-host requests work exactly as before.
        origin = str(client.make_url("")).rstrip("/")
        async with client.ws_connect("/ws", origin=origin) as ws:
            assert not ws.closed
            await ws.close()

    async def test_websocket_without_origin_still_rejected(self, client_with_url) -> None:
        client = await client_with_url(PUBLIC)
        resp = await client.get("/ws", headers={"Upgrade": "websocket", "Connection": "Upgrade"})
        assert resp.status == 403
        assert "missing Origin" in await resp.text()


class TestStartupLogging:
    async def test_valid_url_is_logged_as_accepted_origin(self, client_with_url, caplog) -> None:
        with caplog.at_level(logging.INFO, logger="backend.main"):
            client = await client_with_url("https://Plenum.example.com:443/ui/")
        assert client.app["external_origin"] == PUBLIC
        assert (
            "plenum_external_url is set: requests from its origin are accepted as same-site"
        ) in caplog.text
        assert "plenum.example.com" not in caplog.text.lower()

    async def test_unusable_url_warns_and_is_not_used(self, client_with_url, caplog) -> None:
        with caplog.at_level(logging.WARNING, logger="backend.main"):
            client = await client_with_url("plenum.example.com")
        assert client.app["external_origin"] is None
        assert (
            "plenum_external_url is not an http:// or https:// URL with a host, so it "
            "is not used for the same-site (CSRF) check"
        ) in caplog.text

    async def test_unset_url_logs_nothing(self, client_with_url, caplog) -> None:
        with caplog.at_level(logging.INFO, logger="backend.main"):
            client = await client_with_url(None)
        assert client.app["external_origin"] is None
        assert "plenum_external_url" not in caplog.text
