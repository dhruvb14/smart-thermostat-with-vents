# SPDX-License-Identifier: AGPL-3.0-or-later
"""The running-version reader and the GitHub update check (Issue #828)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from backend import version
from backend.mcp_http import build_mcp_server
from backend.mcp_server import build_server

STABLE_YAML = 'name: "Plenum"\nversion: "0.46.0"\nslug: "smart_vent"\n'
BETA_YAML = 'name: "Plenum (Beta)"\nversion: "0.46.0-beta.3"\n'


class TestParseVersionLine:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ('version: "0.45.0"\n', "0.45.0"),
            ("version: '0.45.0-beta.16'\n", "0.45.0-beta.16"),
            ("version: 0.45.0\n", "0.45.0"),
            ('version: "CI"  # pinned by the E2E build\n', "CI"),
            ('name: "Plenum"\nversion: "1.2.3"\nslug: x\n', "1.2.3"),
        ],
    )
    def test_reads_the_top_level_version(self, text: str, expected: str) -> None:
        assert version.parse_version_line(text) == expected

    def test_ignores_an_indented_version_key(self) -> None:
        # A nested key (e.g. under options) is not the add-on's version.
        assert version.parse_version_line("options:\n  version: 9.9.9\n") is None

    def test_none_without_a_version_line(self) -> None:
        assert version.parse_version_line("name: Plenum\n") is None


class TestReadVersion:
    def test_reads_the_file(self, tmp_path: Path) -> None:
        path = tmp_path / "config.yaml"
        path.write_text(STABLE_YAML, encoding="utf-8")
        assert version.read_version(path) == "0.46.0"

    def test_missing_file_is_dev(self, tmp_path: Path) -> None:
        assert version.read_version(tmp_path / "absent.yaml") == "dev"

    def test_file_without_a_version_is_dev(self, tmp_path: Path) -> None:
        path = tmp_path / "config.yaml"
        path.write_text("name: Plenum\n", encoding="utf-8")
        assert version.read_version(path) == "dev"

    def test_running_version_comes_from_the_addon_config(self) -> None:
        # This checkout carries smart_vent/config.yaml next to backend/, like
        # /app/config.yaml in the image.
        expected = version.parse_version_line(version.CONFIG_PATH.read_text(encoding="utf-8"))
        assert expected == version.RUNNING_VERSION


class TestSemver:
    def test_release_and_beta_parse(self) -> None:
        assert version.parse_semver("0.45.0") == (0, 45, 0, 1_000_000)
        assert version.parse_semver("0.45.0-beta.16") == (0, 45, 0, 16)

    @pytest.mark.parametrize(
        "value", ["dev", "CI", "0.45", "0.45.0-rc.1", "v0.45.0", "0.45.0-beta."]
    )
    def test_others_do_not_parse(self, value: str) -> None:
        assert version.parse_semver(value) is None

    @pytest.mark.parametrize(
        ("value", "channel"),
        [("0.45.0", "stable"), ("0.45.0-beta.16", "beta"), ("dev", None), ("CI", None)],
    )
    def test_channel(self, value: str, channel: str | None) -> None:
        assert version.channel_for(value) == channel

    @pytest.mark.parametrize(
        ("candidate", "than", "newer"),
        [
            ("0.46.0", "0.45.0", True),
            ("0.45.1", "0.45.0", True),
            ("1.0.0", "0.99.99", True),
            ("0.45.0", "0.45.0", False),
            ("0.44.9", "0.45.0", False),
            ("0.45.0-beta.17", "0.45.0-beta.16", True),
            ("0.45.0-beta.10", "0.45.0-beta.9", True),
            ("0.45.0", "0.45.0-beta.16", True),
            ("0.45.0-beta.16", "0.45.0", False),
            ("0.45.1-beta.1", "0.45.0", True),
            ("garbage", "0.45.0", False),
            ("0.46.0", "dev", False),
            (None, "0.45.0", False),
            ("0.46.0", None, False),
        ],
    )
    def test_is_newer(self, candidate: str | None, than: str | None, newer: bool) -> None:
        assert version.is_newer(candidate, than) is newer


class FakeFetch:
    def __init__(self, *replies: str | Exception) -> None:
        self.replies = list(replies)
        self.urls: list[str] = []

    async def __call__(self, url: str) -> str:
        self.urls.append(url)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class TestUpdateChecker:
    async def test_newer_stable_release(self) -> None:
        fetch = FakeFetch(STABLE_YAML)
        result = await version.UpdateChecker("0.45.0", fetch=fetch).check()
        assert fetch.urls == [version.STABLE_CONFIG_URL]
        assert result["current_version"] == "0.45.0"
        assert result["channel"] == "stable"
        assert result["latest_version"] == "0.46.0"
        assert result["update_available"] is True
        assert result["status"] == "ok"
        assert result["checked_at"].endswith("+00:00")

    async def test_beta_checks_the_beta_file(self) -> None:
        fetch = FakeFetch(BETA_YAML)
        result = await version.UpdateChecker("0.46.0-beta.2", fetch=fetch).check()
        assert fetch.urls == [version.BETA_CONFIG_URL]
        assert result["channel"] == "beta"
        assert result["latest_version"] == "0.46.0-beta.3"
        assert result["update_available"] is True

    async def test_same_version_is_not_an_update(self) -> None:
        result = await version.UpdateChecker("0.46.0", fetch=FakeFetch(STABLE_YAML)).check()
        assert result["status"] == "ok"
        assert result["update_available"] is False

    async def test_older_published_version_is_not_an_update(self) -> None:
        result = await version.UpdateChecker("0.47.0", fetch=FakeFetch(STABLE_YAML)).check()
        assert result["latest_version"] == "0.46.0"
        assert result["update_available"] is False

    @pytest.mark.parametrize("value", ["dev", "CI"])
    async def test_dev_and_ci_builds_never_reach_github(self, value: str) -> None:
        fetch = FakeFetch()
        result = await version.UpdateChecker(value, fetch=fetch).check(refresh=True)
        assert fetch.urls == []
        assert result == {
            "current_version": value,
            "channel": None,
            "latest_version": None,
            "update_available": False,
            "checked_at": None,
            "status": "not_applicable",
        }

    async def test_network_failure_is_unavailable_and_logged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        fetch = FakeFetch(OSError("secret-host.internal unreachable"))
        with caplog.at_level(logging.ERROR, logger="backend.version"):
            result = await version.UpdateChecker("0.45.0", fetch=fetch).check()
        assert result["status"] == "unavailable"
        assert result["latest_version"] is None
        assert result["update_available"] is False
        assert "secret-host" not in repr(result)
        record = next(r for r in caplog.records if "Update check could not read" in r.getMessage())
        assert record.exc_info is not None

    @pytest.mark.parametrize("body", ["name: Plenum\n", 'version: "latest"\n'])
    async def test_unusable_file_is_unavailable(
        self, body: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="backend.version"):
            result = await version.UpdateChecker("0.45.0", fetch=FakeFetch(body)).check()
        assert result["status"] == "unavailable"
        assert result["latest_version"] is None
        assert any("no usable version" in r.getMessage() for r in caplog.records)

    async def test_success_is_cached_for_six_hours(self) -> None:
        clock = Clock()
        fetch = FakeFetch(STABLE_YAML, 'version: "0.47.0"\n')
        checker = version.UpdateChecker("0.45.0", fetch=fetch, clock=clock)
        first = await checker.check()
        clock.now += version.SUCCESS_TTL_S - 1
        assert await checker.check() is first
        assert len(fetch.urls) == 1
        clock.now += 1
        assert (await checker.check())["latest_version"] == "0.47.0"
        assert len(fetch.urls) == 2

    async def test_failure_is_cached_for_fifteen_minutes(self) -> None:
        clock = Clock()
        fetch = FakeFetch(OSError("down"), STABLE_YAML)
        checker = version.UpdateChecker("0.45.0", fetch=fetch, clock=clock)
        assert (await checker.check())["status"] == "unavailable"
        clock.now += version.FAILURE_TTL_S - 1
        assert (await checker.check())["status"] == "unavailable"
        assert len(fetch.urls) == 1
        clock.now += 1
        assert (await checker.check())["status"] == "ok"

    async def test_refresh_skips_the_cache(self) -> None:
        fetch = FakeFetch(STABLE_YAML, 'version: "0.47.0"\n')
        checker = version.UpdateChecker("0.45.0", fetch=fetch, clock=Clock())
        await checker.check()
        assert (await checker.check(refresh=True))["latest_version"] == "0.47.0"
        assert len(fetch.urls) == 2


class TestFetchText:
    """The real fetcher, against a local server standing in for GitHub."""

    async def _serve(self, handler: Any) -> TestServer:
        app = web.Application()
        app.router.add_get("/config.yaml", handler)
        server = TestServer(app)
        await server.start_server()
        return server

    async def test_returns_the_body(self) -> None:
        async def ok(_: web.Request) -> web.Response:
            return web.Response(text=STABLE_YAML)

        server = await self._serve(ok)
        try:
            assert await version.fetch_text(str(server.make_url("/config.yaml"))) == STABLE_YAML
        finally:
            await server.close()

    async def test_non_200_raises(self) -> None:
        async def missing(_: web.Request) -> web.Response:
            return web.Response(status=404, text="404: Not Found")

        server = await self._serve(missing)
        try:
            with pytest.raises(RuntimeError, match="HTTP 404"):
                await version.fetch_text(str(server.make_url("/config.yaml")))
        finally:
            await server.close()

    async def test_oversized_body_raises(self) -> None:
        async def huge(_: web.Request) -> web.Response:
            return web.Response(body=b"x" * (version.MAX_CONFIG_BYTES + 1))

        server = await self._serve(huge)
        try:
            with pytest.raises(RuntimeError, match="too large"):
                await version.fetch_text(str(server.make_url("/config.yaml")))
        finally:
            await server.close()


class TestMcpServerVersion:
    def test_http_server_reports_the_running_version(self) -> None:
        server = build_mcp_server([], None, "http://127.0.0.1:1", "token")  # type: ignore[arg-type]
        assert server.version == version.RUNNING_VERSION

    async def test_stdio_server_reports_the_running_version(self) -> None:
        import aiosqlite

        conn = await aiosqlite.connect(":memory:")
        try:
            assert build_server(conn).version == version.RUNNING_VERSION
        finally:
            await conn.close()
