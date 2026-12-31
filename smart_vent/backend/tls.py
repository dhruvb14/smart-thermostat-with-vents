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
import stat
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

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
# Largest certificate or key file Plenum will read. A Let's Encrypt fullchain is
# about 5 KB; the cap only stops a mistyped path (a log, a device) being read.
MAX_PEM_BYTES = 1024 * 1024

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
    "switch_failed": (
        "Plenum could not switch the web UI and MCP ports, so it turned HTTPS off and went "
        "back to HTTP. If the web UI port does not answer, restart the add-on; the Home "
        "Assistant sidebar keeps working."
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


def _regular_size(path: str) -> int | None:
    """Size of *path* if it is a regular file (symlinks followed), else None."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_size if stat.S_ISREG(st.st_mode) else None


def load_context(certfile: str, keyfile: str) -> ssl.SSLContext:
    """Build a server SSLContext from a PEM pair, or raise CertError."""
    validate_paths(certfile, keyfile)
    cert_size, key_size = _regular_size(certfile), _regular_size(keyfile)
    if cert_size is None:
        raise CertError("cert_missing")
    if key_size is None:
        raise CertError("key_missing")
    if max(cert_size, key_size) > MAX_PEM_BYTES:
        raise CertError("invalid_pair")
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    try:
        ctx.load_cert_chain(certfile, keyfile)
    except PermissionError as exc:
        raise CertError("unreadable") from exc
    except (ssl.SSLError, OSError, ValueError) as exc:
        raise CertError("invalid_pair") from exc
    return ctx


def _read_pem(path: str) -> bytes | None:
    """Read *path* if it is a regular file of at most MAX_PEM_BYTES, else None.

    The path comes from the operator and is read on every status poll, so it is
    opened non-blocking and checked through the open descriptor: a FIFO, a
    device such as /dev/zero, or a huge file is refused without being read.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_PEM_BYTES:
            return None
        with open(fd, "rb", closefd=False) as fh:
            data = fh.read(MAX_PEM_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    # The file may have grown since fstat; never hand back more than the cap.
    return data if len(data) <= MAX_PEM_BYTES else None


def describe_cert(certfile: str) -> dict | None:
    """Names and expiry of the first certificate in *certfile*, or None."""
    data = _read_pem(certfile)
    if data is None:
        return None
    try:
        cert = x509.load_pem_x509_certificate(data)
    except ValueError:
        return None
    cns = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    subject = str(cns[0].value) if cns else ""
    names: list[str] = []
    with contextlib.suppress(x509.ExtensionNotFound):
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        names = [str(n) for n in san.get_values_for_type(x509.DNSName)]
        # A LAN or self-signed certificate is often issued for an IP address.
        names += [str(ip) for ip in san.get_values_for_type(x509.IPAddress)]
    not_after = cert.not_valid_after_utc
    left = not_after - tz.now_utc()
    return {
        "subject": subject,
        "names": names,
        "not_after": not_after.isoformat(),
        "expired": left <= timedelta(0),
        "expires_soon": timedelta(0) < left < timedelta(days=EXPIRY_WARNING_DAYS),
    }


def _signature(certfile: str, keyfile: str) -> tuple | None:
    """What the renewal watcher compares to notice that the files changed.

    The inode catches a file replaced by rename, and ctime and mode catch a
    permission fix (chmod/chown), which leaves mtime and size alone: a renewal
    that first failed as unreadable is retried once it becomes readable.
    """
    try:
        a, b = os.stat(certfile), os.stat(keyfile)
    except OSError:
        return None
    return tuple(
        (st.st_ino, st.st_mode, st.st_mtime_ns, st.st_ctime_ns, st.st_size) for st in (a, b)
    )


def _parse_deadline(raw: str) -> datetime:
    """The stored trial deadline as an aware UTC time.

    Plenum writes aware UTC times; a naive one is read as UTC. Anything else
    cannot be trusted, and since the deadline is a safety guard it fails safe:
    the trial counts as already over, so HTTPS rolls back to HTTP.
    """
    try:
        until = datetime.fromisoformat(raw)
    except ValueError:
        log.warning("Stored HTTPS trial deadline is not a valid time; ending the trial")
        return datetime.fromtimestamp(0, UTC)
    return until.replace(tzinfo=UTC) if until.tzinfo is None else until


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
        # The context the listeners are serving now. ``_ctx`` is what they
        # should serve; the two differ only until the watcher switches them.
        self._served: ssl.SSLContext | None = None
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
        self._state = _State(
            enabled=await db.get_system_setting(conn, KEY_ENABLED, "0") == "1",
            certfile=await db.get_system_setting(conn, KEY_CERTFILE, "") or DEFAULT_CERTFILE,
            keyfile=await db.get_system_setting(conn, KEY_KEYFILE, "") or DEFAULT_KEYFILE,
            trial_until=_parse_deadline(raw_until) if raw_until else None,
            last_error=await db.get_system_setting(conn, KEY_LAST_ERROR, ""),
        )

    async def _save(self, s: _State) -> None:
        """Write *s* to the database in one transaction."""
        conn = await self._get_conn()
        await db.set_system_settings(
            conn,
            {
                KEY_ENABLED: "1" if s.enabled else "0",
                KEY_CERTFILE: s.certfile,
                KEY_KEYFILE: s.keyfile,
                KEY_TRIAL_UNTIL: s.trial_until.isoformat() if s.trial_until else "",
                KEY_LAST_ERROR: s.last_error,
            },
        )

    # -- lifecycle ----------------------------------------------------------

    async def boot(self) -> ssl.SSLContext | None:
        """Resolve the stored state and return the context to start with.

        Rolls back an expired trial, and falls back to HTTP if the stored pair
        no longer loads. Called before any port is listening, so no request can
        see the state before it is loaded.
        """
        await self._load()
        s = self._state
        if not s.enabled:
            return None
        if s.trial_until is not None and s.trial_until <= tz.now_utc():
            log.warning("HTTPS trial ended while Plenum was stopped; starting on HTTP")
            await self._turn_off("trial_expired")
            await self._log_event(
                "warning",
                "HTTPS not confirmed within 5 minutes; rolled back to HTTP at start-up",
                None,
            )
            return None
        try:
            self._ctx = load_context(s.certfile, s.keyfile)
        except CertError as exc:
            log.warning("HTTPS certificate failed to load at start-up (%s)", exc.kind)
            await self._turn_off("boot_failed")
            await self._log_event(
                "warning",
                "HTTPS certificate did not load at start-up; serving HTTP",
                {"reason": exc.kind},
            )
            return None
        self._signature = _signature(s.certfile, s.keyfile)
        return self._ctx

    def start(self, apply: ApplyFn, serving: ssl.SSLContext | None) -> None:
        """Begin watching the trial deadline and the certificate files.

        *serving* is the context the listeners were started with. If a request
        changed the setting in between, the first tick switches to it.
        """
        self._apply = apply
        self._served = serving
        if self._ctx is not serving:
            self._wake.set()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            # Let a switch in progress finish first: cancelling it half way
            # would leave the listeners half stopped.
            async with self._lock:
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
        """Expire an unconfirmed trial, pick up a renewed certificate, and make
        the listeners serve what the setting says."""
        async with self._lock:
            s = self._state
            if s.enabled and s.trial_until is not None and s.trial_until <= tz.now_utc():
                await self._turn_off("trial_expired")
                await self._log_event(
                    "warning",
                    "HTTPS not confirmed within 5 minutes; rolled back to HTTP",
                    None,
                )
            elif s.enabled:
                await self._reload_if_renewed()
            await self._switch()

    async def _reload_if_renewed(self) -> None:
        s = self._state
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

    async def _switch(self) -> None:
        """Restart the listeners on the protocol the setting asks for.

        Runs only in the watcher task, never inside the request that changed
        the setting: the MCP server cannot be stopped from inside a tool call
        it is still serving, so the request answers first and this follows.
        If the switch fails, HTTPS is turned off and HTTP is tried, so the
        stored setting never claims a protocol the ports are not serving.
        """
        target = self._ctx
        if self._apply is None or target is self._served:
            return
        try:
            await self._apply(target)
        except Exception:
            log.exception(
                "Failed to switch the web UI and MCP ports to %s",
                "HTTPS" if target is not None else "HTTP",
            )
        else:
            self._served = target
            return
        await self._turn_off("switch_failed")
        try:
            await self._apply(None)
        except Exception:
            log.exception("Failed to restart the web UI and MCP ports over HTTP")
        self._served = None
        await self._log_event(
            "warning", "Could not switch the web UI and MCP ports; HTTPS is off", None
        )

    async def _turn_off(self, error_kind: str) -> None:
        new = replace(self._state, enabled=False, trial_until=None, last_error=error_kind)
        await self._save(new)
        self._state = new
        self._ctx = None
        self._signature = None

    # -- operations called by the API ---------------------------------------

    async def configure(self, enabled: bool, certfile: str, keyfile: str) -> None:
        """Save the paths and switch HTTPS on (with a trial) or off.

        Raises CertError without changing anything if *enabled* and the pair
        does not load. The listeners switch a moment later, in the watcher
        task (see ``_switch``); the state returned by ``status`` already shows
        the new protocol.
        """
        async with self._lock:
            validate_paths(certfile, keyfile)
            s = self._state
            if not enabled:
                new = _State(enabled=False, certfile=certfile, keyfile=keyfile)
                ctx: ssl.SSLContext | None = None
                sig = None
            else:
                unchanged = (
                    s.enabled
                    and s.trial_until is None
                    and (certfile, keyfile) == (s.certfile, s.keyfile)
                )
                if unchanged:
                    return
                ctx = load_context(certfile, keyfile)
                sig = _signature(certfile, keyfile)
                new = _State(
                    enabled=True,
                    certfile=certfile,
                    keyfile=keyfile,
                    trial_until=tz.now_utc() + timedelta(seconds=self._trial_seconds),
                )
            await self._save(new)
            self._state, self._ctx, self._signature = new, ctx, sig
            self._wake.set()

    async def confirm(self) -> bool:
        """End the trial and keep HTTPS. False if no trial is running."""
        async with self._lock:
            if not self._state.enabled or self._state.trial_until is None:
                return False
            new = replace(self._state, trial_until=None)
            await self._save(new)
            self._state = new
            self._wake.set()
            return True

    @property
    def serving_https(self) -> bool:
        """HTTPS is what the ports serve, or will within a moment of a change."""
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
