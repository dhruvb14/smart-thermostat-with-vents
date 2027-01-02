# SPDX-License-Identifier: AGPL-3.0-or-later
"""The running Plenum version and the "update available" check (Issue #828).

The version comes from the ``version:`` line of the add-on's ``config.yaml``,
which the image carries at ``/app/config.yaml`` (the Dockerfile copies it to
bake the same value into the frontend footer). ``beta.yml`` rewrites that line
to the beta version before building the beta image, so one file gives the right
answer for stable, beta and the E2E stack's ``version: CI`` image. A checkout
with no ``config.yaml`` next to ``backend/`` reports ``dev``, like the footer.

The update check reads the same line from the channel's ``config.yaml`` on
GitHub **only when asked** (``GET /api/system/update-check``), never on a timer.
Stable's file on ``main`` changes only when a release PR merges, so it names the
latest release; beta's is bumped on every merge to ``main``.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp

log = logging.getLogger(__name__)

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.yaml"

# Reported when no config.yaml is found: a local checkout or a test harness.
DEV_VERSION = "dev"

STABLE = "stable"
BETA = "beta"

# Fixed constants, never built from a request: the endpoint cannot be pointed at
# another host or file.
STABLE_CONFIG_URL = "https://raw.githubusercontent.com/dhruvb14/Plenum/main/smart_vent/config.yaml"
BETA_CONFIG_URL = (
    "https://raw.githubusercontent.com/dhruvb14/Plenum/main/smart_vent_beta/config.yaml"
)
CONFIG_URLS = {STABLE: STABLE_CONFIG_URL, BETA: BETA_CONFIG_URL}

FETCH_TIMEOUT_S = 5.0
# config.yaml is ~3 KB; anything far larger is not the file we asked for.
MAX_CONFIG_BYTES = 64 * 1024

SUCCESS_TTL_S = 6 * 60 * 60
FAILURE_TTL_S = 15 * 60

STATUS_OK = "ok"
STATUS_UNAVAILABLE = "unavailable"
STATUS_NOT_APPLICABLE = "not_applicable"

_VERSION_LINE = re.compile(r"""^version:[ \t]*["']?([^"'\s#]+)["']?[ \t]*(?:#.*)?$""", re.MULTILINE)
_SEMVER = re.compile(r"^(\d{1,6})\.(\d{1,6})\.(\d{1,6})(?:-beta\.(\d{1,6}))?$")
# The stable release sorts after every beta of the same MAJOR.MINOR.PATCH.
_RELEASE_RANK = 1_000_000


def parse_version_line(text: str) -> str | None:
    """The value of the top-level ``version:`` line, quotes stripped."""
    match = _VERSION_LINE.search(text)
    return match.group(1) if match else None


def read_version(path: Path = CONFIG_PATH) -> str:
    """The running version, or ``dev`` when the file is missing or has none."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return DEV_VERSION
    return parse_version_line(text) or DEV_VERSION


def parse_semver(value: str) -> tuple[int, int, int, int] | None:
    """``0.45.0`` → ``(0, 45, 0, RELEASE)``; ``0.45.0-beta.16`` → ``(0, 45, 0, 16)``.

    ``None`` for anything else (``dev``, ``CI``, garbage)."""
    match = _SEMVER.match(value)
    if match is None:
        return None
    major, minor, patch, beta = match.groups()
    return (int(major), int(minor), int(patch), int(beta) if beta is not None else _RELEASE_RANK)


def channel_for(value: str) -> str | None:
    """``beta`` for a beta version, ``stable`` for a release, ``None`` otherwise."""
    parsed = parse_semver(value)
    if parsed is None:
        return None
    return STABLE if parsed[3] == _RELEASE_RANK else BETA


def is_newer(candidate: str | None, than: str | None) -> bool:
    """True only when both parse and ``candidate`` is strictly newer."""
    if candidate is None or than is None:
        return False
    a, b = parse_semver(candidate), parse_semver(than)
    return a is not None and b is not None and a > b


Fetcher = Callable[[str], Awaitable[str]]


async def fetch_text(url: str) -> str:
    """GET ``url`` and return its body, refusing a non-200 or an oversized body."""
    timeout = aiohttp.ClientTimeout(total=FETCH_TIMEOUT_S)
    async with aiohttp.ClientSession(timeout=timeout) as session, session.get(url) as resp:
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}")
        body = await resp.content.read(MAX_CONFIG_BYTES + 1)
        if len(body) > MAX_CONFIG_BYTES:
            raise RuntimeError("response too large")
        return body.decode("utf-8")


class UpdateChecker:
    """Compares the running version with the channel's ``config.yaml`` on GitHub.

    The outcome is cached in memory (6 h after a success, 15 min after a
    failure) so several open browsers do not each reach GitHub; ``refresh``
    skips the cache.
    """

    def __init__(
        self,
        current_version: str,
        fetch: Fetcher = fetch_text,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.current_version = current_version
        self.channel = channel_for(current_version)
        self._fetch = fetch
        self._clock = clock
        self._cached: dict[str, Any] | None = None
        self._expires_at = 0.0

    async def check(self, refresh: bool = False) -> dict[str, Any]:
        """``current_version``, ``channel``, ``latest_version``,
        ``update_available``, ``checked_at`` and ``status``."""
        if self.channel is None:
            return self._result(STATUS_NOT_APPLICABLE, None, None)
        now = self._clock()
        if not refresh and self._cached is not None and now < self._expires_at:
            return self._cached
        url = CONFIG_URLS[self.channel]
        checked_at = datetime.now(UTC).isoformat()
        try:
            text = await self._fetch(url)
        except Exception:
            log.exception(
                "Update check could not read the %s config.yaml from GitHub", self.channel
            )
            text = None
        latest = parse_version_line(text) if text is not None else None
        if latest is not None and parse_semver(latest) is not None:
            result = self._result(STATUS_OK, latest, checked_at)
            ttl = SUCCESS_TTL_S
        else:
            if text is not None:
                log.warning(
                    "Update check found no usable version in the %s config.yaml", self.channel
                )
            result = self._result(STATUS_UNAVAILABLE, None, checked_at)
            ttl = FAILURE_TTL_S
        self._cached = result
        self._expires_at = now + ttl
        return result

    def _result(self, status: str, latest: str | None, checked_at: str | None) -> dict[str, Any]:
        return {
            "current_version": self.current_version,
            "channel": self.channel,
            "latest_version": latest,
            "update_available": is_newer(latest, self.current_version),
            "checked_at": checked_at,
            "status": status,
        }


RUNNING_VERSION = read_version()
