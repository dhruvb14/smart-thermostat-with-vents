# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTPS for the direct ports (Issue #817).

The web UI port (8099) and the MCP port (9099) can serve TLS with a certificate
the operator already has, typically the one Home Assistant's Let's Encrypt
add-on writes to ``/ssl``. Ingress and the in-process loopback callers use a
separate internal port that always speaks HTTP, so nothing here touches them.

State lives in ``system_settings``:

* ``https_enabled``   "1" / "0"
* ``https_certfile``  absolute path inside the container
* ``https_keyfile``   absolute path inside the container
* ``https_trial_until`` ISO-8601 UTC deadline while a five-minute trial runs, else ""
* ``https_last_error`` failure kind (a key of ``ERROR_MESSAGES``), else ""

Turning HTTPS on starts a trial: unless someone presses **Keep HTTPS** over
HTTPS before the deadline, Plenum rolls back to HTTP. The deadline is stored,
not held in memory, so a restart mid-trial still honours it.

Every message that reaches a user is a fixed string from ``ERROR_MESSAGES``,
never exception text (CWE-209).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

import aiosqlite
from cryptography import x509
from cryptography.x509.oid import NameOID

from . import db, tz

log = logging.getLogger(__name__)

DEFAULT_CERTFILE = "/ssl/fullchain.pem"
DEFAULT_KEYFILE = "/ssl/privkey.pem"
TRIAL_SECONDS = 300
# How often the certificate files are checked for a renewal. Let's Encrypt
# renews ~30 days before expiry, so minutes of lag cost nothing.
WATCH_INTERVAL_SECONDS = 300
EXPIRY_WARNING_DAYS = 14

KEY_ENABLED = "https_enabled"
KEY_CERTFILE = "https_certfile"
KEY_KEYFILE = "https_keyfile"
KEY_TRIAL_UNTIL = "https_trial_until"
KEY_LAST_ERROR = "https_last_error"

ERROR_MESSAGES: dict[str, str] = {
    "path_invalid": "The certificate and key paths must be absolute paths inside the container.",
    "cert_missing": "The certificate file does not exist.",
    "key_missing": "The private key file does not exist.",
    "unreadable": "Plenum cannot read the certificate or key file.",
    "invalid_pair": (
        "The certificate or key is not a valid PEM file, or the key does not match the certificate."
    ),
    "trial_expired": (
        "HTTPS was turned off because it was not confirmed within 5 minutes. "
        "Plenum is serving HTTP again."
    ),
    "boot_failed": (
        "HTTPS was turned off at start-up because the certificate or key could not be "
        "loaded. Plenum is serving HTTP."
    ),
}


class CertError(Exception):
    """A certificate/key pair that cannot be used. ``kind`` keys ERROR_MESSAGES."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind

    @property
    def message(self) -> str:
        return ERROR_MESSAGES[self.kind]


def validate_paths(certfile: str, keyfile: str) -> None:
    for path in (certfile, keyfile):
        if not path or "\x00" in path or not os.path.isabs(path):
            raise CertError("path_invalid")


def load_context(certfile: str, keyfile: str) -> ssl.SSLContext:
    """Build a server SSLContext from a PEM pair, or raise CertError."""
    validate_paths(certfile, keyfile)
    if not os.path.isfile(certfile):
        raise CertError("cert_missing")
    if not os.path.isfile(keyfile):
        raise CertError("key_missing")
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    try:
        ctx.load_cert_chain(certfile, keyfile)
    except PermissionError as exc:
        raise CertError("unreadable") from exc
    except (ssl.SSLError, OSError, ValueError) as exc:
        raise CertError("invalid_pair") from exc
    return ctx


def describe_cert(certfile: str) -> dict | None:
    """Names and expiry of the first certificate in *certfile*, or None."""
    try:
        with open(certfile, "rb") as fh:
            cert = x509.load_pem_x509_certificate(fh.read())
    except (OSError, ValueError):
        return None
    cns = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    subject = str(cns[0].value) if cns else ""
    names: list[str] = []
    with contextlib.suppress(x509.ExtensionNotFound):
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        names = [str(n) for n in san.get_values_for_type(x509.DNSName)]
    not_after = cert.not_valid_after_utc
    return {
        "subject": subject,
        "names": names,
        "not_after": not_after.isoformat(),
        "expires_soon": not_after - tz.now_utc() < timedelta(days=EXPIRY_WARNING_DAYS),
    }


def _signature(certfile: str, keyfile: str) -> tuple | None:
    try:
        a, b = os.stat(certfile), os.stat(keyfile)
    except OSError:
        return None
    return (a.st_mtime_ns, a.st_size, b.st_mtime_ns, b.st_size)


# Called with the SSLContext the direct listeners should now use (None = HTTP).
ApplyFn = Callable[[ssl.SSLContext | None], Awaitable[None]]
LogFn = Callable[[str, str, dict | None], Awaitable[None]]


@dataclass
class _State:
    enabled: bool = False
    certfile: str = DEFAULT_CERTFILE
    keyfile: str = DEFAULT_KEYFILE
    trial_until: datetime | None = None
    last_error: str = ""


class TlsManager:
    """Owns the HTTPS setting, its trial deadline and certificate reloads."""

    def __init__(
        self,
        get_conn: Callable[[], Awaitable[aiosqlite.Connection]],
        log_event: LogFn,
        *,
        trial_seconds: float = TRIAL_SECONDS,
        watch_interval: float = WATCH_INTERVAL_SECONDS,
    ) -> None:
        self._get_conn = get_conn
        self._log_event = log_event
        self._trial_seconds = trial_seconds
        self._watch_interval = watch_interval
        self._state = _State()
        self._ctx: ssl.SSLContext | None = None
        self._signature: tuple | None = None
        self._apply: ApplyFn | None = None
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        # (web UI, MCP) host ports from the Supervisor, filled in by the API on
        # first use; they only change when the add-on restarts.
        self.host_ports: tuple[int | None, int | None] | None = None

    # -- persistence --------------------------------------------------------

    async def _load(self) -> None:
        conn = await self._get_conn()
        raw_until = await db.get_system_setting(conn, KEY_TRIAL_UNTIL, "")
        until: datetime | None = None
        if raw_until:
            try:
                until = datetime.fromisoformat(raw_until)
            except ValueError:
                until = None
        self._state = _State(
            enabled=await db.get_system_setting(conn, KEY_ENABLED, "0") == "1",
            certfile=await db.get_system_setting(conn, KEY_CERTFILE, "") or DEFAULT_CERTFILE,
            keyfile=await db.get_system_setting(conn, KEY_KEYFILE, "") or DEFAULT_KEYFILE,
            trial_until=until,
            last_error=await db.get_system_setting(conn, KEY_LAST_ERROR, ""),
        )

    async def _save(self) -> None:
        conn = await self._get_conn()
        s = self._state
        await db.set_system_setting(conn, KEY_ENABLED, "1" if s.enabled else "0")
        await db.set_system_setting(conn, KEY_CERTFILE, s.certfile)
        await db.set_system_setting(conn, KEY_KEYFILE, s.keyfile)
        await db.set_system_setting(
            conn, KEY_TRIAL_UNTIL, s.trial_until.isoformat() if s.trial_until else ""
        )
        await db.set_system_setting(conn, KEY_LAST_ERROR, s.last_error)

    # -- lifecycle ----------------------------------------------------------

    async def boot(self) -> ssl.SSLContext | None:
        """Resolve the stored state and return the context to start with.

        Rolls back an expired trial, and falls back to HTTP if the stored pair
        no longer loads. Called before the direct listeners exist.
        """
        await self._load()
        s = self._state
        if not s.enabled:
            return None
        if s.trial_until is not None and s.trial_until <= tz.now_utc():
            await self._turn_off("trial_expired")
            return None
        try:
            self._ctx = load_context(s.certfile, s.keyfile)
        except CertError as exc:
            log.warning("HTTPS certificate failed to load at start-up (%s)", exc.kind)
            await self._turn_off("boot_failed")
            return None
        self._signature = _signature(s.certfile, s.keyfile)
        return self._ctx

    def start(self, apply: ApplyFn) -> None:
        """Begin watching the trial deadline and the certificate files."""
        self._apply = apply
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        while True:
            timeout = self._watch_interval
            until = self._state.trial_until
            if until is not None:
                timeout = min(timeout, max(0.0, (until - tz.now_utc()).total_seconds()))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout)
            self._wake.clear()
            try:
                await self.tick()
            except Exception:
                log.exception("HTTPS watcher tick failed")

    async def tick(self) -> None:
        """Expire an unconfirmed trial; pick up a renewed certificate."""
        async with self._lock:
            s = self._state
            if not s.enabled:
                return
            if s.trial_until is not None and s.trial_until <= tz.now_utc():
                await self._turn_off("trial_expired")
                await self._push(None)
                await self._log_event(
                    "warning",
                    "HTTPS not confirmed within 5 minutes; rolled back to HTTP",
                    None,
                )
                return
            sig = _signature(s.certfile, s.keyfile)
            if sig is None or sig == self._signature or self._ctx is None:
                return
            try:
                load_context(s.certfile, s.keyfile)  # validate before touching the live one
                self._ctx.load_cert_chain(s.certfile, s.keyfile)
            except (CertError, ssl.SSLError, OSError):
                log.warning("Renewed HTTPS certificate did not load; keeping the current one")
                await self._log_event(
                    "warning",
                    "The certificate files changed but did not load; still using the previous certificate",
                    None,
                )
                self._signature = sig  # don't retry the same broken pair every tick
                return
            self._signature = sig
            await self._log_event("info", "Reloaded the renewed HTTPS certificate", None)

    async def _turn_off(self, error_kind: str) -> None:
        self._state.enabled = False
        self._state.trial_until = None
        self._state.last_error = error_kind
        self._ctx = None
        self._signature = None
        await self._save()

    async def _push(self, ctx: ssl.SSLContext | None) -> None:
        if self._apply is not None:
            await self._apply(ctx)

    # -- operations called by the API ---------------------------------------

    async def configure(self, enabled: bool, certfile: str, keyfile: str) -> None:
        """Save the paths and switch HTTPS on (with a trial) or off.

        Raises CertError without changing anything if *enabled* and the pair
        does not load.
        """
        async with self._lock:
            validate_paths(certfile, keyfile)
            s = self._state
            if not enabled:
                was_on = s.enabled
                s.certfile, s.keyfile = certfile, keyfile
                s.enabled = False
                s.trial_until = None
                s.last_error = ""
                self._ctx = None
                self._signature = None
                await self._save()
                if was_on:
                    await self._push(None)
                return
            unchanged = (
                s.enabled
                and s.trial_until is None
                and (certfile, keyfile) == (s.certfile, s.keyfile)
            )
            if unchanged:
                return
            ctx = load_context(certfile, keyfile)
            s.certfile, s.keyfile = certfile, keyfile
            s.enabled = True
            s.trial_until = tz.now_utc() + timedelta(seconds=self._trial_seconds)
            s.last_error = ""
            self._ctx = ctx
            self._signature = _signature(certfile, keyfile)
            await self._save()
            await self._push(ctx)
            self._wake.set()

    async def confirm(self) -> bool:
        """End the trial and keep HTTPS. False if no trial is running."""
        async with self._lock:
            if not self._state.enabled or self._state.trial_until is None:
                return False
            self._state.trial_until = None
            await self._save()
            self._wake.set()
            return True

    @property
    def serving_https(self) -> bool:
        return self._ctx is not None

    def status(self) -> dict:
        s = self._state
        return {
            "enabled": s.enabled,
            "serving_https": self.serving_https,
            "certfile": s.certfile,
            "keyfile": s.keyfile,
            "default_certfile": DEFAULT_CERTFILE,
            "default_keyfile": DEFAULT_KEYFILE,
            "trial_until": s.trial_until.isoformat() if s.trial_until else None,
            "trial_seconds": int(self._trial_seconds),
            "last_error": ERROR_MESSAGES.get(s.last_error) if s.last_error else None,
            # Described even while HTTP is served, so the card can show that
            # the saved path really reaches a certificate (that the /ssl mount
            # works) before anyone turns HTTPS on.
            "certificate": describe_cert(s.certfile),
        }


def host_ports(
    addon_info: dict | None, web_port: int, mcp_port: int
) -> tuple[int | None, int | None]:
    """Host ports the Supervisor publishes the web UI and MCP ports on.

    ``addon_info`` is the ``data`` of ``GET /addons/self/info``; its
    ``network`` maps ``"8099/tcp"`` to a host port, or to null when the port is
    not published. None for both when there is no Supervisor.
    """
    network = (addon_info or {}).get("network") or {}

    def _port(container_port: int) -> int | None:
        value = network.get(f"{container_port}/tcp")
        return value if isinstance(value, int) else None

    return _port(web_port), _port(mcp_port)
