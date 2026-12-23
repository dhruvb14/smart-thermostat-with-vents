# SPDX-License-Identifier: AGPL-3.0-or-later
"""Restoring a backup must not replay the old database's WAL onto it (#781).

``POST /api/restore`` used to swap the uploaded file over ``app.db`` while the
scheduler's WAL-mode connection was still open, then close that connection.
The old database's ``app.db-wal`` survived the swap and the next connection
replayed it onto the restored pages: on a busy system, "database disk image is
malformed". The earlier restore tests could not see this because they restored
the backup they had just taken, so the replayed pages matched the restored
ones. Every test here restores a backup that is OLDER than the live data while
the WAL still holds frames.
"""

from __future__ import annotations

import asyncio
import io
import os
import sqlite3
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest

from backend import db
from backend.models import Room
from backend.scheduler import Scheduler


def _make_ha() -> MagicMock:
    ha = MagicMock()
    ha.subscribe_all = MagicMock()
    ha.get_state.return_value = None
    ha.get_numeric_state.return_value = None
    return ha


async def _open(path: str) -> aiosqlite.Connection:
    conn = await aiosqlite.connect(path)
    conn.row_factory = aiosqlite.Row
    await db.init_db(conn)
    return conn


async def _busy_live_db_with_older_backup(live: str, backup: str) -> aiosqlite.Connection:
    """Build the #781 starting point: a live WAL database whose WAL holds
    frames the backup does not, and a backup (taken with the online backup API,
    as ``GET /api/backup`` does) that is older than the live data."""
    conn = await _open(live)
    await db.upsert_room(conn, Room(id="r1", name="Room one", thermostat_entity_id="climate.a"))
    for i in range(400):
        await db.insert_event_log(
            conn, f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}", "info", "system", "x" * 200, None
        )
    await conn.commit()
    await conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def _take_backup() -> None:
        src = sqlite3.connect(live)
        dst = sqlite3.connect(backup)
        src.backup(dst)
        dst.close()
        src.close()

    await asyncio.to_thread(_take_backup)

    # The live system keeps working: a new room and many more events, then a
    # checkpoint, then a few more writes that stay in the WAL.
    await db.upsert_room(conn, Room(id="r2", name="Room two", thermostat_entity_id="climate.a"))
    for i in range(1500):
        await db.insert_event_log(
            conn,
            f"2026-02-01T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}",
            "info",
            "system",
            "y" * 200,
            None,
        )
    await conn.commit()
    await conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
    for i in range(20):
        await db.insert_event_log(
            conn, f"2026-03-01T00:00:{i:02d}", "info", "system", "z" * 200, None
        )
        await conn.execute("UPDATE rooms SET name = ? WHERE id = 'r2'", (f"Room two v{i}",))
        await conn.commit()
    assert os.path.getsize(live + "-wal") > 0, "the scenario needs a WAL with frames in it"
    return conn


def _assert_holds_exactly_the_backup(path: str) -> None:
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert conn.execute("SELECT id, name FROM rooms ORDER BY id").fetchall() == [
            ("r1", "Room one")
        ]
        assert conn.execute(
            "SELECT COUNT(*) FROM event_log WHERE message LIKE 'x%'"
        ).fetchone() == (400,)
        assert conn.execute(
            "SELECT COUNT(*) FROM event_log WHERE message NOT LIKE 'x%'"
        ).fetchone() == (0,)
    finally:
        conn.close()


class TestReloadDbRestore:
    @pytest.mark.asyncio
    async def test_restoring_an_older_backup_under_a_busy_wal(self, tmp_path):
        live, backup = str(tmp_path / "app.db"), str(tmp_path / ".restore-upload.db")
        sched = Scheduler(ha=_make_ha(), db_path=live)
        sched._vent_ctrl = MagicMock()
        sched._db_conn = await _busy_live_db_with_older_backup(live, backup)

        await sched.reload_db(restore_from=backup)
        try:
            # The scheduler's new connection sees the backup, and only it.
            rows = await (
                await sched._db_conn.execute("SELECT id FROM rooms ORDER BY id")
            ).fetchall()
            assert [r[0] for r in rows] == ["r1"]
            assert not os.path.exists(backup), "the upload was moved into place"
        finally:
            await sched._db_conn.close()
        # And the file itself is whole once everything is closed.
        _assert_holds_exactly_the_backup(live)

    @pytest.mark.asyncio
    async def test_leftover_wal_and_shm_are_deleted_before_the_swap(self, tmp_path):
        """Files a crashed process left beside app.db must not be replayed onto
        the restored file either."""
        live, backup = str(tmp_path / "app.db"), str(tmp_path / ".restore-upload.db")
        seed = await _open(backup)
        await db.upsert_room(seed, Room(id="r1", name="Room one", thermostat_entity_id="climate.a"))
        await seed.commit()
        await seed.close()
        for suffix in ("-wal", "-shm"):
            with open(live + suffix, "wb") as f:
                f.write(b"stale")
        sched = Scheduler(ha=_make_ha(), db_path=live)
        sched._vent_ctrl = MagicMock()

        await sched.reload_db(restore_from=backup)
        try:
            rows = await (await sched._db_conn.execute("SELECT id FROM rooms")).fetchall()
            assert [r[0] for r in rows] == ["r1"]
            for suffix in ("-wal", "-shm"):
                if os.path.exists(live + suffix):
                    with open(live + suffix, "rb") as f:
                        assert f.read(5) != b"stale"
        finally:
            await sched._db_conn.close()

    @pytest.mark.asyncio
    async def test_failed_checkpoint_is_logged_and_the_restore_goes_on(self, tmp_path, caplog):
        live, backup = str(tmp_path / "app.db"), str(tmp_path / ".restore-upload.db")
        seed = await _open(backup)
        await seed.close()
        old = MagicMock()
        old.execute = AsyncMock(side_effect=sqlite3.OperationalError("database table is locked"))
        old.close = AsyncMock()
        sched = Scheduler(ha=_make_ha(), db_path=live)
        sched._vent_ctrl = MagicMock()
        sched._db_conn = old

        await sched.reload_db(restore_from=backup)
        try:
            old.close.assert_awaited_once()
            assert sched._db_conn is not old
            assert "WAL checkpoint before close failed" in caplog.text
        finally:
            await sched._db_conn.close()

    @pytest.mark.asyncio
    async def test_failed_swap_reopens_the_old_database_and_raises(self, tmp_path, monkeypatch):
        live = str(tmp_path / "app.db")
        conn = await _open(live)
        await db.upsert_room(conn, Room(id="r-live", name="Live", thermostat_entity_id="climate.a"))
        await conn.commit()
        sched = Scheduler(ha=_make_ha(), db_path=live)
        sched._vent_ctrl = MagicMock()
        sched._db_conn = conn
        logger = MagicMock()
        logger.log = AsyncMock()
        sched._event_logger = logger

        with pytest.raises(FileNotFoundError):
            await sched.reload_db(restore_from=str(tmp_path / "missing.db"))
        try:
            # Not left holding a closed connection: the old data answers.
            rows = await (await sched._db_conn.execute("SELECT id FROM rooms")).fetchall()
            assert [r[0] for r in rows] == ["r-live"]
            logger.log.assert_not_awaited()  # no "Database restored" event for a failed swap
        finally:
            await sched._db_conn.close()


class TestTickHeldOffDuringReload:
    @pytest.mark.asyncio
    async def test_tick_waits_for_the_reload_lock(self):
        sched = Scheduler(ha=_make_ha(), db_path=":memory:")
        started = asyncio.Event()

        async def _first_step() -> None:
            started.set()

        sched._tick_all_locked = AsyncMock(side_effect=_first_step)
        async with sched._reload_lock:
            task = asyncio.create_task(sched._tick_all())
            await asyncio.sleep(0.01)
            assert not started.is_set(), "the tick ran while a reload held the lock"
        await asyncio.wait_for(task, 1)
        assert started.is_set()


class TestRestoreEndpoint:
    """The same scenario through ``POST /api/restore`` on the integration
    harness: back up, keep writing, restore the older backup."""

    @pytest.mark.asyncio
    async def test_restore_of_an_older_backup_through_the_api(self, tmp_path):
        from aiohttp.test_utils import TestClient, TestServer

        from backend.main import build_app
        from backend.tests.integration.fake_ha import FakeHomeAssistant

        db_path = str(tmp_path / "app.db")
        app = build_app(FakeHomeAssistant(), db_path, frontend_dist=None, start_ha=False)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/rooms", json={"name": "Before", "thermostat_entity_id": "climate.a"}
            )
            assert resp.status in (200, 201)
            backup = await (await client.get("/api/backup")).read()

            conn = await client.app["scheduler"].get_db()
            await conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            resp = await client.post(
                "/api/rooms", json={"name": "After", "thermostat_entity_id": "climate.a"}
            )
            assert resp.status in (200, 201)
            for i in range(1500):
                await db.insert_event_log(
                    conn, f"2026-02-01T00:00:{i % 60:02d}", "info", "system", "y" * 200, None
                )
            await conn.commit()
            assert os.path.getsize(db_path + "-wal") > 0

            resp = await client.post("/api/restore", data={"file": io.BytesIO(backup)})
            assert resp.status == 200

            rooms = await (await client.get("/api/rooms")).json()
            assert [r["name"] for r in rooms] == ["Before"]
            conn = await client.app["scheduler"].get_db()
            check = await (await conn.execute("PRAGMA integrity_check")).fetchall()
            assert [tuple(r) for r in check] == [("ok",)]
            leftovers = [p for p in os.listdir(tmp_path) if p.startswith(".restore-")]
            assert leftovers == []
