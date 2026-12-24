# SPDX-License-Identifier: AGPL-3.0-or-later
"""A DB restore must not leave a cycle or fan run on a discarded engine (#785).

#783 holds the 60-second tick off for the whole restore (``_reload_lock``), but
four other callers tick an engine without that lock: the HA ``climate.*``
state-change listener, presence events, ``kick_thermostat`` and
``_reset_and_reevaluate``. The restore aborts each engine, and the abort's own
setpoint restore comes back from HA as a climate state change, so the listener
ticked the engine the moment the abort released its lock. The engine was IDLE
again, could start a cycle or a fan run, and was then dropped from
``Scheduler._engines`` — nothing ever ticked it again, so the thermostat kept
the cycle's setpoint and the vents their positions, or the fan stayed on.

The fix retires the engine in the same critical section as the abort
(``CycleEngine.retire``), and ``_tick_engine`` skips any engine that is no
longer the scheduler's current one for that thermostat. These tests drive the
real race: a state change fired while the restore's abort is in flight.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import aiosqlite
import pytest

from backend import db
from backend.engine.cycle_engine import CycleEngine, CycleState
from backend.models import Room
from backend.scheduler import Scheduler

THERMO = "climate.zone_a"


def _make_ha() -> MagicMock:
    ha = MagicMock()
    ha.subscribe_all = MagicMock()
    ha.get_state.return_value = {
        "state": "cool",
        "attributes": {"current_temperature": 72.0, "temperature": 72.0, "hvac_action": "idle"},
    }
    ha.get_numeric_state.return_value = None
    ha.set_thermostat_temperature = AsyncMock()
    ha.open_cover = AsyncMock()
    ha.close_cover = AsyncMock()
    ha.dev_mode = False
    ha._dev_logger = None
    return ha


async def _scheduler_with_engine(tmp_path) -> tuple[Scheduler, CycleEngine]:
    sched = Scheduler(ha=_make_ha(), db_path=str(tmp_path / "app.db"))
    conn = await aiosqlite.connect(sched._db_path)
    conn.row_factory = aiosqlite.Row
    await db.init_db(conn)
    await db.upsert_room(conn, Room(id="r1", name="Room one", thermostat_entity_id=THERMO))
    await conn.commit()
    sched._db_conn = conn
    sched._vent_ctrl = MagicMock()
    await sched._sync_engines()
    return sched, sched._engines[THERMO]


def _engine() -> CycleEngine:
    return CycleEngine(thermostat_entity_id=THERMO, ha=_make_ha(), vent_ctrl=MagicMock())


class TestRetire:
    @pytest.mark.asyncio
    async def test_retire_aborts_the_cycle_ends_the_fan_run_and_stops_ticks(self):
        engine = _engine()
        engine._state = CycleState.RUNNING
        engine._abort_cycle = AsyncMock()
        engine._fan.force_end = AsyncMock()
        engine._do_tick = AsyncMock()
        engine._on_presence = AsyncMock()
        conn = MagicMock()

        await engine.retire(conn, reason="database restored")

        engine._abort_cycle.assert_awaited_once_with(conn, reason="database restored")
        engine._fan.force_end.assert_awaited_once_with(conn, "database restored")
        assert engine.retired
        await engine.tick(conn)
        await engine.handle_presence(conn, Room(id="r1", name="x", thermostat_entity_id=THERMO))
        engine._do_tick.assert_not_awaited()
        engine._on_presence.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_idle_engine_skips_the_abort_but_still_ends_the_fan_run(self):
        engine = _engine()
        engine._abort_cycle = AsyncMock()
        engine._fan.force_end = AsyncMock()

        await engine.retire(MagicMock(), reason="thermostat removed")

        engine._abort_cycle.assert_not_awaited()
        engine._fan.force_end.assert_awaited_once()
        assert engine.retired

    @pytest.mark.asyncio
    async def test_retire_is_idempotent(self):
        engine = _engine()
        engine._state = CycleState.RUNNING
        engine._abort_cycle = AsyncMock()
        engine._fan.force_end = AsyncMock()

        await engine.retire(MagicMock(), reason="a")
        await engine.retire(MagicMock(), reason="b")

        engine._abort_cycle.assert_awaited_once()
        engine._fan.force_end.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_engine_is_retired_even_when_the_abort_raises(self):
        """The scheduler drops the engine whether or not its abort succeeded,
        so a failed abort must not leave it tickable."""
        engine = _engine()
        engine._state = CycleState.RUNNING
        engine._abort_cycle = AsyncMock(side_effect=RuntimeError("db is gone"))
        engine._do_tick = AsyncMock()

        with pytest.raises(RuntimeError):
            await engine.retire(MagicMock(), reason="database restored")

        assert engine.retired
        await engine.tick(MagicMock())
        engine._do_tick.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_tick_waiting_on_the_lock_finds_the_engine_retired(self):
        """The heart of #785: a tick queued behind the abort runs as soon as
        the lock is released, and must see the engine retired."""
        engine = _engine()
        engine._state = CycleState.RUNNING
        engine._do_tick = AsyncMock()
        engine._fan.force_end = AsyncMock()
        in_abort = asyncio.Event()
        release = asyncio.Event()

        async def slow_abort(conn, reason):
            in_abort.set()
            await release.wait()

        engine._abort_cycle = slow_abort
        retiring = asyncio.create_task(engine.retire(MagicMock(), reason="database restored"))
        await in_abort.wait()
        waiting_tick = asyncio.create_task(engine.tick(MagicMock()))
        await asyncio.sleep(0)  # the tick is now blocked on the engine lock
        release.set()
        await asyncio.gather(retiring, waiting_tick)

        engine._do_tick.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_force_abort_alone_does_not_retire(self):
        """System/dev toggles abort and then re-tick on purpose: they must keep
        using the engine."""
        engine = _engine()
        engine._fan.force_end = AsyncMock()
        engine._do_tick = AsyncMock()

        await engine.force_abort(MagicMock(), reason="system disabled")
        await engine.tick(MagicMock())

        assert not engine.retired
        engine._do_tick.assert_awaited_once()


class TestRestoreRace:
    @pytest.mark.asyncio
    async def test_state_change_during_the_restore_abort_never_ticks_the_old_engine(self, tmp_path):
        """Reproduce the issue's path end to end: a restore starts mid-cycle,
        the abort's setpoint restore comes back as a climate state change, and
        the listener fires while the abort still holds the engine lock."""
        sched, old = await _scheduler_with_engine(tmp_path)
        old._state = CycleState.RUNNING
        old._do_tick = AsyncMock()
        old._fan.force_end = AsyncMock()
        listener_tasks: list[asyncio.Task] = []

        async def abort_that_echoes_a_state_change(conn, reason):
            # HAClient runs each listener as its own task.
            listener_tasks.append(
                asyncio.create_task(sched._on_state_change(THERMO, {"state": "cool"}))
            )
            # Hold the lock until the listener's tick is queued on it, as when
            # HA answers before the abort returns. A bare sleep(0) let the
            # restore close the connection first, so the listener failed its
            # first read and the retry's map check stopped it: the test passed
            # without ever reaching the retired flag.
            async with asyncio.timeout(5):
                while not old._lock._waiters:
                    await asyncio.sleep(0.01)

        old._abort_cycle = abort_that_echoes_a_state_change

        await sched.reload_db()
        await asyncio.gather(*listener_tasks)
        try:
            old._do_tick.assert_not_awaited()
            assert old.retired
            new = sched._engines[THERMO]
            assert new is not old
            assert not new.retired
        finally:
            await sched._db_conn.close()

    @pytest.mark.asyncio
    async def test_presence_and_kick_after_the_swap_reach_only_the_new_engine(self, tmp_path):
        sched, old = await _scheduler_with_engine(tmp_path)
        old._do_tick = AsyncMock()
        old._on_presence = AsyncMock()

        await sched.reload_db()
        try:
            new = sched._engines[THERMO]
            new.tick = AsyncMock()
            await sched.kick_thermostat(THERMO)
            await old.handle_presence(
                sched._db_conn, Room(id="r1", name="Room one", thermostat_entity_id=THERMO)
            )

            new.tick.assert_awaited_once()
            old._do_tick.assert_not_awaited()
            old._on_presence.assert_not_awaited()
        finally:
            await sched._db_conn.close()


class TestTickEngineSkipsStaleEngines:
    @pytest.mark.asyncio
    async def test_engine_not_in_the_map_is_not_ticked(self, tmp_path):
        sched, current = await _scheduler_with_engine(tmp_path)
        stale = MagicMock()
        stale.load_room_sensors = AsyncMock()
        stale.tick = AsyncMock()
        try:
            await sched._tick_engine(THERMO, stale)
            stale.tick.assert_not_awaited()
        finally:
            await sched._db_conn.close()

    @pytest.mark.asyncio
    async def test_retry_after_a_restore_does_not_tick_the_discarded_engine(self, tmp_path):
        """The issue's second path: a tick fails on the closing connection,
        sleeps through the restore, and must not retry against the restored
        database on the engine the restore discarded."""
        sched, _ = await _scheduler_with_engine(tmp_path)
        old = MagicMock()
        old.load_room_sensors = AsyncMock()
        sched._engines[THERMO] = old

        async def failing_tick(conn):
            # The restore lands while this tick backs off.
            sched._engines[THERMO] = MagicMock()
            raise RuntimeError("Cannot operate on a closed database.")

        old.tick = AsyncMock(side_effect=failing_tick)
        try:
            with patch("backend.scheduler._TICK_RETRY_BACKOFF_S", 0):
                await sched._tick_engine(THERMO, old)
            assert old.tick.await_count == 1
        finally:
            await sched._db_conn.close()
