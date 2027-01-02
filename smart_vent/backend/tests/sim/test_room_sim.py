# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for the scenario simulator's physics and bookkeeping (#808).

The scenario tests trust these numbers, so each physics term is pinned on its
own with a one-room (or two-room) house and no engine.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from backend import db as backend_db
from backend.adaptive.constants import CARRY_OVER_WINDOW_MIN
from backend.adaptive.thermal import CycleType, Fitted
from backend.tests.integration.fake_ha import FakeHomeAssistant
from backend.tests.sim import room_sim
from backend.tests.sim.room_sim import (
    CyclePhysics,
    FakeClock,
    HouseSim,
    RoomPhysics,
    SimRoom,
    fitted_line,
)

START = datetime(2027, 1, 13, 12, 0, tzinfo=UTC)
THERMO = "climate.sim"

ROOM = RoomPhysics(
    name="Back bedroom",
    idle_k=0.0,
    heat=CyclePhysics.simple(delay_min=2, open_rate=(0.3, 0.2, 0.1), carry_over=0.7, leak=0.05),
    cool=CyclePhysics.simple(delay_min=1, open_rate=(0.4, 0.3, 0.2), carry_over=0.0, leak=0.1),
)
OTHER = RoomPhysics(
    name="Office",
    idle_k=0.0,
    heat=CyclePhysics.simple(delay_min=0, open_rate=(0.1, 0.1, 0.1), carry_over=0.0, leak=0.0),
    cool=CyclePhysics.simple(delay_min=0, open_rate=(0.1, 0.1, 0.1), carry_over=0.0, leak=0.0),
)


def _house(*rooms: SimRoom, outside: float = 60.0, available: bool = True) -> HouseSim:
    ha = FakeHomeAssistant()
    house = HouseSim(
        ha,
        FakeClock(START),
        list(rooms),
        thermostat=THERMO,
        outside_temp=outside,
        outside_available=available,
    )
    house.seed("heat")
    return house


def _set_thermostat(house: HouseSim, mode: str, setpoint: float, fan: str = "auto") -> None:
    attrs = house.ha.get_state(THERMO)["attributes"]
    house.ha.seed_state(THERMO, mode, {**attrs, "temperature": setpoint, "fan_mode": fan})


def _set_vent(house: HouseSim, name: str, state: str) -> None:
    house.ha.seed_state(house.room(name).physics.vent, state, {})


# ----------------------------------------------------------------------
# Clock
# ----------------------------------------------------------------------


class TestFakeClock:
    def test_rejects_naive_start(self) -> None:
        with pytest.raises(ValueError, match="aware"):
            FakeClock(datetime(2027, 1, 1))

    def test_now_follows_the_clock_in_any_zone(self) -> None:
        clock = FakeClock(START)
        cls = clock.datetime_class()
        assert cls.now(UTC) == START
        clock.advance(90)
        assert cls.now(UTC) == START + timedelta(minutes=90)
        assert cls.now().tzinfo is None
        assert cls.now() == (START + timedelta(minutes=90)).astimezone().replace(tzinfo=None)
        # Still a real datetime subclass: fromisoformat and arithmetic work.
        assert cls.fromisoformat("2027-01-13T12:00:00+00:00") == START

    def test_install_patches_backend_modules_but_not_itself(self, monkeypatch) -> None:
        clock = FakeClock(START)
        patched = clock.install(monkeypatch)
        assert "backend.db" in patched
        assert "backend.engine.cycle_engine" in patched
        assert room_sim.__name__ not in patched
        assert __name__ not in patched
        assert "backend.tests.integration.fake_ha" in patched
        assert backend_db.datetime.now(UTC) == START
        assert room_sim.datetime is datetime
        assert all(name.startswith("backend.") for name in patched)
        assert sys.modules["backend.db"].datetime is not datetime


# ----------------------------------------------------------------------
# Physics description
# ----------------------------------------------------------------------


class TestPhysicsDescription:
    def test_fitted_line_passes_through_both_points(self) -> None:
        f = fitted_line((-25.0, 0.09), (17.0, 0.005))
        assert f.value(-25.0) == pytest.approx(0.09)
        assert f.value(17.0) == pytest.approx(0.005)
        assert f.value(None) == pytest.approx((0.09 + 0.005) / 2)

    def test_rate_buckets_by_other_open_vents(self) -> None:
        cp = ROOM.heat
        assert [cp.rate(n, 0.0) for n in (-1, 0, 1, 2, 5)] == [0.3, 0.3, 0.2, 0.1, 0.1]

    def test_simple_keeps_a_fitted_value(self) -> None:
        f = Fitted(median=1.0, slope=0.1, intercept=1.0, points=9)
        cp = CyclePhysics.simple(delay_min=0, open_rate=(1, 1, 1), carry_over=f, leak=f)
        assert cp.carry_over is f and cp.leak is f

    def test_entities_and_cycle_lookup(self) -> None:
        assert ROOM.slug == "back_bedroom"
        assert ROOM.sensor == "sensor.back_bedroom_temp"
        assert ROOM.vent == "cover.back_bedroom_vent"
        assert ROOM.for_cycle(CycleType.HEAT) is ROOM.heat
        assert ROOM.for_cycle(CycleType.COOL) is ROOM.cool

    def test_model_matches_the_physics(self) -> None:
        room = RoomPhysics(name="X", idle_k=0.041, heat=ROOM.heat, cool=ROOM.cool)
        m = room.model("rid", CycleType.HEAT)
        assert m.ready and m.cycles_used == 24 and m.days_used == 21.0
        assert m.delay_min == 2
        assert m.open_rate_for(1, None) == 0.2
        assert m.carry_over.value(None) == 0.7
        assert m.leak.value(None) == 0.05
        # Idle drift: k × gap, in °F/h.
        assert m.idle_drift.value(-25.0) == pytest.approx(-1.025)
        learning = room.model("rid", CycleType.COOL, ready=False, cycles_used=6, days_used=4)
        assert not learning.ready and learning.cycles_used == 6 and learning.days_used == 4


# ----------------------------------------------------------------------
# Physics integration
# ----------------------------------------------------------------------


class TestStep:
    def test_idle_drift_toward_outside(self) -> None:
        room = RoomPhysics(name="Back bedroom", idle_k=0.06, heat=ROOM.heat, cool=ROOM.cool)
        house = _house(SimRoom(physics=room, temp=70.0), outside=40.0)
        house.step(*house.blower())
        # 0.06 × (40 − 70) °F/h for one minute.
        assert house.room("Back bedroom").temp == pytest.approx(70.0 - 0.03)
        assert house.clock.now == START + timedelta(minutes=1)
        assert house.minute == 1

    def test_delay_then_open_rate(self) -> None:
        house = _house(SimRoom(physics=ROOM, temp=60.0))
        _set_thermostat(house, "heat", 70.0)
        temps = []
        for _ in range(4):
            assert house.blower() == ("cycle", 1)
            house.step(*house.blower())
            temps.append(round(house.room("Back bedroom").temp, 3))
        # Delay 2 min: no movement in minutes 1–2, then 0.3°F/min (0 others).
        assert temps == [60.0, 60.0, 60.3, 60.6]

    def test_open_rate_drops_with_other_open_vents(self) -> None:
        house = _house(SimRoom(physics=ROOM, temp=60.0), SimRoom(physics=OTHER, temp=60.0))
        _set_thermostat(house, "heat", 70.0)
        for _ in range(3):
            house.step(*house.blower())
        # Two minutes of delay, then one minute at the 1-other rate.
        assert house.room("Back bedroom").temp == pytest.approx(60.2)
        assert house.room("Office").temp == pytest.approx(60.3)

    def test_leak_past_a_closed_vent_and_carry_over_after_close(self) -> None:
        house = _house(SimRoom(physics=ROOM, temp=60.0), SimRoom(physics=OTHER, temp=60.0))
        _set_thermostat(house, "heat", 70.0)
        for _ in range(3):
            house.step(*house.blower())
        receiving = house.room("Back bedroom")
        assert receiving.receiving
        before = receiving.temp
        _set_vent(house, "Back bedroom", "closed")
        house.step(*house.blower())
        per_min = 0.7 / CARRY_OVER_WINDOW_MIN
        # Leak 0.05 plus the first minute of carry-over.
        assert receiving.temp == pytest.approx(before + 0.05 + per_min)
        assert receiving.open_minutes == 0 and not receiving.receiving
        for _ in range(int(CARRY_OVER_WINDOW_MIN) + 2):
            house.step(*house.blower())
        # The carry-over is delivered in full, then stops.
        total = receiving.temp - before
        assert total == pytest.approx(0.7 + 0.05 * (int(CARRY_OVER_WINDOW_MIN) + 3))
        assert receiving.carry == []

    def test_carry_over_when_the_compressor_stops_and_fan_leak(self) -> None:
        house = _house(SimRoom(physics=ROOM, temp=60.0))
        _set_thermostat(house, "heat", 70.0)
        for _ in range(3):
            house.step(*house.blower())
        room = house.room("Back bedroom")
        before = room.temp
        # Compressor satisfied (setpoint below ambient), fan still on.
        _set_thermostat(house, "heat", 50.0, fan="on")
        assert house.blower() == ("fan", 1)
        house.step(*house.blower())
        assert room.temp == pytest.approx(before + 0.05 + 0.7 / CARRY_OVER_WINDOW_MIN)

    def test_no_carry_over_before_the_delay_and_no_fan_leak_without_a_cycle(self) -> None:
        house = _house(SimRoom(physics=ROOM, temp=60.0))
        _set_thermostat(house, "heat", 50.0, fan="on")
        assert house.blower() == ("fan", None)
        house.step(*house.blower())
        assert house.room("Back bedroom").temp == 60.0
        _set_thermostat(house, "heat", 70.0)
        house.step(*house.blower())  # 1 min open, still inside the 2 min delay
        _set_thermostat(house, "off", 70.0)
        assert house.blower() == ("off", None)
        house.step(*house.blower())
        room = house.room("Back bedroom")
        assert room.temp == 60.0 and room.carry == []

    def test_cooling_direction(self) -> None:
        house = _house(SimRoom(physics=ROOM, temp=75.0))
        _set_thermostat(house, "cool", 70.0)
        assert house.blower() == ("cycle", -1)
        house.step(*house.blower())
        house.step(*house.blower())
        assert house.room("Back bedroom").temp == pytest.approx(74.6)
        assert house.last_cycle_type is CycleType.COOL

    def test_setpoint_missing_means_no_compressor(self) -> None:
        house = _house(SimRoom(physics=ROOM, temp=75.0))
        house.ha.seed_state(THERMO, "cool", {})
        assert house.blower() == ("off", None)


# ----------------------------------------------------------------------
# HA publishing
# ----------------------------------------------------------------------


class TestPublishing:
    def test_sensor_error_and_rounding(self) -> None:
        room = RoomPhysics(
            name="Back bedroom", idle_k=0, heat=ROOM.heat, cool=ROOM.cool, sensor_error=1.5
        )
        house = _house(SimRoom(physics=room, temp=68.04))
        assert house.ha.get_state(room.sensor)["state"] == "69.5"
        assert house.ha.get_state(HouseSim.OUTSIDE_SENSOR)["state"] == "60.0"

    def test_unavailable_outside_sensor(self) -> None:
        house = _house(SimRoom(physics=ROOM, temp=68.0), available=False)
        assert house.ha.get_state(HouseSim.OUTSIDE_SENSOR)["state"] == "unavailable"

    def test_refresh_thermostat_reports_action_and_ambient(self) -> None:
        house = _house(SimRoom(physics=ROOM, temp=60.0), SimRoom(physics=OTHER, temp=62.0))
        _set_thermostat(house, "heat", 70.0)
        assert house.refresh_thermostat() == ("cycle", 1)
        attrs = house.ha.get_state(THERMO)["attributes"]
        assert attrs["hvac_action"] == "heating" and attrs["current_temperature"] == 61.0
        _set_thermostat(house, "cool", 50.0)
        house.refresh_thermostat()
        assert house.ha.get_state(THERMO)["attributes"]["hvac_action"] == "cooling"
        _set_thermostat(house, "cool", 90.0, fan="on")
        house.refresh_thermostat()
        assert house.ha.get_state(THERMO)["attributes"]["hvac_action"] == "fan"
        _set_thermostat(house, "cool", 90.0)
        house.refresh_thermostat()
        assert house.ha.get_state(THERMO)["attributes"]["hvac_action"] == "idle"

    def test_apply_mode_commands(self) -> None:
        house = _house(SimRoom(physics=ROOM, temp=60.0))
        house.apply_mode_commands(
            [
                {"service": "set_temperature", "entity_id": THERMO, "temperature": 70},
                {"service": "set_temperature", "entity_id": "climate.other", "hvac_mode": "off"},
                {"service": "close_cover", "entity_id": ROOM.vent},
            ]
        )
        assert house.ha.get_state(THERMO)["state"] == "heat"
        house.apply_mode_commands(
            [{"service": "set_temperature", "entity_id": THERMO, "hvac_mode": "cool"}]
        )
        assert house.ha.get_state(THERMO)["state"] == "cool"

    def test_room_lookup(self) -> None:
        house = _house(SimRoom(physics=ROOM, temp=60.0))
        with pytest.raises(KeyError):
            house.room("Nowhere")


# ----------------------------------------------------------------------
# Driving and analysis
# ----------------------------------------------------------------------


class _Engine:
    """Stand-in for the engine: a heating cycle for minutes 1–2, room in it."""

    def __init__(self, house: HouseSim) -> None:
        self.house = house

    def _on(self) -> bool:
        return 1 <= self.house.minute <= 2

    @property
    def cycle_state(self) -> SimpleNamespace:
        return SimpleNamespace(value="running" if self._on() else "idle")

    @property
    def _cycle_mode(self) -> str | None:
        return "heating" if self._on() else None

    @property
    def _active_rooms(self) -> dict[str, None]:
        return {"rid": None} if self._on() else {}


@pytest.mark.asyncio
async def test_run_records_history_and_analysis() -> None:
    house = _house(SimRoom(physics=ROOM, temp=60.0, room_id="rid"))
    eng = _Engine(house)

    async def tick() -> None:
        if house.minute == 1:
            await house.ha.set_thermostat_temperature(THERMO, 70.0, hvac_mode="heat")
        if house.minute == 3:
            await house.ha.close_cover(ROOM.vent)
            await house.ha.set_switch("switch.fan", True)

    await house.run(tick, lambda: eng, 5)
    assert [m.minute for m in house.history] == [0, 1, 2, 3, 4]
    assert [m.cycle_running for m in house.history] == [False, True, True, False, False]
    assert house.history[1].active_rooms == ("Back bedroom",)
    assert house.history[1].cycle_mode == "heating"
    assert house.cycles() == [(1, 3, {"Back bedroom"}, "heating")]
    assert house.vent_changes("Back bedroom") == [
        (3, False, house.history[3].readings["Back bedroom"])
    ]
    assert house.commands() == [
        [1, "climate.set_temperature", THERMO, {"hvac_mode": "heat", "temperature": 70.0}],
        [3, "cover.close_cover", ROOM.vent, {}],
    ]
    assert house.temps_of("Back bedroom", 1, 2) == [60.0, 60.0]
    assert len(house.temps_of("Back bedroom", 3)) == 2


@pytest.mark.asyncio
async def test_run_reports_a_cycle_still_running_and_no_engine() -> None:
    house = _house(SimRoom(physics=ROOM, temp=60.0, room_id="rid"))
    eng = _Engine(house)

    async def tick() -> None:
        return None

    await house.run(tick, lambda: None, 1)
    assert house.history[0].cycle_running is False and house.history[0].active_rooms == ()
    await house.run(tick, lambda: eng, 2)
    assert house.cycles() == [(1, None, {"Back bedroom"}, "heating")]
