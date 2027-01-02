# SPDX-License-Identifier: AGPL-3.0-or-later
"""Background recorder for adaptive vent control (Issue #808).

Runs the real ``CycleEngine`` room average, the real ``VentController`` open
check and the real HA state cache against an in-memory DB, so a sample is
exactly what the control loop would have seen.
"""

from __future__ import annotations

import logging
import math
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest

from backend import db
from backend.adaptive import recorder as recorder_mod
from backend.adaptive.constants import DENSE_SAMPLE_TAIL_MIN
from backend.adaptive.recorder import (
    HVAC_MODE_UNKNOWN,
    ThermalRecorder,
    plausible_outside_f,
    sample_phase,
)
from backend.adaptive.thermal import SamplePhase
from backend.engine.cycle_engine import CycleEngine
from backend.engine.vent_controller import VentController
from backend.ha_client import HAClient
from backend.models import (
    CycleLog,
    FanRun,
    Room,
    RoomCycleState,
    RoomSensor,
    RoomVent,
    ThermostatConfig,
)
from backend.scheduler import Scheduler

THERMO = "climate.upstairs"
THERMO_B = "climate.downstairs"
OUTSIDE = "sensor.outside_temp"

# A fixed "now" for the recorder; cycle/fan-run times are placed around it.
NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)


def _fresh() -> str:
    return datetime.now(UTC).isoformat()


class World:
    """An HA cache, DB, engines and a recorder wired together."""

    def __init__(self, conn: aiosqlite.Connection) -> None:
        self.conn = conn
        self.ha = HAClient("http://ha.invalid", "token")
        self.vent_ctrl = VentController(self.ha)
        self.engines: dict[str, CycleEngine] = {}
        self.recorder = ThermalRecorder(self.ha)
        self.set_state(THERMO, "cool", current_temperature=72.0)

    def set_state(self, entity_id: str, state: str, *, age_min: float = 0.0, **attrs) -> None:
        self.ha._state_cache[entity_id] = {
            "entity_id": entity_id,
            "state": state,
            "attributes": attrs,
            "last_updated": (datetime.now(UTC) - timedelta(minutes=age_min)).isoformat(),
        }

    def engine(self, tid: str = THERMO) -> CycleEngine:
        if tid not in self.engines:
            self.engines[tid] = CycleEngine(
                thermostat_entity_id=tid, ha=self.ha, vent_ctrl=self.vent_ctrl
            )
        return self.engines[tid]

    async def room(
        self,
        room_id: str,
        name: str,
        *,
        temp: float | None = 70.0,
        vents: dict[str, str] | None = None,
        tid: str = THERMO,
        offset: float = 0.0,
        adaptive: bool = False,
        sensor_age_min: float = 0.0,
        include_thermostat_sensor: bool = False,
    ) -> Room:
        room = Room(
            id=room_id,
            name=name,
            thermostat_entity_id=tid,
            temp_offset=offset,
            adaptive_vent_enabled=adaptive,
            include_thermostat_sensor=include_thermostat_sensor,
        )
        await db.upsert_room(self.conn, room)
        if temp is not None:
            eid = f"sensor.{room_id}_temp"
            await db.add_room_sensor(
                self.conn, RoomSensor(id=f"s-{room_id}", room_id=room_id, entity_id=eid)
            )
            self.set_state(eid, str(temp), age_min=sensor_age_min, unit_of_measurement="°F")
        for eid, state in (vents or {}).items():
            await db.add_room_vent(self.conn, RoomVent.create(room_id, eid))
            self.set_state(eid, state)
        self.engine(tid)
        return room

    async def outside(self, value: str) -> None:
        await db.set_system_setting(self.conn, "outside_temperature_entity_id", OUTSIDE)
        self.set_state(OUTSIDE, value, unit_of_measurement="°F")

    async def open_cycle(
        self, room_ids: list[str], *, tid: str = THERMO, role: str = "active"
    ) -> str:
        log_ = CycleLog.create(tid, "cooling", "{}")
        log_.started_at = NOW - timedelta(minutes=10)
        await db.insert_cycle_log(self.conn, log_)
        for rid in room_ids:
            await db.upsert_room_cycle_state(
                self.conn,
                RoomCycleState(cycle_id=log_.id, room_id=rid, target_temp=68.0, role=role),
            )
        return log_.id

    async def closed_cycle(self, ended_min_ago: float, *, tid: str = THERMO) -> str:
        cid = await self.open_cycle([], tid=tid)
        await db.close_cycle_log(self.conn, cid, ended_at=NOW - timedelta(minutes=ended_min_ago))
        return cid

    async def fan_run(self, *, ended_min_ago: float | None = None, tid: str = THERMO) -> str:
        run = FanRun(
            id=f"fan-{ended_min_ago}",
            thermostat_entity_id=tid,
            kind="purge",
            started_at=NOW - timedelta(minutes=30),
            planned_end_at=NOW + timedelta(minutes=5),
            fan_mode_on="on",
        )
        await db.insert_fan_run(self.conn, run)
        if ended_min_ago is not None:
            await db.close_fan_run(
                self.conn, run.id, NOW - timedelta(minutes=ended_min_ago), "done"
            )
        return run.id

    async def record(self, now: datetime = NOW) -> int:
        return await self.recorder.record(self.conn, self.engines, self.vent_ctrl, now=now)

    async def samples(self, room_id: str):
        return await db.get_room_thermal_samples(self.conn, room_id)


@pytest.fixture
async def world():
    conn = await aiosqlite.connect(":memory:")
    conn.row_factory = aiosqlite.Row
    await db.init_db(conn)
    try:
        yield World(conn)
    finally:
        await conn.close()


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


class TestPlausibleOutside:
    @pytest.mark.parametrize("value", [-80.0, -10.0, 45.0, 140.0])
    def test_plausible_readings_pass(self, value):
        assert plausible_outside_f(value) == value

    @pytest.mark.parametrize("value", [None, -80.1, 140.1, math.nan, math.inf, -math.inf])
    def test_missing_or_implausible_is_none(self, value):
        assert plausible_outside_f(value) is None

    def test_indoor_band_is_not_used(self):
        """A real winter reading below the indoor guard's 35°F floor is kept."""
        assert plausible_outside_f(20.0) == 20.0


class TestSamplePhase:
    @pytest.mark.parametrize(
        ("cycle_open", "in_cycle", "vent_open", "fan", "tail", "expected"),
        [
            (True, True, True, False, False, SamplePhase.CALLING),
            (True, True, False, False, False, SamplePhase.SERVED),
            (True, False, True, False, False, SamplePhase.OUT),
            (True, False, False, True, True, SamplePhase.OUT),
            (True, True, True, True, True, SamplePhase.CALLING),
            (False, False, True, True, True, SamplePhase.FAN_ONLY),
            (False, False, False, False, True, SamplePhase.POST),
            (False, False, True, False, False, SamplePhase.IDLE),
        ],
    )
    def test_state_table(self, cycle_open, in_cycle, vent_open, fan, tail, expected):
        assert (
            sample_phase(
                cycle_open=cycle_open,
                in_cycle=in_cycle,
                vent_open=vent_open,
                fan_run_open=fan,
                in_tail=tail,
            )
            is expected
        )


# ---------------------------------------------------------------------------
# What a sample holds
# ---------------------------------------------------------------------------


class TestSampleContents:
    async def test_idle_sample_fields(self, world):
        await world.room("r1", "office", temp=70.5, offset=-1.5, vents={"cover.office": "closed"})
        await world.outside("41.0")

        assert await world.record() == 1

        [s] = await world.samples("r1")
        assert s.thermostat_entity_id == THERMO
        assert s.ts == NOW
        assert s.raw_temp == 70.5  # before the offset
        assert s.temp_offset == -1.5
        assert s.corrected_temp == 69.0
        assert s.outside_temp == 41.0
        assert s.vent_open is False
        assert s.hvac_mode == "cool"
        assert s.phase is SamplePhase.IDLE
        assert s.cycle_id is None

    async def test_raw_temp_is_the_engine_average(self, world):
        """Two fresh sensors average; a stale third one is left out, exactly as
        the engine's own room average does."""
        await world.room("r1", "office", temp=70.0)
        for i, (val, age) in enumerate([("72.0", 0.0), ("90.0", 500.0)]):
            eid = f"sensor.extra{i}"
            await db.add_room_sensor(
                world.conn, RoomSensor(id=f"x{i}", room_id="r1", entity_id=eid)
            )
            world.set_state(eid, val, age_min=age, unit_of_measurement="°F")

        await world.record()

        [s] = await world.samples("r1")
        assert s.raw_temp == 71.0

    async def test_celsius_sensor_is_stored_in_fahrenheit(self, world):
        await world.room("r1", "office", temp=None)
        await db.add_room_sensor(world.conn, RoomSensor(id="c", room_id="r1", entity_id="sensor.c"))
        world.set_state("sensor.c", "20.0", unit_of_measurement="°C")

        await world.record()

        [s] = await world.samples("r1")
        assert s.raw_temp == 68.0

    async def test_thermostat_probe_uses_last_accepted_reading(self, world):
        """include_thermostat_sensor reads the value the engine's tick accepted
        through the #636 guard (refresh=False), never re-running the guard."""
        room = await world.room("r1", "main bedroom", temp=None, include_thermostat_sensor=True)
        engine = world.engine()
        # No tick yet: nothing accepted, so the room has no usable sensor.
        assert await world.record() == 0
        # The tick evaluates the guard and accepts 72.0.
        assert engine._get_avg_temp(room) == 72.0
        eval_at = engine._ambient_eval_at

        assert await world.record(NOW + timedelta(minutes=5)) == 1

        [s] = await world.samples("r1")
        assert s.raw_temp == 72.0
        assert engine._ambient_eval_at == eval_at  # the recorder did not advance it

    async def test_room_added_after_last_tick_is_sampled(self, world):
        """The recorder loads the engine's sensor map itself."""
        await world.room("r1", "office")
        assert world.engine()._sensor_ids_for_room == {}

        await world.record()

        assert len(await world.samples("r1")) == 1
        assert world.engine()._sensor_ids_for_room == {"r1": ["sensor.r1_temp"]}

    async def test_missing_thermostat_state_is_unknown_mode(self, world):
        await world.room("r1", "office")
        del world.ha._state_cache[THERMO]

        await world.record()

        [s] = await world.samples("r1")
        assert s.hvac_mode == HVAC_MODE_UNKNOWN

    async def test_records_every_room_not_only_active_ones(self, world):
        """No schedule, no presence, no cycle: every room is still sampled."""
        await world.room("r1", "office")
        await world.room("r2", "back bedroom")
        assert world.engine()._active_rooms == {}

        assert await world.record() == 2

    async def test_recording_ignores_the_adaptive_switches(self, world):
        await world.room("r1", "office", adaptive=False)
        await world.room("r2", "back bedroom", adaptive=True)
        await db.upsert_thermostat_config(
            world.conn, ThermostatConfig(thermostat_entity_id=THERMO, adaptive_vent_enabled=False)
        )

        assert await world.record() == 2

    async def test_recorder_never_commands_anything(self, world):
        await world.room("r1", "office", vents={"cover.office": "open"})
        cid = await world.open_cycle([])
        assert cid
        # Every HA write path, and the socket below them, fail the test if used.
        world.ha._send = AsyncMock(side_effect=AssertionError("HA write"))
        writes = [n for n in dir(HAClient) if n.startswith(("set_", "open_", "close_", "toggle_"))]
        writes.append("call_service")
        for name in writes:
            setattr(world.ha, name, AsyncMock(name=name))

        assert await world.record() == 1

        for name in writes:
            getattr(world.ha, name).assert_not_called()
        world.ha._send.assert_not_called()


class TestSkippedRooms:
    async def test_stale_sensor_skips_the_room(self, world):
        await world.room("r1", "office", sensor_age_min=500.0)
        await world.room("r2", "back bedroom")

        assert await world.record() == 1
        assert await world.samples("r1") == []

    async def test_room_without_sensor_is_skipped(self, world):
        await world.room("r1", "office", temp=None)

        assert await world.record() == 0
        assert await world.samples("r1") == []

    async def test_non_numeric_sensor_skips_the_room(self, world):
        await world.room("r1", "office", temp=None)
        await db.add_room_sensor(world.conn, RoomSensor(id="u", room_id="r1", entity_id="sensor.u"))
        world.set_state("sensor.u", "unavailable")

        assert await world.record() == 0


class TestOutsideTemperature:
    async def test_no_outside_sensor_configured_stores_null(self, world):
        await world.room("r1", "office")

        await world.record()

        [s] = await world.samples("r1")
        assert s.outside_temp is None

    @pytest.mark.parametrize("value", ["-120", "180", "nan", "unavailable"])
    async def test_implausible_or_unreadable_outside_stores_null_and_keeps_row(self, world, value):
        await world.room("r1", "office", temp=69.5)
        await world.outside(value)

        assert await world.record() == 1

        [s] = await world.samples("r1")
        assert s.outside_temp is None
        assert s.raw_temp == 69.5

    async def test_celsius_outside_is_stored_in_fahrenheit(self, world):
        await world.room("r1", "office")
        await db.set_system_setting(world.conn, "outside_temperature_entity_id", OUTSIDE)
        world.set_state(OUTSIDE, "-5", unit_of_measurement="°C")

        await world.record()

        [s] = await world.samples("r1")
        assert s.outside_temp == 23.0


class TestVentState:
    async def test_any_open_vent_counts_as_open(self, world):
        await world.room("r1", "office", vents={"cover.a": "closed", "cover.b": "open"})

        await world.record()

        [s] = await world.samples("r1")
        assert s.vent_open is True

    async def test_all_closed(self, world):
        await world.room("r1", "office", vents={"cover.a": "closed", "cover.b": "closed"})

        await world.record()

        [s] = await world.samples("r1")
        assert s.vent_open is False

    async def test_tilt_vent_judged_by_its_position(self, world):
        """#425: a tilt vent whose state reads "open" but whose tilt is 0 is closed."""
        await world.room("r1", "office")
        await db.add_room_vent(world.conn, RoomVent.create("r1", "cover.tilt", "set_tilt_position"))
        world.set_state("cover.tilt", "open", current_tilt_position=0)

        await world.record()

        [s] = await world.samples("r1")
        assert s.vent_open is False

    async def test_vent_missing_from_ha_is_closed(self, world):
        await world.room("r1", "office")
        await db.add_room_vent(world.conn, RoomVent.create("r1", "cover.gone"))

        await world.record()

        [s] = await world.samples("r1")
        assert s.vent_open is False

    async def test_room_without_smart_vents_is_open(self, world):
        await world.room("r1", "office")

        await world.record()

        [s] = await world.samples("r1")
        assert s.vent_open is True


# ---------------------------------------------------------------------------
# Phases
# ---------------------------------------------------------------------------


class TestPhases:
    async def test_cycle_phases(self, world):
        await world.room("calling", "main bedroom", vents={"cover.mb": "open"})
        await world.room("served", "back bedroom", vents={"cover.bb": "closed"})
        await world.room("out", "office", vents={"cover.of": "closed"})
        cid = await world.open_cycle(["calling", "served"])

        assert await world.record() == 3

        phases = {rid: (await world.samples(rid))[0] for rid in ("calling", "served", "out")}
        assert phases["calling"].phase is SamplePhase.CALLING
        assert phases["served"].phase is SamplePhase.SERVED
        assert phases["out"].phase is SamplePhase.OUT
        assert {s.cycle_id for s in phases.values()} == {cid}

    async def test_overflow_room_is_part_of_the_cycle(self, world):
        await world.room("ovf", "office", vents={"cover.of": "open"})
        await world.open_cycle(["ovf"], role="overflow")

        await world.record()

        [s] = await world.samples("ovf")
        assert s.phase is SamplePhase.CALLING

    async def test_newest_open_cycle_wins(self, world):
        await world.room("r1", "office", vents={"cover.of": "open"})
        older = await world.open_cycle([])
        newer_log = CycleLog.create(THERMO, "cooling", "{}")
        newer_log.started_at = NOW - timedelta(minutes=2)
        await db.insert_cycle_log(world.conn, newer_log)
        await db.upsert_room_cycle_state(
            world.conn, RoomCycleState(cycle_id=newer_log.id, room_id="r1", target_temp=68.0)
        )
        assert older != newer_log.id

        await world.record()

        [s] = await world.samples("r1")
        assert s.cycle_id == newer_log.id
        assert s.phase is SamplePhase.CALLING

    async def test_fan_only(self, world):
        await world.room("r1", "office")
        await world.fan_run()

        await world.record()

        [s] = await world.samples("r1")
        assert s.phase is SamplePhase.FAN_ONLY
        assert s.cycle_id is None

    async def test_post_after_cycle(self, world):
        await world.room("r1", "office")
        await world.closed_cycle(ended_min_ago=3)

        await world.record()

        [s] = await world.samples("r1")
        assert s.phase is SamplePhase.POST

    async def test_idle(self, world):
        await world.room("r1", "office")
        await world.closed_cycle(ended_min_ago=DENSE_SAMPLE_TAIL_MIN + 1)

        await world.record()

        [s] = await world.samples("r1")
        assert s.phase is SamplePhase.IDLE

    async def test_other_thermostats_cycle_does_not_count(self, world):
        await world.room("r1", "office")
        await world.room("r2", "den", tid=THERMO_B)
        world.set_state(THERMO_B, "heat")
        await world.open_cycle(["r2"], tid=THERMO_B)

        await world.record()

        [s1] = await world.samples("r1")
        [s2] = await world.samples("r2")
        assert s1.phase is SamplePhase.IDLE
        assert s2.phase is SamplePhase.CALLING
        assert s2.hvac_mode == "heat"


# ---------------------------------------------------------------------------
# Cadence
# ---------------------------------------------------------------------------


async def _run_minutes(world: World, minutes: int, start: datetime = NOW) -> list[int]:
    """Run the recorder once a minute; return the minutes at which it wrote."""
    wrote = []
    for m in range(minutes):
        # A few ms of scheduler jitter either side of the minute.
        jitter = timedelta(milliseconds=(-7 if m % 2 else 5))
        if await world.record(start + timedelta(minutes=m) + jitter):
            wrote.append(m)
    return wrote


class TestCadence:
    async def test_sparse_every_five_minutes_when_idle(self, world):
        await world.room("r1", "office")

        assert await _run_minutes(world, 16) == [0, 5, 10, 15]

    async def test_dense_every_minute_during_a_cycle(self, world):
        await world.room("r1", "office")
        await world.open_cycle(["r1"])

        assert await _run_minutes(world, 6) == [0, 1, 2, 3, 4, 5]

    async def test_dense_every_minute_during_a_fan_run(self, world):
        await world.room("r1", "office")
        await world.fan_run()

        assert await _run_minutes(world, 4) == [0, 1, 2, 3]

    async def test_tail_after_cycle_then_back_to_sparse(self, world):
        """Dense for DENSE_SAMPLE_TAIL_MIN after the cycle ended, then sparse."""
        await world.room("r1", "office")
        await world.closed_cycle(ended_min_ago=0)

        wrote = await _run_minutes(world, 30)

        # Minute 20 runs 5 ms past the 20-minute tail, so the tail is 0..19 and
        # the next sample comes five minutes after the last dense one.
        last_dense = DENSE_SAMPLE_TAIL_MIN - 1
        assert wrote == [*range(DENSE_SAMPLE_TAIL_MIN), last_dense + 5, last_dense + 10]
        phases = [s.phase for s in await world.samples("r1")]
        assert phases == [SamplePhase.POST] * DENSE_SAMPLE_TAIL_MIN + [SamplePhase.IDLE] * 2

    async def test_tail_boundary_is_inclusive(self, world):
        await world.room("r1", "office")
        await world.closed_cycle(ended_min_ago=DENSE_SAMPLE_TAIL_MIN)

        await world.record()

        [s] = await world.samples("r1")
        assert s.phase is SamplePhase.POST

    async def test_tail_after_fan_run(self, world):
        await world.room("r1", "office")
        await world.closed_cycle(ended_min_ago=60)
        await world.fan_run(ended_min_ago=DENSE_SAMPLE_TAIL_MIN - 2)

        # 18 and 19 minutes after the run ended are dense; then sparse from 19.
        assert await _run_minutes(world, 7) == [0, 1, 6]
        phases = [s.phase for s in await world.samples("r1")]
        assert phases == [SamplePhase.POST, SamplePhase.POST, SamplePhase.IDLE]

    async def test_latest_of_cycle_and_fan_run_end_decides_the_tail(self, world):
        """A fan purge after the cycle extends the tail from the purge's end."""
        await world.room("r1", "office")
        await world.closed_cycle(ended_min_ago=DENSE_SAMPLE_TAIL_MIN + 5)
        await world.fan_run(ended_min_ago=1)

        await world.record()

        [s] = await world.samples("r1")
        assert s.phase is SamplePhase.POST

    async def test_restart_inside_the_tail_stays_dense(self, world):
        """The tail is read from the DB, so a new recorder (a restart) mid-tail
        keeps sampling every minute."""
        await world.room("r1", "office")
        await world.closed_cycle(ended_min_ago=10)
        assert await world.record() == 1

        world.recorder = ThermalRecorder(world.ha)  # restart: memory gone
        world.engines = {
            THERMO: CycleEngine(thermostat_entity_id=THERMO, ha=world.ha, vent_ctrl=world.vent_ctrl)
        }

        assert await _run_minutes(world, 3, start=NOW + timedelta(minutes=1)) == [0, 1, 2]
        assert [s.phase for s in await world.samples("r1")] == [SamplePhase.POST] * 4

    async def test_restart_mid_cycle_stays_dense(self, world):
        await world.room("r1", "office", vents={"cover.of": "open"})
        await world.open_cycle(["r1"])
        await world.record()
        world.recorder = ThermalRecorder(world.ha)

        assert await _run_minutes(world, 2, start=NOW + timedelta(minutes=1)) == [0, 1]
        assert {s.phase for s in await world.samples("r1")} == {SamplePhase.CALLING}

    async def test_restart_while_idle_samples_at_once(self, world):
        await world.room("r1", "office")
        assert await world.record() == 1
        world.recorder = ThermalRecorder(world.ha)

        assert await world.record(NOW + timedelta(minutes=1)) == 1

    async def test_cadence_is_per_thermostat(self, world):
        await world.room("r1", "office")
        await world.room("r2", "den", tid=THERMO_B)
        await world.open_cycle(["r2"], tid=THERMO_B)

        await _run_minutes(world, 6)

        assert len(await world.samples("r1")) == 2  # minutes 0 and 5
        assert len(await world.samples("r2")) == 6

    async def test_thermostat_with_every_room_skipped_keeps_sparse_spacing(self, world):
        await world.room("r1", "office", sensor_age_min=500.0)

        assert await _run_minutes(world, 6) == []
        # Not re-attempted each minute: spacing was recorded at minute 0 and 5.
        assert world.recorder._last_sample_at[THERMO] == NOW + timedelta(minutes=5, milliseconds=-7)

    async def test_removed_thermostat_is_forgotten(self, world):
        await world.room("r1", "office")
        await world.record()
        assert THERMO in world.recorder._last_sample_at

        world.engines.clear()
        assert await world.record(NOW + timedelta(minutes=5)) == 0
        assert world.recorder._last_sample_at == {}


class TestFailureContainment:
    async def test_one_thermostat_failing_does_not_stop_others(self, world, caplog, monkeypatch):
        await world.room("r1", "office")
        await world.room("r2", "den", tid=THERMO_B)
        broken = world.engine(THERMO_B)
        monkeypatch.setattr(
            broken, "load_room_sensors", AsyncMock(side_effect=RuntimeError("boom"))
        )

        with caplog.at_level(logging.ERROR, logger=recorder_mod.__name__):
            assert await world.record() == 1

        assert len(await world.samples("r1")) == 1
        assert any(
            "Failed to record thermal samples for climate.downstairs" in r.getMessage()
            for r in caplog.records
        )

    async def test_default_now_is_the_current_time(self, world):
        await world.room("r1", "office")
        before = datetime.now(UTC)

        await world.recorder.record(world.conn, world.engines, world.vent_ctrl)

        [s] = await world.samples("r1")
        assert before <= s.ts <= datetime.now(UTC)


# ---------------------------------------------------------------------------
# Scheduler wiring: the job and the retention purge
# ---------------------------------------------------------------------------


def _scheduler_ha() -> MagicMock:
    ha = MagicMock()
    ha.subscribe_all = MagicMock()
    ha.get_state.return_value = None
    ha.get_numeric_state.return_value = None
    ha.dev_mode = False
    return ha


class TestSchedulerWiring:
    async def test_job_registered_after_start(self, tmp_path):
        sched = Scheduler(ha=_scheduler_ha(), db_path=str(tmp_path / "t.db"))
        await sched.start()
        try:
            job = sched._apscheduler.get_job("thermal_recorder")
            assert job is not None
            assert job.trigger.interval == timedelta(seconds=60)
        finally:
            await sched.stop()

    async def test_record_job_before_start_is_a_noop(self):
        sched = Scheduler(ha=_scheduler_ha(), db_path=":memory:")
        sched._thermal_recorder.record = AsyncMock()

        await sched._record_thermal_samples()

        sched._thermal_recorder.record.assert_not_called()

    async def test_record_job_passes_live_state_under_the_reload_lock(self, world):
        sched = Scheduler(ha=world.ha, db_path=":memory:")
        sched._db_conn = world.conn
        sched._vent_ctrl = world.vent_ctrl
        await world.room("r1", "office")
        sched._engines = world.engines
        seen_locked = []

        async def fake_record(conn, engines, vent_ctrl):
            seen_locked.append(sched._reload_lock.locked())
            assert conn is world.conn
            assert engines is world.engines
            assert vent_ctrl is world.vent_ctrl
            return 0

        sched._thermal_recorder.record = fake_record

        await sched._record_thermal_samples()

        assert seen_locked == [True]

    async def test_record_job_writes_samples(self, world):
        sched = Scheduler(ha=world.ha, db_path=":memory:")
        sched._db_conn = world.conn
        sched._vent_ctrl = world.vent_ctrl
        await world.room("r1", "office")
        sched._engines = world.engines

        await sched._record_thermal_samples()

        assert len(await world.samples("r1")) == 1


class TestRetentionPurge:
    @staticmethod
    async def _seed(world: World, *, days_ago: float) -> None:
        await world.room("r1", "office")
        await world.record(datetime.now(UTC) - timedelta(days=days_ago))

    @staticmethod
    def _sched(world: World) -> Scheduler:
        sched = Scheduler(ha=world.ha, db_path=":memory:")
        sched._db_conn = world.conn
        return sched

    async def test_old_samples_purged_on_metrics_window(self, world, caplog):
        await db.set_system_setting(world.conn, "metrics_retention_days", "30")
        await world.room("r1", "office")
        old = datetime.now(UTC) - timedelta(days=31)
        recent = datetime.now(UTC) - timedelta(days=29)
        await world.record(old)
        await world.record(recent)

        with caplog.at_level(logging.INFO, logger="backend.scheduler"):
            await self._sched(world)._purge_old_logs()

        remaining = await world.samples("r1")
        assert [s.ts for s in remaining] == [recent.replace(microsecond=recent.microsecond)]
        msgs = [r.getMessage() for r in caplog.records if "Log purge complete" in r.getMessage()]
        assert len(msgs) == 1
        assert "1 thermal sample rows" in msgs[0]
        assert "metrics_retention_days=30" in msgs[0]

    async def test_event_log_retention_does_not_touch_samples(self, world):
        await db.set_system_setting(world.conn, "event_log_retention_days", "1")
        await db.set_system_setting(world.conn, "metrics_retention_days", "365")
        await self._seed(world, days_ago=90)

        await self._sched(world)._purge_old_logs()

        assert len(await world.samples("r1")) == 1

    async def test_keep_forever_skips_the_sample_purge(self, world, caplog):
        await db.set_system_setting(world.conn, "metrics_retention_days", "0")
        await self._seed(world, days_ago=5000)

        with caplog.at_level(logging.INFO, logger="backend.scheduler"):
            await self._sched(world)._purge_old_logs()

        assert len(await world.samples("r1")) == 1
        assert not any("Log purge complete" in r.getMessage() for r in caplog.records)
