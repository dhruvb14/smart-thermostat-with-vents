# SPDX-License-Identifier: AGPL-3.0-or-later
"""Adaptive vent control in ``cycle_engine.py`` (Issue #808), branch by branch.

The end-to-end behaviour is pinned by ``integration/test_adaptive_scenarios.py``
and ``integration/test_adaptive_engine.py`` (the room simulator driving the
real engine). This file pins each decision the engine makes with adaptive
control on, with a real in-memory DB and a small fake of HA's cover states, so
every branch has a test that says what it is for: heating and cooling, the
skip-or-ride-along decision and its bring-back, the end-of-cycle check, the
minimum-runtime hold's airflow floor and its reopen order, a restore from the
DB, a missing outside reading and an empty open-rate bucket.

Every temperature is °F (corrected = average + temp_offset); nothing converts.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest

from backend import db
from backend.adaptive import predictor
from backend.adaptive.thermal import CycleType, Fitted, RoomThermalModel
from backend.engine.cycle_engine import (
    ADAPTIVE_BRING_BACK_ACTION,
    ADAPTIVE_CLOSE_REASON,
    ADAPTIVE_END_REOPEN_ACTION,
    CycleEngine,
    CycleState,
    _calling_estimate,
    _LeftOut,
    _slope_per_min,
)
from backend.engine.room_manager import ActiveRoom
from backend.engine.vent_controller import VentController
from backend.models import CycleLog, Room, RoomCycleState, RoomVent, ThermostatConfig

THERMO = "climate.upstairs"
T0 = datetime(2027, 1, 13, 12, 0, tzinfo=UTC)


def _const(v: float) -> Fitted:
    return Fitted(median=v, points=30)


def _model(
    room_id: str,
    cycle_type: CycleType = CycleType.COOL,
    *,
    delay: float = 5.0,
    rate: float = 0.2,
    carry: float = 0.5,
    leak: float = 0.05,
    idle_k: float = 0.04,
    ready: bool = True,
    rate_points: int = 30,
) -> RoomThermalModel:
    return RoomThermalModel(
        room_id=room_id,
        cycle_type=cycle_type,
        delay_min=delay,
        open_rate={b: Fitted(median=rate, points=rate_points) for b in (0, 1, 2)},
        carry_over=_const(carry),
        leak=_const(leak),
        idle_drift=Fitted(median=0.0, slope=idle_k, intercept=0.0, points=100),
        cycles_used=20,
        days_used=14.0,
        ready=ready,
    )


class Rig:
    """An engine on a real in-memory DB, with rooms, vents and covers."""

    def __init__(self, conn: aiosqlite.Connection, *, logger: bool = True) -> None:
        self.conn = conn
        self.covers: dict[str, str] = {}
        self.temps: dict[str, float | None] = {}
        self.rooms: dict[str, Room] = {}
        ha = MagicMock()
        ha.ha_temp_unit = "F"
        ha.dev_mode = False

        def get_state(eid: str):
            if eid in self.covers:
                return {"state": self.covers[eid], "attributes": {}}
            return {"state": "cool", "attributes": {"current_temperature": 70.0}}

        async def open_cover(eid: str) -> None:
            self.covers[eid] = "open"

        async def close_cover(eid: str) -> None:
            self.covers[eid] = "closed"

        ha.get_state.side_effect = get_state
        ha.get_numeric_state.return_value = None
        ha.open_cover = AsyncMock(side_effect=open_cover)
        ha.close_cover = AsyncMock(side_effect=close_cover)
        ha.set_thermostat_temperature = AsyncMock()
        self.ha = ha
        self.logger = AsyncMock() if logger else None
        self.eng = CycleEngine(
            thermostat_entity_id=THERMO,
            ha=ha,
            vent_ctrl=VentController(ha),
            event_logger=self.logger,
            get_enabled=lambda: True,
            get_vacation_mode=lambda: False,
        )

        def _avg(room: Room, *, refresh: bool = True) -> float | None:
            return self.temps.get(room.id)

        self.eng._get_avg_temp = _avg  # type: ignore[method-assign]

    async def add_room(self, name: str, temp: float | None, *, adaptive: bool = True) -> Room:
        room = Room.create(name=name, thermostat_entity_id=THERMO)
        room.adaptive_vent_enabled = adaptive
        await db.upsert_room(self.conn, room)
        vent = RoomVent.create(room_id=room.id, entity_id=f"cover.{name.replace(' ', '_')}")
        await db.add_room_vent(self.conn, vent)
        self.covers[vent.entity_id] = "open"
        self.temps[room.id] = temp
        self.rooms[room.id] = room
        return room

    def vent(self, room: Room) -> str:
        return f"cover.{room.name.replace(' ', '_')}"

    async def tc(self, **kw) -> ThermostatConfig:
        fields = {
            "thermostat_entity_id": THERMO,
            "adaptive_vent_enabled": True,
            "has_bypass_damper": True,
            "deadband": 2.0,
            "min_cycle_runtime_min": 10,
            **kw,
        }
        tc = ThermostatConfig(**fields)
        await db.upsert_thermostat_config(self.conn, tc)
        return tc

    async def start(
        self, mode: str, members: dict[str, float], *, started: datetime | None = None
    ) -> None:
        """A running cycle with *members* (room id → target) open."""
        log_ = CycleLog.create(thermostat_entity_id=THERMO, mode=mode, rooms_json="{}")
        log_.started_at = started or datetime.now(UTC) - timedelta(minutes=20)
        await db.insert_cycle_log(self.conn, log_)
        e = self.eng
        e._cycle_log = log_
        e._cycle_mode = mode
        e._state = CycleState.RUNNING
        for rid, target in members.items():
            room = self.rooms[rid]
            e._active_rooms[rid] = ActiveRoom(room=room, target_temp=target, source="schedule")
            rcs = RoomCycleState(cycle_id=log_.id, room_id=rid, target_temp=target)
            await db.upsert_room_cycle_state(self.conn, rcs)
            e._room_cycle_states[rid] = rcs
            e._room_vents[rid] = await db.get_room_vents(self.conn, rid)

    def models(self, **by_room: RoomThermalModel | list[RoomThermalModel]) -> None:
        self.eng._adaptive_models = {}
        for rid, ms in by_room.items():
            ms = ms if isinstance(ms, list) else [ms]
            self.eng._adaptive_models[rid] = {m.cycle_type: m for m in ms}

    def log(self) -> CycleLog:
        """The running cycle's log row (every caller starts a cycle first)."""
        assert self.eng._cycle_log is not None
        return self.eng._cycle_log

    def close(self, room: Room, minutes_ago: float = 3.0) -> RoomCycleState:
        rcs = self.eng._room_cycle_states[room.id]
        rcs.vent_closed_at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
        self.covers[self.vent(room)] = "closed"
        return rcs

    def messages(self) -> list[str]:
        assert self.logger is not None
        return [c.args[2] for c in self.logger.log.call_args_list]


@pytest.fixture
async def conn():
    c = await aiosqlite.connect(":memory:")
    c.row_factory = aiosqlite.Row
    await db.init_db(c)
    yield c
    await c.close()


@pytest.fixture
async def rig(conn) -> Rig:
    return Rig(conn)


# ----------------------------------------------------------------------
# Pure helpers
# ----------------------------------------------------------------------


class TestSlopePerMin:
    def test_fewer_than_two_points_has_no_slope(self) -> None:
        assert _slope_per_min([]) == (None, 0.0)
        assert _slope_per_min([(T0, 70.0)]) == (None, 0.0)

    def test_points_at_one_instant_have_no_slope(self) -> None:
        assert _slope_per_min([(T0, 70.0), (T0, 71.0)]) == (None, 0.0)

    def test_least_squares_slope_per_minute_and_span(self) -> None:
        pts = [(T0 + timedelta(minutes=m), 72.0 - 0.2 * m) for m in range(6)]
        slope, span = _slope_per_min(pts)
        assert slope == pytest.approx(-0.2)
        assert span == pytest.approx(5.0)


class TestCallingEstimate:
    def test_learned_rate_with_the_delay_still_to_come_folded_in(self) -> None:
        m = _model("r", delay=5.0, rate=0.2)
        distance, rate = _calling_estimate(
            m,
            distance=2.0,
            other_open_vents=1,
            outside_gap=None,
            observed=None,
            span_min=0.0,
            minutes_open=2.0,
        )
        assert rate == pytest.approx(0.2)
        # 3 min of delay left at 0.2°F/min adds 0.6°F: 2.6 / 0.2 = 13 min.
        assert distance == pytest.approx(2.6)

    def test_live_rate_replaces_the_learned_one_after_enough_samples(self) -> None:
        m = _model("r", delay=1.0, rate=0.2)
        _d, rate = _calling_estimate(
            m,
            distance=2.0,
            other_open_vents=5,  # 2+ bucket
            outside_gap=None,
            observed=0.3,
            span_min=4.0,
            minutes_open=10.0,
        )
        assert rate == pytest.approx(0.3)

    def test_empty_rate_bucket_is_unknown_until_observed(self) -> None:
        """points == 0 means nothing was learned: not a rate of 0."""
        m = _model("r", rate=0.0, rate_points=0)
        assert _calling_estimate(
            m,
            distance=2.0,
            other_open_vents=0,
            outside_gap=None,
            observed=0.25,
            span_min=3.9,
            minutes_open=10.0,
        ) == (2.0, None)
        assert _calling_estimate(
            m,
            distance=2.0,
            other_open_vents=0,
            outside_gap=None,
            observed=0.25,
            span_min=4.0,
            minutes_open=10.0,
        ) == (2.0, 0.25)

    def test_a_learned_zero_rate_is_not_learned_yet(self) -> None:
        """Issue #836: a 2+ bucket that learned 0 from real points.

        Before, a 0.01°F/min reading after 4 min was used unclamped: 2°F / 0.01
        = 200 minutes for the other rooms to cover in leak, so their early
        close hit the 3°F cap. Now it is unknown, like an empty bucket, and
        the learned delay is not folded in.
        """
        m = _model("r", delay=5.0, rate=0.0, rate_points=4)
        kwargs: dict[str, Any] = {"distance": 2.0, "other_open_vents": 2, "outside_gap": None}
        assert _calling_estimate(m, **kwargs, observed=None, span_min=0.0, minutes_open=0.0) == (
            2.0,
            None,
        )
        assert _calling_estimate(m, **kwargs, observed=0.01, span_min=6.0, minutes_open=6.0) == (
            2.0,
            None,
        )
        # Exactly the floor (0.02°F/min) counts: 2 / 0.02 = 100 minutes.
        assert _calling_estimate(m, **kwargs, observed=0.02, span_min=4.0, minutes_open=4.0) == (
            2.0,
            0.02,
        )
        # A real observed rate still counts, with no delay added.
        assert _calling_estimate(m, **kwargs, observed=0.1, span_min=4.0, minutes_open=4.0) == (
            2.0,
            0.1,
        )

    def test_a_learned_zero_rate_leaves_the_others_remaining_unknown(self) -> None:
        """So the other open rooms use 0 remaining minutes: carry-over only."""
        slow = _model("slow", rate=0.0, rate_points=4)
        fast = _model("fast", rate=0.2)
        rooms = [
            _calling_estimate(
                slow,
                distance=2.0,
                other_open_vents=2,
                outside_gap=None,
                observed=0.01,
                span_min=6.0,
                minutes_open=6.0,
            ),
            _calling_estimate(
                fast,
                distance=1.0,
                other_open_vents=2,
                outside_gap=None,
                observed=None,
                span_min=0.0,
                minutes_open=10.0,
            ),
        ]
        remaining = predictor.others_remaining(rooms)
        assert remaining is None
        margin = predictor.early_close_margin(
            fast, others_remaining_min=remaining, post_cycle_fan_min=0.0, outside_gap=None
        )
        # Carry-over 0.5 alone, far under the 3°F cap the old path reached.
        assert margin == pytest.approx(0.5)

    def test_no_model_and_no_samples_is_unknown(self) -> None:
        assert _calling_estimate(
            None,
            distance=1.0,
            other_open_vents=0,
            outside_gap=None,
            observed=None,
            span_min=0.0,
            minutes_open=0.0,
        ) == (1.0, None)

    def test_a_room_at_target_keeps_its_distance(self) -> None:
        m = _model("r", delay=5.0)
        assert _calling_estimate(
            m,
            distance=-0.2,
            other_open_vents=0,
            outside_gap=None,
            observed=None,
            span_min=0.0,
            minutes_open=0.0,
        ) == (-0.2, pytest.approx(0.2))


# ----------------------------------------------------------------------
# Loading models, the public margin, small helpers
# ----------------------------------------------------------------------


class TestLoadModels:
    async def test_thermostat_switch_off_reads_nothing(self, rig: Rig, conn) -> None:
        room = await rig.add_room("office", 70.0)
        await db.upsert_room_thermal_model(conn, _model(room.id))
        tc = ThermostatConfig(thermostat_entity_id=THERMO, adaptive_vent_enabled=False)
        ar = {room.id: ActiveRoom(room=room, target_temp=68.0, source="schedule")}
        rig.eng._adaptive_models = {"stale": {}}
        await rig.eng._load_adaptive_models(conn, tc, ar, 45.0)
        assert rig.eng._adaptive_models == {}
        assert rig.eng._adaptive_outside == 45.0

    async def test_vacation_cycle_never_uses_adaptive(self, rig: Rig, conn) -> None:
        room = await rig.add_room("office", 70.0)
        await db.upsert_room_thermal_model(conn, _model(room.id))
        rig.eng._vacation_cycle = True
        ar = {room.id: ActiveRoom(room=room, target_temp=68.0, source="safety")}
        await rig.eng._load_adaptive_models(conn, await rig.tc(), ar, 45.0)
        assert rig.eng._adaptive_models == {}

    async def test_only_switched_on_rooms_with_a_ready_type(self, rig: Rig, conn) -> None:
        ready = await rig.add_room("main bedroom", 70.0)
        learning = await rig.add_room("back bedroom", 70.0)
        off = await rig.add_room("office", 70.0, adaptive=False)
        member = await rig.add_room("den", 70.0)
        await db.upsert_room_thermal_model(conn, _model(ready.id, CycleType.COOL))
        await db.upsert_room_thermal_model(conn, _model(ready.id, CycleType.HEAT, ready=False))
        await db.upsert_room_thermal_model(conn, _model(learning.id, ready=False))
        await db.upsert_room_thermal_model(conn, _model(off.id))
        await db.upsert_room_thermal_model(conn, _model(member.id, CycleType.HEAT))
        # A cycle member not in this tick's map still counts (it is in the cycle).
        rig.eng._active_rooms[member.id] = ActiveRoom(room=member, target_temp=68, source="x")
        new = {
            r.id: ActiveRoom(room=r, target_temp=68.0, source="schedule")
            for r in (ready, learning, off)
        }
        await rig.eng._load_adaptive_models(conn, await rig.tc(), new, None)
        assert set(rig.eng._adaptive_models) == {ready.id, member.id}
        assert set(rig.eng._adaptive_models[ready.id]) == {CycleType.COOL}
        assert set(rig.eng._adaptive_models[member.id]) == {CycleType.HEAT}


class TestSmallHelpers:
    async def test_adaptive_margin_needs_a_running_cycle_of_that_type(self, rig: Rig) -> None:
        room = await rig.add_room("office", 70.0)
        rig.eng._adaptive_margins[room.id] = 1.2
        assert rig.eng.adaptive_margin(room.id) is None  # idle
        await rig.start("cooling", {room.id: 68.0})
        rig.eng._adaptive_margins[room.id] = 1.2
        assert rig.eng.adaptive_margin(room.id) == 1.2
        assert rig.eng.adaptive_margin(room.id, CycleType.COOL) == 1.2
        assert rig.eng.adaptive_margin(room.id, CycleType.HEAT) is None
        assert rig.eng.adaptive_margin("other") is None

    def test_model_lookup_without_a_cycle_type(self, rig: Rig) -> None:
        rig.models(r=_model("r"))
        assert rig.eng._adaptive_model("r", None) is None
        assert rig.eng._adaptive_model("r", CycleType.COOL) is not None
        assert rig.eng._adaptive_model("r", CycleType.HEAT) is None

    def test_post_cycle_fan_minutes_by_type(self) -> None:
        tc = ThermostatConfig(
            thermostat_entity_id=THERMO, fan_purge_heat_min=3, fan_purge_cool_min=7
        )
        assert CycleEngine._post_cycle_fan_min(tc, CycleType.HEAT) == 3.0
        assert CycleEngine._post_cycle_fan_min(tc, CycleType.COOL) == 7.0

    def test_gap_without_outside_is_none(self, rig: Rig) -> None:
        rig.eng._adaptive_outside = None
        assert rig.eng._adaptive_gap(70.0) is None
        rig.eng._adaptive_outside = 45.0
        assert rig.eng._adaptive_gap(70.0) == -25.0

    async def test_vent_event_failure_is_swallowed(self, rig: Rig, conn, monkeypatch, caplog):
        room = await rig.add_room("office", 70.0)
        await rig.start("cooling", {room.id: 68.0})
        monkeypatch.setattr(db, "insert_cycle_vent_event", AsyncMock(side_effect=RuntimeError))
        with caplog.at_level("DEBUG", logger="backend.engine.cycle_engine"):
            await rig.eng._record_room_vent_events(conn, room.id, "some_action", "why")
        assert "Failed to record some_action event" in caplog.text


# ----------------------------------------------------------------------
# Estimates and margins (steps 1–2)
# ----------------------------------------------------------------------


class TestEstimatesAndMargin:
    async def test_estimates_skip_closed_missing_and_unread_rooms(self, rig: Rig, conn) -> None:
        a = await rig.add_room("main bedroom", 71.0)
        b = await rig.add_room("back bedroom", 70.0)
        c = await rig.add_room("office", None)
        d = await rig.add_room("den", 70.0)
        await rig.start("cooling", {a.id: 68.0, b.id: 68.0, c.id: 68.0, d.id: 68.0})
        rig.close(b)
        del rig.eng._room_cycle_states[d.id]  # a half-joined room (#427)
        rig.models(**{a.id: _model(a.id, delay=2.0, rate=0.2)})
        est = await rig.eng._adaptive_estimates(conn, CycleType.COOL, [])
        assert set(est) == {a.id}
        # Past its 2-minute delay with no samples: the learned rate, no delay left.
        assert est[a.id] == (pytest.approx(3.0), pytest.approx(0.2))

    async def test_observed_rate_comes_from_the_cycle_samples(self, rig: Rig, conn) -> None:
        a = await rig.add_room("main bedroom", 71.0)
        now = datetime.now(UTC)
        await rig.start("cooling", {a.id: 68.0}, started=now - timedelta(minutes=12))
        rig.models(**{a.id: _model(a.id, delay=2.0, rate=0.2)})
        for m in range(12):
            await db.insert_cycle_temp_sample(
                conn,
                rig.log().id,
                a.id,
                now - timedelta(minutes=11 - m),
                73.0 - 0.25 * m if m else None,
                None,
                None,
            )
        est = await rig.eng._adaptive_estimates(conn, CycleType.COOL, [])
        # Observed 0.25°F/min, inside the 0.5–2× clamp of the learned 0.2.
        assert est[a.id][1] == pytest.approx(0.25)

    async def test_margin_is_zero_before_the_delay(self, rig: Rig) -> None:
        a = await rig.add_room("back bedroom", 70.0)
        await rig.start("cooling", {a.id: 68.0}, started=datetime.now(UTC) - timedelta(minutes=2))
        tc = await rig.tc()
        m = _model(a.id, delay=5.0)
        rcs = rig.eng._room_cycle_states[a.id]
        assert rig.eng._adaptive_margin_now(a.id, rcs, m, CycleType.COOL, tc, 70.0, {}) == 0.0

    async def test_margin_counts_the_others_and_the_fan_purge(self, rig: Rig) -> None:
        a = await rig.add_room("back bedroom", 70.0)
        b = await rig.add_room("main bedroom", 71.0)
        c = await rig.add_room("office", 71.0)
        await rig.start("cooling", {a.id: 68.0, b.id: 68.0, c.id: 68.0})
        rig.close(c)
        tc = await rig.tc(fan_purge_cool_min=4)
        m = _model(a.id, carry=0.5, leak=0.05)
        est: dict[str, tuple[float, float | None]] = {
            a.id: (2.0, 0.2),
            b.id: (3.0, 0.2),
            c.id: (9.0, 0.1),
        }
        rcs = rig.eng._room_cycle_states[a.id]
        margin = rig.eng._adaptive_margin_now(a.id, rcs, m, CycleType.COOL, tc, 70.0, est)
        # b needs 15 min (c is closed and does not count): 0.5 + 0.05 × (15 + 4).
        assert margin == pytest.approx(0.5 + 0.05 * 19)

    async def test_reopened_room_closes_on_carry_over_only(self, rig: Rig) -> None:
        a = await rig.add_room("back bedroom", 70.0)
        await rig.start("cooling", {a.id: 68.0})
        tc = await rig.tc(fan_purge_cool_min=4)
        m = _model(a.id, delay=5.0, carry=0.5, leak=0.05)
        rig.eng._adaptive_end_reopened.add(a.id)
        rcs = rig.eng._room_cycle_states[a.id]
        rig.eng._adaptive_opened_at[a.id] = datetime.now(UTC) - timedelta(minutes=1)
        assert rig.eng._adaptive_margin_now(a.id, rcs, m, CycleType.COOL, tc, 70, {}) == 0.0
        rig.eng._adaptive_opened_at[a.id] = datetime.now(UTC) - timedelta(minutes=6)
        est: dict[str, tuple[float, float | None]] = {"other": (5.0, 0.1)}
        assert rig.eng._adaptive_margin_now(
            a.id, rcs, m, CycleType.COOL, tc, 70, est
        ) == pytest.approx(0.5)


# ----------------------------------------------------------------------
# The close decision in _monitor_rooms (steps 1 and 3)
# ----------------------------------------------------------------------


class TestMonitorRooms:
    async def test_cooling_room_closes_early_and_says_so(self, rig: Rig, conn) -> None:
        a = await rig.add_room("back bedroom", 69.0)
        b = await rig.add_room("main bedroom", 72.0)
        await rig.start("cooling", {a.id: 68.0, b.id: 68.0})
        await rig.tc(fan_purge_cool_min=0)
        rig.models(
            **{a.id: _model(a.id, delay=1, carry=0.6, leak=0.05), b.id: _model(b.id, delay=1)}
        )
        rig.eng._adaptive_outside = 45.0
        await rig.eng._monitor_rooms(conn, "cooling")
        rcs = rig.eng._room_cycle_states[a.id]
        assert rcs.vent_closed_at is not None
        assert rig.covers[rig.vent(a)] == "closed"
        assert rig.eng._adaptive_early_closed == {a.id}
        # b needs 4°F at 0.2 = 20 min; margin 0.6 + 0.05 × 20 = 1.6 ≥ 1.0 short.
        assert rig.eng._adaptive_margins[a.id] == pytest.approx(1.6)
        events = await db.get_cycle_vent_events(conn, rig.log().id)
        assert events[-1].action == "closed_reached_target"
        assert (events[-1].reason or "").startswith(
            f"{ADAPTIVE_CLOSE_REASON}: avg=69.0 target=68.0"
        )
        assert "Closed back bedroom vent 1.0°F early (carry-over 0.6, leak 1.0)" in rig.messages()
        assert rig.eng.cycle_state == CycleState.RUNNING

    async def test_heating_room_closes_early(self, rig: Rig, conn) -> None:
        a = await rig.add_room("office", 67.5)
        b = await rig.add_room("den", 64.0)
        await rig.start("heating", {a.id: 68.0, b.id: 68.0})
        await rig.tc()
        rig.models(
            **{
                a.id: _model(a.id, CycleType.HEAT, delay=1, carry=0.5, leak=0.0),
                b.id: _model(b.id, CycleType.HEAT, delay=1),
            }
        )
        await rig.eng._monitor_rooms(conn, "heating")
        assert rig.eng._adaptive_early_closed == {a.id}

    async def test_a_room_outside_its_margin_stays_open(self, rig: Rig, conn) -> None:
        a = await rig.add_room("back bedroom", 70.0)
        await rig.start("cooling", {a.id: 68.0})
        await rig.tc()
        rig.models(**{a.id: _model(a.id, delay=1, carry=0.5, leak=0.0)})
        await rig.eng._monitor_rooms(conn, "cooling")
        assert rig.eng._room_cycle_states[a.id].vent_closed_at is None
        assert rig.eng._adaptive_margins[a.id] == pytest.approx(0.5)

    async def test_a_close_at_target_clears_an_earlier_early_close(self, rig: Rig, conn) -> None:
        """A room the watchdog reopened after an early close, closing at target."""
        a = await rig.add_room("back bedroom", 67.9)
        b = await rig.add_room("main bedroom", 72.0)
        await rig.start("cooling", {a.id: 68.0, b.id: 68.0})
        await rig.tc()
        rig.models(**{a.id: _model(a.id, delay=1)})
        rig.eng._adaptive_early_closed.add(a.id)
        await rig.eng._monitor_rooms(conn, "cooling")
        assert rig.eng._room_cycle_states[a.id].vent_closed_at is not None
        assert rig.eng._adaptive_early_closed == set()
        assert any("reached target" in m for m in rig.messages())

    async def test_adaptive_served_room_is_not_drift_reopened(self, rig: Rig, conn) -> None:
        """#86/#423's deadband reopen is replaced by the end-of-cycle check."""
        a = await rig.add_room("back bedroom", 71.0)  # 3°F short, past a 2°F band
        b = await rig.add_room("main bedroom", 72.0)
        await rig.start("cooling", {a.id: 68.0, b.id: 68.0})
        await rig.tc()
        rig.close(a)
        rig.models(**{a.id: _model(a.id, delay=1)})
        await rig.eng._monitor_rooms(conn, "cooling")
        assert rig.eng._room_cycle_states[a.id].vent_closed_at is not None
        assert rig.covers[rig.vent(a)] == "closed"

    async def test_non_adaptive_served_room_still_drift_reopens(self, rig: Rig, conn) -> None:
        a = await rig.add_room("back bedroom", 71.0)
        b = await rig.add_room("main bedroom", 72.0)
        await rig.start("cooling", {a.id: 68.0, b.id: 68.0})
        await rig.tc()
        rig.close(a)
        rig.models(**{b.id: _model(b.id, delay=1)})
        await rig.eng._monitor_rooms(conn, "cooling")
        assert rig.eng._room_cycle_states[a.id].vent_closed_at is None

    async def test_end_check_reopens_a_short_room_instead_of_ending(self, rig, conn) -> None:
        a = await rig.add_room("back bedroom", 69.5)
        b = await rig.add_room("main bedroom", 67.9)
        await rig.start("cooling", {a.id: 68.0, b.id: 68.0})
        await rig.tc(fan_purge_cool_min=0)
        rig.models(**{a.id: _model(a.id, delay=1, carry=0.5, leak=0.0)})
        rig.close(a, minutes_ago=7)  # carry-over all landed: 1.5°F short
        rig.eng._adaptive_early_closed.add(a.id)
        await rig.eng._monitor_rooms(conn, "cooling")
        assert rig.eng.cycle_state == CycleState.RUNNING
        assert rig.eng._room_cycle_states[a.id].vent_closed_at is None
        assert rig.covers[rig.vent(a)] == "open"
        assert rig.eng._adaptive_end_reopened == {a.id}
        events = await db.get_cycle_vent_events(conn, rig.log().id)
        assert [e.action for e in events][-1] == ADAPTIVE_END_REOPEN_ACTION
        assert "Reopened back bedroom: would finish 1.5°F short of target" in rig.messages()

    async def test_end_check_lets_the_cycle_end_when_nobody_is_short(self, rig, conn) -> None:
        a = await rig.add_room("back bedroom", 68.3)
        b = await rig.add_room("main bedroom", 67.9)
        await rig.start("cooling", {a.id: 68.0, b.id: 68.0})
        await rig.tc(fan_purge_cool_min=0)
        rig.models(**{a.id: _model(a.id, delay=1, carry=0.5, leak=0.0)})
        rig.close(a, minutes_ago=7)
        rig.eng._adaptive_early_closed.add(a.id)
        await rig.eng._monitor_rooms(conn, "cooling")
        assert rig.eng.cycle_state == CycleState.IDLE
        assert rig.eng._adaptive_early_closed == set(), "reset at the cycle's end"


class TestEndCheckSkips:
    async def test_rooms_it_cannot_judge_are_left_alone(self, rig: Rig, conn) -> None:
        gone = await rig.add_room("gone", 70.0)
        unread = await rig.add_room("unread", None)
        opened = await rig.add_room("opened", 70.0)
        nomodel = await rig.add_room("nomodel", 70.0)
        once = await rig.add_room("once", 70.0)
        await rig.start(
            "cooling", {unread.id: 68.0, opened.id: 68.0, nomodel.id: 68.0, once.id: 68.0}
        )
        tc = await rig.tc()
        for r in (unread, nomodel, once):
            rig.close(r)
        rig.models(**{r.id: _model(r.id) for r in (gone, unread, opened, once)})
        rig.eng._adaptive_early_closed = {r.id for r in (gone, unread, opened, nomodel, once)}
        rig.eng._adaptive_end_reopened = {once.id}
        assert await rig.eng._adaptive_end_check(conn, "cooling", tc) == []
        assert await rig.eng._adaptive_end_check(conn, "off", tc) == []

    async def test_nothing_early_closed_is_a_no_op(self, rig: Rig, conn) -> None:
        assert await rig.eng._adaptive_end_check(conn, "cooling", await rig.tc()) == []

    async def test_logs_without_an_event_logger(self, conn) -> None:
        rig = Rig(conn, logger=False)
        a = await rig.add_room("back bedroom", 70.0)
        await rig.start("cooling", {a.id: 68.0})
        tc = await rig.tc()
        rig.models(**{a.id: _model(a.id)})
        rig.close(a, minutes_ago=10)
        rig.eng._adaptive_early_closed.add(a.id)
        assert await rig.eng._adaptive_end_check(conn, "cooling", tc) == ["back bedroom"]
        await rig.eng._log_adaptive_close(
            rig.eng._active_rooms[a.id],
            rig.eng._room_cycle_states[a.id],
            _model(a.id),
            CycleType.COOL,
            69.0,
            1.0,
        )
        await rig.eng._log_ride_along(rig.eng._active_rooms[a.id], "left_out", 68.5)


# ----------------------------------------------------------------------
# Minimum-runtime hold (step 5) and its release
# ----------------------------------------------------------------------


class TestMinRuntimeHold:
    async def _held(self, rig: Rig, *, bypass: bool, total: int | None = None) -> list[Room]:
        rooms = [await rig.add_room(n, 68.0) for n in ("back bedroom", "office", "den", "main")]
        await rig.start("cooling", {r.id: 68.0 for r in rooms}, started=datetime.now(UTC))
        await rig.tc(has_bypass_damper=bypass, total_vents_count=total)
        for r in rooms:
            rig.close(r)
        return rooms

    async def test_early_closed_rooms_stay_shut_with_a_bypass(self, rig: Rig, conn) -> None:
        back, office, den, main = await self._held(rig, bypass=True)
        rig.models(**{back.id: _model(back.id), office.id: _model(office.id)})
        rig.eng._adaptive_early_closed = {back.id, office.id, den.id}  # den: no model
        await rig.eng._enter_min_runtime_hold(conn)
        assert rig.covers[rig.vent(back)] == "closed"
        assert rig.covers[rig.vent(office)] == "closed"
        assert rig.covers[rig.vent(den)] == "open", "not adaptive now: today's hold"
        assert rig.covers[rig.vent(main)] == "open", "closed at target: today's hold"
        assert rig.eng._adaptive_early_closed == {back.id, office.id, den.id}

    async def test_floor_reopens_furthest_short_then_least_leaky(self, rig: Rig, conn) -> None:
        """4 smart vents of 4 and a floor of 3 open: after the room that closed at
        target reopens as today, two early-closed rooms must reopen too."""
        back, office, den, main = await self._held(rig, bypass=False, total=4)
        await rig.tc(has_bypass_damper=False, total_vents_count=4, min_open_vents_fraction=0.75)
        rig.temps.update({back.id: 69.5, office.id: 69.5, den.id: 70.0, main.id: 68.0})
        rig.models(
            **{
                back.id: _model(back.id, carry=0.1, leak=0.0),  # finishes 1.4 short
                office.id: _model(office.id, carry=0.0, leak=0.0),  # 1.5 short
                den.id: _model(den.id, carry=1.0, leak=0.02),  # 70 - 1.0 - 0.2: 0.8 short
            }
        )
        rig.eng._adaptive_early_closed = {back.id, office.id, den.id}
        for r in (back, office, den):
            rig.close(r, minutes_ago=0)
        await rig.eng._enter_min_runtime_hold(conn)
        opened = {r.name for r in (back, office, den, main) if rig.covers[rig.vent(r)] == "open"}
        assert opened == {"main", "office", "back bedroom"}, "furthest short first"
        assert rig.eng._adaptive_early_closed == {den.id}
        assert {office.id, back.id} <= set(rig.eng._adaptive_opened_at)
        events = await db.get_cycle_vent_events(conn, rig.log().id)
        floor = [e.room_id for e in events if "airflow floor" in (e.reason or "")]
        assert floor == [office.id, back.id]

    async def test_floor_ties_go_to_the_least_leaky_room(self, rig: Rig) -> None:
        back, office, den, _main = await self._held(rig, bypass=False, total=4)
        tc = await rig.tc(has_bypass_damper=False, total_vents_count=4)
        rig.temps.update({back.id: 69.5, office.id: 69.5, den.id: None})
        rig.eng._room_cycle_states[den.id].temp_at_end = 68.0  # judged at its close reading
        rig.close(back, minutes_ago=8)
        rig.close(office, minutes_ago=8)  # carry-over long landed: both 1.5 short
        rig.models(
            **{
                back.id: _model(back.id, carry=1.0, leak=0.0),
                office.id: _model(office.id, carry=0.2, leak=0.0),
                den.id: _model(den.id, carry=0.0, leak=0.0),
            }
        )
        order = sorted(
            [back.id, den.id, office.id],
            key=lambda rid: rig.eng._adaptive_floor_order(rid, CycleType.COOL, tc),
        )
        assert order == [office.id, back.id, den.id]

    async def test_floor_already_met_reopens_nothing(self, rig: Rig, conn) -> None:
        back, office, den, main = await self._held(rig, bypass=False, total=8)
        await rig.tc(has_bypass_damper=False, total_vents_count=8, min_open_vents_fraction=0.5)
        rig.models(**{back.id: _model(back.id)})
        rig.eng._adaptive_early_closed = {back.id}
        await rig.eng._enter_min_runtime_hold(conn)
        assert rig.covers[rig.vent(back)] == "closed"

    async def test_drift_release_skips_adaptive_rooms(self, rig: Rig) -> None:
        a = await rig.add_room("back bedroom", 71.0)
        b = await rig.add_room("main bedroom", 71.0)
        await rig.start("cooling", {a.id: 68.0, b.id: 68.0})
        tc = await rig.tc()
        rig.models(**{a.id: _model(a.id)})
        assert rig.eng._rooms_drifted_past_deadband("cooling", tc) == ["main bedroom"]

    async def test_hold_end_check_reopens_and_releases_the_hold(self, rig: Rig, conn) -> None:
        a = await rig.add_room("back bedroom", 69.5)
        b = await rig.add_room("main bedroom", 68.0)
        await rig.start("cooling", {a.id: 68.0, b.id: 68.0})
        await rig.tc(fan_purge_cool_min=0)
        rig.models(**{a.id: _model(a.id, delay=1, carry=0.0, leak=0.0)})
        rig.close(a, minutes_ago=8)
        rig.eng._adaptive_early_closed.add(a.id)
        rig.log().in_min_runtime_hold = True
        await rig.eng._monitor_rooms(conn, "cooling")
        assert rig.eng.cycle_state == CycleState.RUNNING
        assert rig.log().in_min_runtime_hold is False
        assert any("adaptive end-of-cycle check reopened back bedroom" in m for m in rig.messages())
        assert rig.covers[rig.vent(a)] == "open"

    async def test_floor_reopens_every_early_closed_room_if_it_must(self, rig, conn) -> None:
        back, office, den, main = await self._held(rig, bypass=False, total=4)
        await rig.tc(has_bypass_damper=False, total_vents_count=4, min_open_vents_fraction=1.0)
        rig.models(**{back.id: _model(back.id), office.id: _model(office.id)})
        rig.eng._adaptive_early_closed = {back.id, office.id}
        await rig.eng._enter_min_runtime_hold(conn)
        assert all(rig.covers[rig.vent(r)] == "open" for r in (back, office, den, main))
        assert rig.eng._adaptive_early_closed == set()


# ----------------------------------------------------------------------
# Ambient suppression is replaced for learned cycle types (step 4)
# ----------------------------------------------------------------------


class TestAmbientSuppressionBypass:
    def _room(self) -> Room:
        return Room.create(
            name="office",
            thermostat_entity_id=THERMO,
            ambient_suppression_enabled=True,
            ambient_suppression_mode="any_presence",
            ambient_suppression_deadband=4.0,
            ambient_suppression_min_differential=5.0,
        )

    def _vote(self, rig: Rig, room: Room, effective: float, outside: float) -> tuple[str, bool]:
        return rig.eng._suppression_vote(room, effective, 68.0, "presence", 2.0, outside, None)

    def test_learned_cooling_is_not_suppressed(self, rig: Rig) -> None:
        room = self._room()
        assert self._vote(rig, room, 71.0, 50.0) == ("off", True)
        rig.models(**{room.id: _model(room.id, CycleType.COOL)})
        assert self._vote(rig, room, 71.0, 50.0) == ("cool", False)
        # Heating is still learning: it keeps today's suppression.
        assert self._vote(rig, room, 65.0, 80.0) == ("off", True)

    def test_learned_heating_is_not_suppressed(self, rig: Rig) -> None:
        room = self._room()
        rig.models(**{room.id: _model(room.id, CycleType.HEAT)})
        assert self._vote(rig, room, 65.0, 80.0) == ("heat", False)
        assert self._vote(rig, room, 71.0, 50.0) == ("off", True)


# ----------------------------------------------------------------------
# Skip or ride along, and bring back (step 4)
# ----------------------------------------------------------------------


class TestRideAlong:
    async def _rooms(self, rig: Rig, *, near_temp: float = 68.5, near_leak: float = 0.1):
        calling = await rig.add_room("main bedroom", 72.0)
        near = await rig.add_room("back bedroom", near_temp)
        rig.models(
            **{
                calling.id: _model(calling.id, delay=3, rate=0.2),
                near.id: _model(near.id, delay=5, leak=near_leak, idle_k=0.04),
            }
        )
        rooms = {
            r.id: ActiveRoom(room=r, target_temp=68.0, source="schedule") for r in (calling, near)
        }
        return calling, near, rooms

    async def test_left_out_when_predicted_to_drift_to_target(self, rig: Rig, conn) -> None:
        calling, near, rooms = await self._rooms(rig)
        tc = await rig.tc(fan_purge_cool_min=5)
        out = await rig.eng._apply_adaptive_ride_along(conn, rooms, "cooling", tc, 43.0, {})
        assert set(out) == {calling.id}
        assert set(rig.eng._left_out) == {near.id}
        assert rig.messages() == [
            "Left back bedroom out of this cycle: predicted to drift to target"
        ]
        # Another idle tick (e.g. the off-time lockout deferred the start):
        # decided again, announced once.
        out = await rig.eng._apply_adaptive_ride_along(conn, rooms, "cooling", tc, 43.0, {})
        assert set(out) == {calling.id}
        assert len(rig.messages()) == 1

    async def test_rides_along_when_drift_will_not_get_it_there(self, rig: Rig, conn) -> None:
        calling, near, rooms = await self._rooms(rig, near_leak=0.0)
        tc = await rig.tc()
        # 85°F outside: idle drift warms it, away from the cooling target.
        out = await rig.eng._apply_adaptive_ride_along(conn, rooms, "cooling", tc, 85.0, {})
        assert set(out) == {calling.id, near.id}
        assert rig.eng._left_out == {}

    async def test_no_outside_reading_falls_back_to_todays_rules(self, rig: Rig, conn) -> None:
        _calling, near, rooms = await self._rooms(rig)
        out = await rig.eng._apply_adaptive_ride_along(
            conn, rooms, "cooling", await rig.tc(), None, {}
        )
        assert near.id in out

    async def test_unknown_calling_rate_means_ride_along(self, rig: Rig, conn) -> None:
        calling, near, rooms = await self._rooms(rig)
        del rig.eng._adaptive_models[calling.id]  # today's rules: no rate to predict with
        out = await rig.eng._apply_adaptive_ride_along(
            conn, rooms, "cooling", await rig.tc(), 43.0, {}
        )
        assert near.id in out

    async def test_a_room_with_no_reading_means_ride_along(self, rig: Rig, conn) -> None:
        _calling, near, rooms = await self._rooms(rig)
        other = await rig.add_room("office", None)
        rooms[other.id] = ActiveRoom(room=other, target_temp=68.0, source="schedule")
        out = await rig.eng._apply_adaptive_ride_along(
            conn, rooms, "cooling", await rig.tc(), 43.0, {}
        )
        assert set(out) == set(rooms)

    async def test_no_cycle_direction_changes_nothing(self, rig: Rig, conn) -> None:
        _calling, near, rooms = await self._rooms(rig)
        rig.eng._left_out = {near.id: _LeftOut(left_at=datetime.now(UTC))}
        out = await rig.eng._apply_adaptive_ride_along(conn, rooms, "off", await rig.tc(), 43.0, {})
        assert out == rooms
        assert rig.eng._left_out == {}, "idle: every tick decides afresh"

    async def test_nobody_to_sit_out_returns_the_rooms(self, rig: Rig, conn) -> None:
        calling, _near, rooms = await self._rooms(rig)
        only = {calling.id: rooms[calling.id]}
        out = await rig.eng._apply_adaptive_ride_along(
            conn, only, "cooling", await rig.tc(), 43.0, {}
        )
        assert out == only

    async def test_mid_cycle_newcomer_uses_the_members_live_estimates(self, rig, conn) -> None:
        calling, near, rooms = await self._rooms(rig)
        tc = await rig.tc()
        await rig.start("cooling", {calling.id: 68.0})
        out = await rig.eng._apply_adaptive_ride_along(conn, rooms, "cooling", tc, 43.0, {})
        assert set(out) == {calling.id}
        assert near.id in rig.eng._left_out

    async def test_mid_cycle_with_every_member_closed_rides_along(self, rig, conn) -> None:
        calling, near, rooms = await self._rooms(rig)
        tc = await rig.tc()
        await rig.start("cooling", {calling.id: 68.0})
        rig.close(calling)
        rig.temps[calling.id] = 67.9  # served: no longer calling either
        out = await rig.eng._apply_adaptive_ride_along(conn, rooms, "cooling", tc, 43.0, {})
        assert near.id in out

    async def _left_out_running(self, rig: Rig, conn, *, temps: list[float], minutes_out=10.0):
        calling, near, rooms = await self._rooms(rig)
        tc = await rig.tc()
        await rig.start("cooling", {calling.id: 68.0})
        now = datetime.now(UTC)
        start = now - timedelta(minutes=minutes_out)
        samples = [(now - timedelta(minutes=len(temps) - i), t) for i, t in enumerate(temps)]
        rig.eng._left_out = {near.id: _LeftOut(left_at=start, samples=samples)}
        rig.temps[near.id] = temps[-1]
        rig.eng._adaptive_outside = 43.0
        out = await rig.eng._apply_adaptive_ride_along(conn, rooms, "cooling", tc, 43.0, {})
        return near, out

    async def test_brought_back_when_not_drifting(self, rig: Rig, conn) -> None:
        near, out = await self._left_out_running(rig, conn, temps=[68.5] * 6)
        assert near.id in out
        assert near.id not in rig.eng._left_out
        assert rig.eng._adaptive_brought_back == {near.id}
        assert rig.messages()[-1] == "Brought back bedroom back: drifting slower than predicted"

    async def test_stays_out_while_drifting_as_predicted(self, rig: Rig, conn) -> None:
        near, out = await self._left_out_running(
            rig, conn, temps=[68.9, 68.8, 68.7, 68.6, 68.5, 68.4]
        )
        assert near.id not in out
        assert near.id in rig.eng._left_out
        assert len(rig.eng._left_out[near.id].samples) == 7  # this tick's reading added

    async def test_not_judged_before_enough_readings(self, rig: Rig, conn) -> None:
        near, out = await self._left_out_running(rig, conn, temps=[68.5, 68.5])
        assert near.id not in out

    async def test_not_judged_before_its_delay(self, rig: Rig, conn) -> None:
        near, out = await self._left_out_running(rig, conn, temps=[68.5] * 6, minutes_out=4.0)
        assert near.id not in out

    async def test_a_left_out_room_at_target_is_not_brought_back(self, rig, conn) -> None:
        near, out = await self._left_out_running(rig, conn, temps=[68.0] * 6)
        assert near.id not in out

    async def test_a_left_out_room_that_starts_calling_joins(self, rig, conn) -> None:
        near, out = await self._left_out_running(rig, conn, temps=[70.5] * 6)
        assert near.id in out
        assert rig.eng._left_out == {}
        assert rig.eng._adaptive_brought_back == set(), "joined by today's rules"

    async def test_brought_back_room_records_its_vent_event_on_joining(self, rig, conn) -> None:
        calling, near, rooms = await self._rooms(rig)
        await rig.tc()
        await rig.start("cooling", {calling.id: 68.0})
        rig.eng._adaptive_brought_back = {near.id}
        await rig.eng._start_or_update_cycle(conn, rooms, "cooling", 43.0)
        events = await db.get_cycle_vent_events(conn, rig.log().id)
        assert [(e.room_id, e.action) for e in events] == [(near.id, ADAPTIVE_BRING_BACK_ACTION)]
        assert rig.eng._adaptive_brought_back == set()


# ----------------------------------------------------------------------
# Restore from the DB
# ----------------------------------------------------------------------


class TestRestore:
    async def test_rebuilds_early_closes_and_end_reopens_from_vent_events(self, rig, conn) -> None:
        early = await rig.add_room("back bedroom", 70.0)
        normal = await rig.add_room("main bedroom", 68.0)
        reopened = await rig.add_room("office", 69.0)
        opened_again = await rig.add_room("den", 69.0)
        await rig.start("cooling", {r.id: 68.0 for r in (early, normal, reopened, opened_again)})
        for r in (early, normal, opened_again):
            rig.close(r)
        cid = rig.log().id
        t = datetime.now(UTC) - timedelta(minutes=5)

        async def ev(room: Room | None, action: str, reason: str | None, m: float) -> None:
            entity = rig.vent(room) if room else "cover.passive"
            rid = room.id if room else None
            await db.insert_cycle_vent_event(
                conn, cid, t + timedelta(minutes=m), entity, rid, action, reason
            )

        await ev(None, "opened_at_start", None, 0)
        await ev(early, "closed_reached_target", f"{ADAPTIVE_CLOSE_REASON}: avg=70.0", 1)
        await ev(normal, "closed_reached_target", "avg=68.0 target=68.0", 1)
        await ev(reopened, "closed_reached_target", f"{ADAPTIVE_CLOSE_REASON}: x", 1)
        await ev(reopened, ADAPTIVE_END_REOPEN_ACTION, "would finish 1.0°F short", 2)
        # The vent was closed early, then the max-closed watchdog reopened it,
        # and the rcs row says closed again: only the LATEST event counts.
        await ev(opened_again, "closed_reached_target", f"{ADAPTIVE_CLOSE_REASON}: x", 1)
        await ev(opened_again, "force_reopened_max_closed", "x", 2)
        await rig.eng._restore_adaptive_state(conn, cid)
        assert rig.eng._adaptive_early_closed == {early.id}
        assert rig.eng._adaptive_end_reopened == {reopened.id}
        assert rig.eng._adaptive_opened_at == {reopened.id: t + timedelta(minutes=2)}
