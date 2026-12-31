# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTPS setting, trial deadline and certificate reloads (Issue #817)."""

from __future__ import annotations

import asyncio
import io
import os
import ssl
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import aiosqlite
import pytest
import pytest_asyncio

from backend import db, tls, tz

from .tls_certs import write_pair


@pytest_asyncio.fixture
async def conn():
    c = await aiosqlite.connect(":memory:")
    c.row_factory = aiosqlite.Row
    await db.init_db(c)
    try:
        yield c
    finally:
        await c.close()


def _manager(conn, **kwargs) -> tuple[tls.TlsManager, AsyncMock, AsyncMock]:
    async def get_conn():
        return conn

    log_event = AsyncMock()
    apply = AsyncMock()
    manager = tls.TlsManager(get_conn, log_event, **kwargs)
    manager._apply = apply
    return manager, log_event, apply


async def _settings(conn) -> dict[str, str]:
    keys = (
        tls.KEY_ENABLED,
        tls.KEY_CERTFILE,
        tls.KEY_KEYFILE,
        tls.KEY_TRIAL_UNTIL,
        tls.KEY_LAST_ERROR,
    )
    return {k: await db.get_system_setting(conn, k, "<unset>") for k in keys}


# ---------------------------------------------------------------------------
# load_context / describe_cert / host_ports
# ---------------------------------------------------------------------------


class TestLoadContext:
    def test_valid_pair_gives_a_server_context(self, tmp_path: Path) -> None:
        cert, key = write_pair(tmp_path)
        ctx = tls.load_context(cert, key)
        assert isinstance(ctx, ssl.SSLContext)

    @pytest.mark.parametrize(
        ("cert", "key"),
        [("", "/ssl/privkey.pem"), ("relative.pem", "/ssl/privkey.pem"), ("/a\x00b", "/k")],
    )
    def test_paths_must_be_absolute(self, cert: str, key: str) -> None:
        with pytest.raises(tls.CertError) as err:
            tls.load_context(cert, key)
        assert err.value.kind == "path_invalid"

    def test_missing_cert(self, tmp_path: Path) -> None:
        _, key = write_pair(tmp_path)
        with pytest.raises(tls.CertError) as err:
            tls.load_context(str(tmp_path / "nope.pem"), key)
        assert err.value.kind == "cert_missing"

    def test_missing_key(self, tmp_path: Path) -> None:
        cert, _ = write_pair(tmp_path)
        with pytest.raises(tls.CertError) as err:
            tls.load_context(cert, str(tmp_path / "nope.pem"))
        assert err.value.kind == "key_missing"

    def test_not_pem(self, tmp_path: Path) -> None:
        cert, key = write_pair(tmp_path)
        Path(cert).write_text("not a certificate")
        with pytest.raises(tls.CertError) as err:
            tls.load_context(cert, key)
        assert err.value.kind == "invalid_pair"

    def test_key_from_another_pair(self, tmp_path: Path) -> None:
        cert, _ = write_pair(tmp_path)
        _, other_key = write_pair(tmp_path, prefix="other-")
        with pytest.raises(tls.CertError) as err:
            tls.load_context(cert, other_key)
        assert err.value.kind == "invalid_pair"

    def test_unreadable(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        # Tests may run as root, where chmod 000 does not stop a read.
        cert, key = write_pair(tmp_path)

        def _denied(self, *a, **k):
            raise PermissionError(13, "denied")

        monkeypatch.setattr(ssl.SSLContext, "load_cert_chain", _denied)
        with pytest.raises(tls.CertError) as err:
            tls.load_context(cert, key)
        assert err.value.kind == "unreadable"

    def test_a_directory_is_not_a_certificate(self, tmp_path: Path) -> None:
        _, key = write_pair(tmp_path)
        with pytest.raises(tls.CertError) as err:
            tls.load_context(str(tmp_path), key)
        assert err.value.kind == "cert_missing"

    def test_an_oversized_file_is_refused_unread(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cert, key = write_pair(tmp_path)
        monkeypatch.setattr(tls, "MAX_PEM_BYTES", 16)
        with pytest.raises(tls.CertError) as err:
            tls.load_context(cert, key)
        assert err.value.kind == "invalid_pair"

    def test_every_kind_has_a_fixed_message(self) -> None:
        for kind, message in tls.ERROR_MESSAGES.items():
            assert tls.CertError(kind).message == message


class TestDescribeCert:
    def test_names_and_expiry(self, tmp_path: Path) -> None:
        cert, _ = write_pair(tmp_path, days=90)
        info = tls.describe_cert(cert)
        assert info is not None
        assert info["subject"] == "plenum.example.test"
        assert info["names"] == ["plenum.example.test", "*.example.test"]
        assert info["expired"] is False
        assert info["expires_soon"] is False

    def test_ip_addresses_are_names_too(self, tmp_path: Path) -> None:
        cert, _ = write_pair(tmp_path, cn="", names=("plenum.lan",), ips=("192.168.1.20", "::1"))
        info = tls.describe_cert(cert)
        assert info is not None
        assert info["names"] == ["plenum.lan", "192.168.1.20", "::1"]

    def test_already_expired_is_not_expiring_soon(self, tmp_path: Path) -> None:
        cert, _ = write_pair(tmp_path, days=-2)
        info = tls.describe_cert(cert)
        assert info is not None
        assert info["expired"] is True
        assert info["expires_soon"] is False

    def test_expiring_soon_and_no_names(self, tmp_path: Path) -> None:
        cert, _ = write_pair(tmp_path, cn="", names=(), days=5)
        info = tls.describe_cert(cert)
        assert info is not None
        assert info["subject"] == ""
        assert info["names"] == []
        assert info["expired"] is False
        assert info["expires_soon"] is True

    def test_unparseable_or_missing(self, tmp_path: Path) -> None:
        bad = tmp_path / "bad.pem"
        bad.write_text("junk")
        assert tls.describe_cert(str(bad)) is None
        assert tls.describe_cert(str(tmp_path / "missing.pem")) is None

    def test_only_regular_files_are_read(self, tmp_path: Path) -> None:
        # A FIFO would block a plain open() and /dev/zero would never end; both
        # are refused without reading a byte.
        fifo = tmp_path / "pipe.pem"
        os.mkfifo(fifo)
        assert tls.describe_cert(str(fifo)) is None
        assert tls.describe_cert("/dev/zero") is None
        assert tls.describe_cert(str(tmp_path)) is None

    def test_oversized_files_are_not_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cert, _ = write_pair(tmp_path)
        monkeypatch.setattr(tls, "MAX_PEM_BYTES", 16)
        assert tls.describe_cert(cert) is None

    def test_a_file_that_grows_while_read_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cert, _ = write_pair(tmp_path)
        size = os.path.getsize(cert)
        monkeypatch.setattr(tls, "MAX_PEM_BYTES", size)
        # Shadow open() inside tls only: the file has grown past the cap by
        # the time it is read.
        monkeypatch.setattr(
            tls, "open", lambda *a, **k: io.BytesIO(b"x" * (size + 1)), raising=False
        )
        assert tls.describe_cert(cert) is None

    def test_a_read_error_is_none(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        cert, _ = write_pair(tmp_path)

        def _broken(*a, **k):
            raise OSError(5, "I/O error")

        # Shadow open() inside tls only.
        monkeypatch.setattr(tls, "open", _broken, raising=False)
        assert tls.describe_cert(cert) is None


class TestSignature:
    def test_a_permission_fix_changes_it(self, tmp_path: Path) -> None:
        cert, key = write_pair(tmp_path)
        before = tls._signature(cert, key)
        os.chmod(key, stat.S_IRUSR)
        assert tls._signature(cert, key) != before

    def test_missing_files(self, tmp_path: Path) -> None:
        cert, _ = write_pair(tmp_path)
        assert tls._signature(cert, str(tmp_path / "gone.pem")) is None


class TestHostPorts:
    def test_published_and_unpublished(self) -> None:
        info = {"network": {"8099/tcp": 8443, "9099/tcp": None}}
        assert tls.host_ports(info, 8099, 9099) == (8443, None)

    def test_no_supervisor(self) -> None:
        assert tls.host_ports(None, 8099, 9099) == (None, None)
        assert tls.host_ports({"network": None}, 8099, 9099) == (None, None)


# ---------------------------------------------------------------------------
# TlsManager
# ---------------------------------------------------------------------------


class TestBoot:
    async def test_defaults_when_nothing_is_stored(self, conn) -> None:
        manager, _, _ = _manager(conn)
        assert await manager.boot() is None
        status = manager.status()
        assert status["enabled"] is False
        assert status["serving_https"] is False
        assert status["certfile"] == "/ssl/fullchain.pem"
        assert status["keyfile"] == "/ssl/privkey.pem"
        assert status["trial_until"] is None
        assert status["last_error"] is None
        assert status["certificate"] is None

    async def test_confirmed_https_starts_on_https(self, conn, tmp_path: Path) -> None:
        cert, key = write_pair(tmp_path)
        await db.set_system_setting(conn, tls.KEY_ENABLED, "1")
        await db.set_system_setting(conn, tls.KEY_CERTFILE, cert)
        await db.set_system_setting(conn, tls.KEY_KEYFILE, key)
        manager, _, _ = _manager(conn)
        assert isinstance(await manager.boot(), ssl.SSLContext)
        status = manager.status()
        assert status["serving_https"] is True
        assert status["certificate"]["subject"] == "plenum.example.test"

    async def test_restart_mid_trial_keeps_the_stored_deadline(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        until = tz.now_utc() + timedelta(minutes=3)
        await db.set_system_setting(conn, tls.KEY_ENABLED, "1")
        await db.set_system_setting(conn, tls.KEY_CERTFILE, cert)
        await db.set_system_setting(conn, tls.KEY_KEYFILE, key)
        await db.set_system_setting(conn, tls.KEY_TRIAL_UNTIL, until.isoformat())
        manager, _, _ = _manager(conn)
        assert await manager.boot() is not None
        assert manager.status()["trial_until"] == until.isoformat()

    async def test_restart_after_the_deadline_rolls_back(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        await db.set_system_setting(conn, tls.KEY_ENABLED, "1")
        await db.set_system_setting(conn, tls.KEY_CERTFILE, cert)
        await db.set_system_setting(conn, tls.KEY_KEYFILE, key)
        await db.set_system_setting(
            conn, tls.KEY_TRIAL_UNTIL, (tz.now_utc() - timedelta(seconds=1)).isoformat()
        )
        manager, log_event, _ = _manager(conn)
        assert await manager.boot() is None
        stored = await _settings(conn)
        assert stored[tls.KEY_ENABLED] == "0"
        assert stored[tls.KEY_TRIAL_UNTIL] == ""
        assert stored[tls.KEY_LAST_ERROR] == "trial_expired"
        assert stored[tls.KEY_CERTFILE] == cert  # paths survive the rollback
        assert manager.status()["last_error"] == tls.ERROR_MESSAGES["trial_expired"]
        log_event.assert_awaited_once()
        assert log_event.await_args_list[0].args[0] == "warning"

    async def test_a_broken_cert_at_boot_falls_back_to_http(self, conn, tmp_path) -> None:
        await db.set_system_setting(conn, tls.KEY_ENABLED, "1")
        await db.set_system_setting(conn, tls.KEY_CERTFILE, str(tmp_path / "gone.pem"))
        await db.set_system_setting(conn, tls.KEY_KEYFILE, str(tmp_path / "gone-key.pem"))
        manager, log_event, _ = _manager(conn)
        assert await manager.boot() is None
        assert (await _settings(conn))[tls.KEY_LAST_ERROR] == "boot_failed"
        assert manager.status()["enabled"] is False
        log_event.assert_awaited_once()
        level, _message, details = log_event.await_args_list[0].args
        assert level == "warning"
        assert details == {"reason": "cert_missing"}

    async def test_a_garbled_deadline_rolls_back(self, conn, tmp_path) -> None:
        # The deadline is a safety guard: one that cannot be read must not
        # turn into a trial that never ends.
        cert, key = write_pair(tmp_path)
        await db.set_system_setting(conn, tls.KEY_ENABLED, "1")
        await db.set_system_setting(conn, tls.KEY_CERTFILE, cert)
        await db.set_system_setting(conn, tls.KEY_KEYFILE, key)
        await db.set_system_setting(conn, tls.KEY_TRIAL_UNTIL, "not a time")
        manager, _, _ = _manager(conn)
        assert await manager.boot() is None
        assert (await _settings(conn))[tls.KEY_LAST_ERROR] == "trial_expired"

    async def test_a_naive_deadline_is_read_as_utc(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        until = datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=3)
        await db.set_system_setting(conn, tls.KEY_ENABLED, "1")
        await db.set_system_setting(conn, tls.KEY_CERTFILE, cert)
        await db.set_system_setting(conn, tls.KEY_KEYFILE, key)
        await db.set_system_setting(conn, tls.KEY_TRIAL_UNTIL, until.isoformat())
        manager, _, _ = _manager(conn)
        assert await manager.boot() is not None
        assert manager.status()["trial_until"] == until.replace(tzinfo=UTC).isoformat()

    async def test_a_naive_deadline_in_the_past_rolls_back(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        until = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)
        await db.set_system_setting(conn, tls.KEY_ENABLED, "1")
        await db.set_system_setting(conn, tls.KEY_CERTFILE, cert)
        await db.set_system_setting(conn, tls.KEY_KEYFILE, key)
        await db.set_system_setting(conn, tls.KEY_TRIAL_UNTIL, until.isoformat())
        manager, _, _ = _manager(conn)
        assert await manager.boot() is None


class TestConfigure:
    async def test_turning_on_starts_a_trial_and_applies_tls(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        manager, _, apply = _manager(conn)
        await manager.boot()
        before = tz.now_utc()
        await manager.configure(True, cert, key)
        # The request that changed the setting answers before the ports
        # switch; the watcher does the switch on its next tick.
        apply.assert_not_awaited()
        assert manager.serving_https is True
        await manager.tick()
        apply.assert_awaited_once()
        assert isinstance(apply.await_args_list[-1].args[0], ssl.SSLContext)
        stored = await _settings(conn)
        assert stored[tls.KEY_ENABLED] == "1"
        until = manager._state.trial_until
        assert until is not None
        assert timedelta(seconds=299) <= until - before <= timedelta(seconds=301)
        assert stored[tls.KEY_TRIAL_UNTIL] == until.isoformat()
        assert manager.status()["trial_seconds"] == 300

    async def test_a_bad_pair_is_refused_and_nothing_changes(self, conn, tmp_path) -> None:
        manager, _, apply = _manager(conn)
        await manager.boot()
        with pytest.raises(tls.CertError) as err:
            await manager.configure(True, str(tmp_path / "x.pem"), str(tmp_path / "y.pem"))
        assert err.value.kind == "cert_missing"
        apply.assert_not_awaited()
        assert (await _settings(conn))[tls.KEY_ENABLED] == "<unset>"

    async def test_bad_paths_are_refused_even_when_turning_off(self, conn) -> None:
        manager, _, _ = _manager(conn)
        await manager.boot()
        with pytest.raises(tls.CertError):
            await manager.configure(False, "relative.pem", "/k.pem")

    async def test_resubmitting_a_confirmed_setting_is_a_no_op(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        manager, _, apply = _manager(conn)
        await manager.boot()
        await manager.configure(True, cert, key)
        await manager.tick()
        assert await manager.confirm() is True
        apply.reset_mock()
        await manager.configure(True, cert, key)
        await manager.tick()
        apply.assert_not_awaited()
        assert manager.status()["trial_until"] is None

    async def test_new_paths_while_on_start_a_new_trial(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        cert2, key2 = write_pair(tmp_path, prefix="new-")
        manager, _, apply = _manager(conn)
        await manager.boot()
        await manager.configure(True, cert, key)
        await manager.tick()
        await manager.confirm()
        await manager.configure(True, cert2, key2)
        await manager.tick()
        assert apply.await_count == 2
        assert manager.status()["trial_until"] is not None
        assert manager.status()["certfile"] == cert2

    async def test_turning_off_is_immediate(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        manager, _, apply = _manager(conn)
        await manager.boot()
        await manager.configure(True, cert, key)
        await manager.tick()
        apply.reset_mock()
        await manager.configure(False, cert, key)
        await manager.tick()
        apply.assert_awaited_once_with(None)
        stored = await _settings(conn)
        assert stored[tls.KEY_ENABLED] == "0"
        assert stored[tls.KEY_TRIAL_UNTIL] == ""
        assert manager.serving_https is False

    async def test_the_saved_cert_is_described_while_off(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        manager, _, _ = _manager(conn)
        await manager.boot()
        await manager.configure(False, cert, key)
        status = manager.status()
        assert status["serving_https"] is False
        assert status["certificate"]["subject"] == "plenum.example.test"

    async def test_saving_paths_while_off_does_not_restart(self, conn, tmp_path) -> None:
        manager, _, apply = _manager(conn)
        await manager.boot()
        await manager.configure(False, "/share/certs/a.pem", "/share/certs/b.pem")
        await manager.tick()
        apply.assert_not_awaited()
        stored = await _settings(conn)
        assert stored[tls.KEY_CERTFILE] == "/share/certs/a.pem"
        assert stored[tls.KEY_KEYFILE] == "/share/certs/b.pem"

    async def test_turning_on_clears_a_previous_error(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        await db.set_system_setting(conn, tls.KEY_LAST_ERROR, "trial_expired")
        manager, _, _ = _manager(conn)
        await manager.boot()
        assert manager.status()["last_error"] is not None
        await manager.configure(True, cert, key)
        assert manager.status()["last_error"] is None

    async def test_a_failed_save_changes_nothing(
        self, conn, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cert, key = write_pair(tmp_path)
        manager, _, apply = _manager(conn)
        await manager.boot()

        async def _broken(*a, **k):
            raise aiosqlite.OperationalError("disk I/O error")

        monkeypatch.setattr(tls.db, "set_system_settings", _broken)
        with pytest.raises(aiosqlite.OperationalError):
            await manager.configure(True, cert, key)
        assert manager.status()["enabled"] is False
        assert manager.serving_https is False
        await manager.tick()
        apply.assert_not_awaited()

    async def test_all_keys_are_written_in_one_transaction(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        manager, _, _ = _manager(conn)
        await manager.boot()
        await manager.configure(True, cert, key)
        stored = await _settings(conn)
        assert stored[tls.KEY_CERTFILE] == cert
        assert stored[tls.KEY_KEYFILE] == key
        assert stored[tls.KEY_LAST_ERROR] == ""


class TestConfirm:
    async def test_no_trial_running(self, conn, tmp_path) -> None:
        manager, _, _ = _manager(conn)
        await manager.boot()
        assert await manager.confirm() is False

    async def test_confirm_clears_the_stored_deadline(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        manager, _, _ = _manager(conn)
        await manager.boot()
        await manager.configure(True, cert, key)
        assert await manager.confirm() is True
        assert (await _settings(conn))[tls.KEY_TRIAL_UNTIL] == ""
        assert await manager.confirm() is False


class TestTick:
    async def test_off_does_nothing(self, conn) -> None:
        manager, log_event, apply = _manager(conn)
        await manager.boot()
        await manager.tick()
        apply.assert_not_awaited()
        log_event.assert_not_awaited()

    async def test_unconfirmed_trial_rolls_back(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        manager, log_event, apply = _manager(conn, trial_seconds=0)
        await manager.boot()
        await manager.configure(True, cert, key)
        manager._served = manager._ctx  # as if the ports had switched
        await manager.tick()
        apply.assert_awaited_once_with(None)
        assert log_event.await_args_list[-1].args[0] == "warning"
        stored = await _settings(conn)
        assert stored[tls.KEY_ENABLED] == "0"
        assert stored[tls.KEY_LAST_ERROR] == "trial_expired"

    async def test_trial_not_yet_due_keeps_https(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        manager, _, apply = _manager(conn)
        await manager.boot()
        await manager.configure(True, cert, key)
        await manager.tick()
        apply.reset_mock()
        await manager.tick()
        apply.assert_not_awaited()
        assert manager.serving_https is True

    async def test_renewed_files_are_loaded_into_the_live_context(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        manager, log_event, apply = _manager(conn)
        await manager.boot()
        await manager.configure(True, cert, key)
        await manager.tick()
        await manager.confirm()
        live = manager._ctx
        write_pair(tmp_path, cn="renewed.example.test")
        os.utime(cert, ns=(1, 1))  # make sure the signature changes
        await manager.tick()
        assert manager._ctx is live  # same object, new chain
        assert log_event.await_args_list[-1].args[0] == "info"
        apply.assert_awaited_once()  # only the original turn-on
        assert manager.status()["certificate"]["subject"] == "renewed.example.test"

    async def test_a_broken_renewal_keeps_the_old_cert(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        manager, log_event, _ = _manager(conn)
        await manager.boot()
        await manager.configure(True, cert, key)
        await manager.confirm()
        Path(cert).write_text("half-written")
        await manager.tick()
        assert log_event.await_args_list[-1].args[0] == "warning"
        assert manager.serving_https is True
        log_event.reset_mock()
        await manager.tick()  # same broken files: no repeat warning
        log_event.assert_not_awaited()

    async def test_a_renewal_that_becomes_readable_is_retried(
        self, conn, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cert, key = write_pair(tmp_path)
        manager, log_event, _ = _manager(conn)
        await manager.boot()
        await manager.configure(True, cert, key)
        await manager.tick()
        await manager.confirm()
        write_pair(tmp_path, cn="renewed.example.test")
        real = tls.load_context

        def _denied(certfile, keyfile):
            raise tls.CertError("unreadable")

        monkeypatch.setattr(tls, "load_context", _denied)
        await manager.tick()
        assert log_event.await_args_list[-1].args[0] == "warning"
        # The operator fixes the permissions: mtime and size stay put.
        monkeypatch.setattr(tls, "load_context", real)
        os.chmod(key, stat.S_IRUSR | stat.S_IWUSR)
        await manager.tick()
        assert log_event.await_args_list[-1].args[:2] == (
            "info",
            "Reloaded the renewed HTTPS certificate",
        )

    async def test_files_vanishing_is_ignored(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        manager, log_event, _ = _manager(conn)
        await manager.boot()
        await manager.configure(True, cert, key)
        await manager.confirm()
        os.unlink(cert)
        await manager.tick()
        log_event.assert_not_awaited()
        assert manager.serving_https is True


class TestWatcherLoop:
    async def test_the_loop_rolls_back_an_expired_trial(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        manager, _, _ = _manager(conn, trial_seconds=0.05, watch_interval=10)
        await manager.boot()
        apply = AsyncMock()
        manager.start(apply, None)
        try:
            await manager.configure(True, cert, key)
            for _ in range(100):
                if not manager.serving_https:
                    break
                await asyncio.sleep(0.02)
            assert manager.serving_https is False
            assert apply.await_args_list[-1].args == (None,)
        finally:
            await manager.stop()
        await manager.stop()  # idempotent

    async def test_a_failing_tick_does_not_kill_the_loop(self, conn, monkeypatch) -> None:
        manager, _, _ = _manager(conn, watch_interval=0.01)
        await manager.boot()
        calls = 0

        async def _boom():
            nonlocal calls
            calls += 1
            raise RuntimeError("boom")

        monkeypatch.setattr(manager, "tick", _boom)
        manager.start(AsyncMock(), None)
        try:
            for _ in range(100):
                if calls >= 2:
                    break
                await asyncio.sleep(0.01)
            assert calls >= 2
        finally:
            await manager.stop()

    async def test_switch_without_listeners_is_a_no_op(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)

        async def get_conn():
            return conn

        manager = tls.TlsManager(get_conn, AsyncMock())
        await manager.boot()
        await manager.configure(True, cert, key)
        await manager.tick()
        assert manager._served is None

    async def test_a_change_before_start_is_switched_on_the_first_tick(
        self, conn, tmp_path
    ) -> None:
        cert, key = write_pair(tmp_path)
        manager, _, _ = _manager(conn, watch_interval=10)
        manager._apply = None
        await manager.boot()
        await manager.configure(True, cert, key)  # a request before start()
        apply = AsyncMock()
        manager.start(apply, None)
        try:
            for _ in range(100):
                if apply.await_count:
                    break
                await asyncio.sleep(0.01)
            assert isinstance(apply.await_args_list[0].args[0], ssl.SSLContext)
        finally:
            await manager.stop()


class TestSwitchFailure:
    async def test_a_failed_switch_turns_https_off_and_serves_http(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        manager, log_event, apply = _manager(conn)
        apply.side_effect = [OSError(98, "Address in use"), None]
        await manager.boot()
        await manager.configure(True, cert, key)
        await manager.tick()
        assert [c.args[0] for c in apply.await_args_list][1] is None
        assert manager.serving_https is False
        assert manager._served is None
        status = manager.status()
        assert status["enabled"] is False
        assert status["trial_until"] is None
        assert status["last_error"] == tls.ERROR_MESSAGES["switch_failed"]
        assert (await _settings(conn))[tls.KEY_ENABLED] == "0"
        assert log_event.await_args_list[-1].args[0] == "warning"

    async def test_http_failing_too_is_logged_not_raised(self, conn, tmp_path) -> None:
        cert, key = write_pair(tmp_path)
        manager, log_event, apply = _manager(conn)
        apply.side_effect = OSError(98, "Address in use")
        await manager.boot()
        await manager.configure(True, cert, key)
        await manager.tick()
        assert apply.await_count == 2
        assert manager.status()["last_error"] == tls.ERROR_MESSAGES["switch_failed"]
        await manager.tick()  # nothing left to switch: HTTPS is off
        assert apply.await_count == 2
