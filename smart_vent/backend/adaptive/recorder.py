# SPDX-License-Identifier: AGPL-3.0-or-later
"""Background recorder for adaptive vent control (Issue #808).

Samples EVERY room on each thermostat — not only the rooms in a running cycle —
into ``room_thermal_samples``, so the learner can see carry-over after a vent
closes, leak during fan runs and idle drift between cycles. The phase stored
with each sample says only what the thermostat was doing; which samples count
as "between cycles" (fan circulation included, Issue #838) is decided by the
learner at refit time, so old samples are reclassified with it.

Cadence, decided per thermostat on every run of a once-a-minute job:

- dense (every run, ``DENSE_SAMPLE_INTERVAL_MIN``) while a cycle or a fan run is
  open on the thermostat, and for ``DENSE_SAMPLE_TAIL_MIN`` after the later of
  the last cycle end and the last fan-run end;
- sparse (``SPARSE_SAMPLE_INTERVAL_MIN``) otherwise.

Whether a thermostat is in the dense window is read from the DB
(``cycle_logs`` / ``fan_runs``) on every run, never from memory, so a restart in
the middle of a cycle or of the tail carries on sampling densely. Only the
sparse spacing is kept in memory; after a restart the first run samples at
once, which costs at most one extra row per room.

The recorder reads only what Plenum already holds: the engine's own room
average (same sensors, staleness filter, non-temperature filter and
``include_thermostat_sensor`` rule as the control loop), the HA state cache
(no HA calls), and the DB. It never commands anything, and it runs whatever
the adaptive switches say, because the learning data is useful the moment a
room is switched on.

All temperatures are °F. Nothing here converts units.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import aiosqlite

from .. import db
from ..engine.cycle_engine import CycleEngine
from ..engine.vent_controller import VentController
from ..ha_client import HAClient
from ..models import Room
from .constants import (
    DENSE_SAMPLE_INTERVAL_MIN,
    DENSE_SAMPLE_TAIL_MIN,
    SPARSE_SAMPLE_INTERVAL_MIN,
)
from .thermal import SamplePhase, ThermalSample

log = logging.getLogger(__name__)

# How often the scheduler runs ``ThermalRecorder.record``: the dense cadence,
# because every run inside a dense window writes a sample.
RECORD_JOB_INTERVAL_S = DENSE_SAMPLE_INTERVAL_MIN * 60

# The recorder job runs every RECORD_JOB_INTERVAL_S. APScheduler fires it a
# few milliseconds either side of the minute, so a sparse sample is due once
# the gap is within this slack of the interval; without it a run landing at
# 4 min 59.9 s would push the sample to the 6-minute run.
_SPARSE_SLACK = timedelta(seconds=30)

# Outside-temperature plausibility band (°F). The engine's ambient guard
# (#636, 35–110°F) is an INDOOR band and would reject every real winter
# reading, so outdoor readings get their own, wider band: anything outside it
# (or not a finite number) is a sensor fault. A rejected reading is stored as
# NULL — the row is kept, because the room temperature is still good data.
OUTSIDE_PLAUSIBLE_MIN_F = -80.0
OUTSIDE_PLAUSIBLE_MAX_F = 140.0

# hvac_mode stored when the thermostat is not in the HA state cache.
HVAC_MODE_UNKNOWN = "unknown"


def plausible_outside_f(value: float | None) -> float | None:
    """The outside reading, or None when missing or implausible."""
    if value is None or not math.isfinite(value):
        return None
    if value < OUTSIDE_PLAUSIBLE_MIN_F or value > OUTSIDE_PLAUSIBLE_MAX_F:
        return None
    return value


def sample_phase(
    *,
    cycle_open: bool,
    in_cycle: bool,
    vent_open: bool,
    fan_run_open: bool,
    in_tail: bool,
) -> SamplePhase:
    """What a room is doing, from the thermostat's state and the room's place in it."""
    if cycle_open:
        if not in_cycle:
            return SamplePhase.OUT
        return SamplePhase.CALLING if vent_open else SamplePhase.SERVED
    if fan_run_open:
        return SamplePhase.FAN_ONLY
    if in_tail:
        return SamplePhase.POST
    return SamplePhase.IDLE


class ThermalRecorder:
    """Writes one background sample per room per due thermostat.

    Call ``record`` once a minute. It is safe to call more often: a thermostat
    outside its dense window is sampled only every ``SPARSE_SAMPLE_INTERVAL_MIN``.
    """

    def __init__(self, ha: HAClient) -> None:
        self._ha = ha
        # thermostat_entity_id → when it was last sampled (sparse spacing only).
        self._last_sample_at: dict[str, datetime] = {}

    async def record(
        self,
        conn: aiosqlite.Connection,
        engines: Mapping[str, CycleEngine],
        vent_ctrl: VentController,
        now: datetime | None = None,
    ) -> int:
        """Sample every due thermostat; returns the number of rows written.

        One thermostat's failure is logged and does not stop the others.
        """
        now = now or datetime.now(UTC)
        for tid in list(self._last_sample_at):
            if tid not in engines:
                del self._last_sample_at[tid]
        written = 0
        for tid, engine in engines.items():
            try:
                written += await self._record_thermostat(conn, tid, engine, vent_ctrl, now)
            except Exception:
                log.exception("Failed to record thermal samples for %s", tid)
        return written

    async def _dense_window(
        self, conn: aiosqlite.Connection, tid: str, now: datetime
    ) -> tuple[str | None, bool, bool]:
        """``(open cycle id, fan run open, in the post tail)`` for a thermostat."""
        open_cycles = await db.get_open_cycle_logs(conn, tid)
        cycle_id = open_cycles[0].id if open_cycles else None
        fan_run_open = bool(await db.get_open_fan_runs(conn, tid))
        ends = [
            end
            for end in (
                await db.get_latest_cycle_end(conn, tid),
                await db.get_latest_fan_run_end(conn, tid),
            )
            if end is not None
        ]
        in_tail = bool(ends) and now - max(ends) <= timedelta(minutes=DENSE_SAMPLE_TAIL_MIN)
        return cycle_id, fan_run_open, in_tail

    def _sparse_due(self, tid: str, now: datetime) -> bool:
        last = self._last_sample_at.get(tid)
        if last is None:
            return True
        return now - last >= timedelta(minutes=SPARSE_SAMPLE_INTERVAL_MIN) - _SPARSE_SLACK

    async def _record_thermostat(
        self,
        conn: aiosqlite.Connection,
        tid: str,
        engine: CycleEngine,
        vent_ctrl: VentController,
        now: datetime,
    ) -> int:
        cycle_id, fan_run_open, in_tail = await self._dense_window(conn, tid, now)
        dense = cycle_id is not None or fan_run_open or in_tail
        if not dense and not self._sparse_due(tid, now):
            return 0
        self._last_sample_at[tid] = now

        in_cycle: set[str] = set()
        if cycle_id is not None:
            # Every room with a row in the open cycle is part of it, overflow
            # rooms (#254) included: their vent is open on the cycle's air.
            in_cycle = {rcs.room_id for rcs in await db.get_room_cycle_states(conn, cycle_id)}

        rooms = await db.get_rooms_for_thermostat(conn, tid)
        # The engine's sensor map is what the next tick will load anyway;
        # loading it here means a room added since the last tick is sampled too.
        await engine.load_room_sensors(conn, [r.id for r in rooms])
        thermo_state = self._ha.get_state(tid)
        hvac_mode = str(thermo_state.get("state")) if thermo_state else HVAC_MODE_UNKNOWN
        # The same reading the engine uses for its own outside-temperature
        # decisions, with an outdoor plausibility check on top.
        outside = plausible_outside_f(await engine._read_outside_temp(conn))

        samples: list[ThermalSample] = []
        for room in rooms:
            sample = await self._room_sample(
                conn,
                room,
                engine,
                vent_ctrl,
                now=now,
                outside=outside,
                hvac_mode=hvac_mode,
                cycle_id=cycle_id,
                in_cycle=room.id in in_cycle,
                fan_run_open=fan_run_open,
                in_tail=in_tail,
            )
            if sample is not None:
                samples.append(sample)
        if samples:
            await db.insert_room_thermal_samples(conn, samples)
        return len(samples)

    async def _room_sample(
        self,
        conn: aiosqlite.Connection,
        room: Room,
        engine: CycleEngine,
        vent_ctrl: VentController,
        *,
        now: datetime,
        outside: float | None,
        hvac_mode: str,
        cycle_id: str | None,
        in_cycle: bool,
        fan_run_open: bool,
        in_tail: bool,
    ) -> ThermalSample | None:
        # The engine's room average BEFORE temp_offset. refresh=False reads the
        # thermostat-probe answer the last tick accepted, so the recorder can
        # never advance the #636 rate-of-change window the control loop uses.
        raw = engine._get_avg_temp(room, refresh=False)
        if raw is None:
            return None  # no fresh temperature sensor: nothing to learn from
        vents = await db.get_room_vents(conn, room.id)
        # Open when any vent passes air, judged per control method as the
        # vent controller does (#425). A room with no smart vent has only
        # passive registers, which are always open.
        vent_open = any(vent_ctrl._is_open(v) for v in vents) if vents else True
        return ThermalSample(
            room_id=room.id,
            thermostat_entity_id=room.thermostat_entity_id,
            ts=now,
            raw_temp=raw,
            temp_offset=room.temp_offset,
            outside_temp=outside,
            vent_open=vent_open,
            hvac_mode=hvac_mode,
            phase=sample_phase(
                cycle_open=cycle_id is not None,
                in_cycle=in_cycle,
                vent_open=vent_open,
                fan_run_open=fan_run_open,
                in_tail=in_tail,
            ),
            cycle_id=cycle_id,
        )
