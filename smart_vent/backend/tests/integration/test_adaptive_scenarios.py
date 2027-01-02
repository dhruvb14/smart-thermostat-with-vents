# SPDX-License-Identifier: AGPL-3.0-or-later
"""Adaptive vent control scenarios (Issue #808), run against the real engine.

Each test builds the upstairs layout from the design (one thermostat with a
bypass damper, deadband 2°F, minimum cycle runtime 10 min, a 5 min cooling fan
purge, and three rooms), then lets ``tests/sim/room_sim.py`` drive the real
``CycleEngine`` one simulated minute per tick on a fake clock.

Three kinds of test live here:

- **Control** (must pass today and forever): with both switches OFF, or with
  them ON but the rooms still learning, the engine must send exactly the vent
  and setpoint commands recorded in ``tests/sim/golden_control.json`` (recorded
  from the engine before adaptive control was wired in). Opting nobody in must
  change nothing. Regenerate the golden ONLY for an intended engine change:
  ``PLENUM_UPDATE_SIM_GOLDEN=1 python -m pytest <this file> -k control``.
- **Fallback**: switches on and models ready, but no outside reading — the
  skip-or-ride-along decision uses today's rules.
- **Scenarios**: the design's six examples with ready models seeded straight
  into ``room_thermal_models`` (no dependence on the learner). Every scenario
  asserts the hard rule (a room in the cycle ends within END_CHECK_SHORT_F of
  target, or the cycle is still running for it) and the 3°F cap. The ones that
  need the engine to use the models are ``xfail(strict=True)`` until that
  integration lands; they fail on the behaviour assertion, not on setup.
  Scenarios 3, 5 and 6a describe behaviour that equals today's, so they are
  plain tests that must keep passing once the engine uses the models.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from backend import db
from backend.adaptive.constants import EARLY_CLOSE_CAP_F, END_CHECK_SHORT_F
from backend.adaptive.thermal import CycleType, Fitted
from backend.tests.sim.room_sim import (
    CyclePhysics,
    FakeClock,
    HouseSim,
    RoomPhysics,
    SimRoom,
    fitted_line,
)

THERMO = "climate.upstairs"
START = datetime(2027, 1, 13, 12, 0, tzinfo=UTC)  # a Wednesday, midday UTC

# ----------------------------------------------------------------------
# The upstairs layout (invented numbers close to the design's data table)
# ----------------------------------------------------------------------

# Back bedroom: cooling leak about half its open rate when it is cold outside,
# almost nothing when it is hot outside (gap = outside − room).
BACK_BEDROOM = RoomPhysics(
    name="Back bedroom",
    idle_k=0.041,
    heat=CyclePhysics.simple(delay_min=7, open_rate=(0.24, 0.21, 0.17), carry_over=0.4, leak=0.02),
    cool=CyclePhysics.simple(
        delay_min=6,
        open_rate=(0.21, 0.18, 0.14),
        carry_over=0.6,
        leak=fitted_line((-25.0, 0.09), (17.0, 0.005)),
    ),
)
# Main bedroom: seals well, barely drifts, no carry-over.
MAIN_BEDROOM = RoomPhysics(
    name="Main bedroom",
    idle_k=0.003,
    heat=CyclePhysics.simple(delay_min=5, open_rate=(0.20, 0.18, 0.15), carry_over=0.0, leak=0.0),
    cool=CyclePhysics.simple(delay_min=3, open_rate=(0.22, 0.20, 0.16), carry_over=0.0, leak=0.0),
)
# Office: weak cooling, leaks while heating. Its sensor reads 1°F high, which
# its temp_offset (-1) corrects: everything is judged on the corrected value.
OFFICE = RoomPhysics(
    name="Office",
    idle_k=0.018,
    sensor_error=1.0,
    heat=CyclePhysics.simple(delay_min=6, open_rate=(0.19, 0.16, 0.13), carry_over=0.5, leak=0.06),
    cool=CyclePhysics.simple(
        delay_min=10, open_rate=(0.086, 0.067, 0.055), carry_over=0.2, leak=0.01
    ),
)


@dataclass
class RoomSetup:
    physics: RoomPhysics
    temp: float
    target: float | None = None  # None: no schedule


@dataclass
class Scenario:
    mode: str  # thermostat hvac mode: "cool" | "heat"
    outside: float
    rooms: list[RoomSetup]
    outside_available: bool = True
    minutes: int = 60
    adaptive: str = "off"  # "off" | "learning" | "ready"
    believed: dict[str, RoomPhysics] = field(default_factory=dict)


async def _make_room(client, setup: RoomSetup) -> str:
    resp = await client.post(
        "/api/rooms", json={"name": setup.physics.name, "thermostat_entity_id": THERMO}
    )
    assert resp.status in (200, 201), await resp.text()
    room = await resp.json()
    rid: str = room["id"]
    for resp in (
        await client.post(f"/api/rooms/{rid}/sensors", json={"entity_id": setup.physics.sensor}),
        await client.post(
            f"/api/rooms/{rid}/vents",
            json={"entity_id": setup.physics.vent, "control_method": "open_close"},
        ),
    ):
        assert resp.status in (200, 201), await resp.text()
    if setup.physics.sensor_error:
        resp = await client.put(
            f"/api/rooms/{rid}", json={"temp_offset": -setup.physics.sensor_error}
        )
        assert resp.status == 200, await resp.text()
    if setup.target is not None:
        resp = await client.post(
            f"/api/rooms/{rid}/schedules",
            json={
                "days_of_week": list(range(7)),
                "start_time": "00:00",
                "end_time": "23:59",
                "target_temp": setup.target,
            },
        )
        assert resp.status in (200, 201), await resp.text()
    return rid


async def run_scenario(client, fake_ha, tick, monkeypatch, sc: Scenario) -> HouseSim:
    monkeypatch.setenv("TZ", "UTC")
    clock = FakeClock(START)
    clock.install(monkeypatch)
    rooms = [SimRoom(physics=s.physics, temp=s.temp, target=s.target) for s in sc.rooms]
    house = HouseSim(
        fake_ha,
        clock,
        rooms,
        thermostat=THERMO,
        outside_temp=sc.outside,
        outside_available=True,  # the setting only accepts a numeric entity
    )
    house.seed(sc.mode)
    resp = await client.post(
        "/api/thermostats", json={"thermostat_entity_id": THERMO, "total_vents_count": 3}
    )
    assert resp.status in (200, 201), await resp.text()
    for r, s in zip(rooms, sc.rooms, strict=True):
        r.room_id = await _make_room(client, s)
    resp = await client.put(
        f"/api/thermostats/{THERMO}",
        json={
            "deadband": 2.0,
            "min_cycle_runtime_min": 10,
            "fan_purge_cool_min": 5,
            "has_bypass_damper": True,
            "adaptive_vent_enabled": sc.adaptive != "off",
        },
    )
    assert resp.status == 200, await resp.text()
    resp = await client.put(
        "/api/settings/outside-temp-entity", json={"entity_id": HouseSim.OUTSIDE_SENSOR}
    )
    assert resp.status == 200, await resp.text()
    house.outside_available = sc.outside_available
    house.publish_sensors()
    conn = client.app["scheduler"]._db_conn
    if sc.adaptive != "off":
        for r in rooms:
            resp = await client.put(f"/api/rooms/{r.room_id}", json={"adaptive_vent_enabled": True})
            assert resp.status == 200, await resp.text()
            believed = sc.believed.get(r.physics.name, r.physics)
            for ct in CycleType:
                ready = sc.adaptive == "ready"
                await db.upsert_room_thermal_model(
                    conn,
                    believed.model(
                        r.room_id,
                        ct,
                        ready=ready,
                        cycles_used=24 if ready else 6,
                        days_used=21.0 if ready else 4.0,
                    ),
                )
    fake_ha.reset_calls()

    def engine_of():
        return client.app["scheduler"]._engines.get(THERMO)

    await house.run(tick, engine_of, sc.minutes)
    return house


# ----------------------------------------------------------------------
# Analysis helpers
# ----------------------------------------------------------------------

# Sensors report to 0.1°F, so a close decided on a reading can sit up to
# 0.05°F from the true temperature.
READ_TOL_F = 0.05
# Carry-over lands within ~7 min of a close; look this long past the cycle end.
SETTLE_MIN = 8


def _toward(mode: str | None) -> int:
    """+1 when moving toward target means warming, -1 for cooling. Takes the
    thermostat mode ("heat"/"cool") or the engine's ("heating"/"cooling")."""
    assert mode in ("heat", "cool", "heating", "cooling"), mode
    return 1 if mode in ("heat", "heating") else -1


def _short_of(mode: str | None, temp: float, target: float) -> float:
    """How far *temp* is short of *target* (negative: past it)."""
    return (target - temp) * _toward(mode)


def _target(sc: Scenario, name: str) -> float:
    for s in sc.rooms:
        if s.physics.name == name:
            assert s.target is not None
            return s.target
    raise KeyError(name)


def cycle_closes(house: HouseSim, name: str) -> list[tuple[int, float, str | None]]:
    """(minute, corrected reading, cycle mode) for each close of *name*'s vent by a cycle
    it was part of, read off the commands (a cycle's last close and the
    re-open when it ends land in the same tick). Judged on the minute BEFORE
    the close, so the close that ends a cycle counts while the idle-room closes
    at a cycle's start and the fan-purge closes after it do not."""
    room = house.room(name)
    out = []
    prev = None
    for m in house.history:
        closed = any(
            c["service"] == "close_cover" and c.get("entity_id") == room.physics.vent
            for c in m.calls
        )
        if closed and prev is not None and prev.cycle_running and name in prev.active_rooms:
            out.append((m.minute, m.readings[name] - room.physics.sensor_error, prev.cycle_mode))
        prev = m
    return out


def early_by(house: HouseSim, sc: Scenario, name: str) -> float | None:
    """How far before target the room's first cycle close happened."""
    closes = cycle_closes(house, name)
    if not closes:
        return None
    _minute, reading, mode = closes[0]
    return _short_of(mode, reading, _target(sc, name))


def best_toward_target(house: HouseSim, mode: str | None, name: str, start: int, end: int) -> float:
    temps = house.temps_of(name, start, end)
    return max(temps) if _toward(mode) == 1 else min(temps)


def assert_hard_rule(house: HouseSim, sc: Scenario) -> None:
    """Every room in a finished cycle got within END_CHECK_SHORT_F of target
    (at its closest, carry-over included); a running cycle is still serving."""
    for start, end, rooms, mode in house.cycles():
        if end is None:
            continue
        for name in rooms:
            target = _target(sc, name)
            best = best_toward_target(house, mode, name, start, end + SETTLE_MIN)
            short = _short_of(mode, best, target)
            assert short <= END_CHECK_SHORT_F + READ_TOL_F, (
                f"{name} ended {short:.2f}°F short of its {target}°F target "
                f"(cycle minutes {start}–{end}); a calling room must reach target"
            )


def assert_cap(house: HouseSim, sc: Scenario) -> None:
    for s in sc.rooms:
        if s.target is None:
            continue
        for minute, reading, mode in cycle_closes(house, s.physics.name):
            early = _short_of(mode, reading, s.target)
            assert early <= EARLY_CLOSE_CAP_F + READ_TOL_F, (
                f"{s.physics.name} vent closed {early:.2f}°F before target at minute "
                f"{minute}, past the {EARLY_CLOSE_CAP_F}°F cap"
            )


def assert_common(house: HouseSim, sc: Scenario) -> None:
    assert house.cycles(), "the scenario never started a cycle"
    assert_hard_rule(house, sc)
    assert_cap(house, sc)


# ----------------------------------------------------------------------
# Scenario definitions
# ----------------------------------------------------------------------


def cold_night(**kw) -> Scenario:
    """Scenario 1's setup: 45°F outside, both bedrooms calling for cooling;
    the main bedroom needs ~9 min more than the back bedroom."""
    return Scenario(
        mode="cool",
        outside=45.0,
        rooms=[
            RoomSetup(BACK_BEDROOM, 72.5, 68.0),
            RoomSetup(MAIN_BEDROOM, 75.0, 68.0),
            RoomSetup(OFFICE, 69.0, None),
        ],
        minutes=70,
        **kw,
    )


def near_target(outside: float, minutes: int = 60, **kw) -> Scenario:
    """Scenarios 2/3: the back bedroom sits 0.5°F above target (inside its
    deadband) when the main bedroom starts a cooling cycle."""
    return Scenario(
        mode="cool",
        outside=outside,
        rooms=[
            RoomSetup(BACK_BEDROOM, 68.5, 68.0),
            RoomSetup(MAIN_BEDROOM, 72.0, 68.0),
            RoomSetup(OFFICE, 69.0, None),
        ],
        minutes=minutes,
        **kw,
    )


def office_heating(**kw) -> Scenario:
    """A heating cycle for the office (which leaks while heating); the back
    bedroom, just under target, rides along."""
    return Scenario(
        mode="heat",
        outside=30.0,
        rooms=[
            RoomSetup(OFFICE, 64.0, 68.0),
            RoomSetup(BACK_BEDROOM, 67.0, 68.0),
            RoomSetup(MAIN_BEDROOM, 68.0, None),
        ],
        minutes=50,
        **kw,
    )


CONTROL_SCENARIOS = {
    "cold_night": lambda **kw: cold_night(**kw),
    "winter_near_target": lambda **kw: near_target(43.0, **kw),
    "winter_near_target_no_outside": lambda **kw: near_target(43.0, outside_available=False, **kw),
    "office_heating": lambda **kw: office_heating(**kw),
}

GOLDEN = Path(__file__).resolve().parent.parent / "sim" / "golden_control.json"
UPDATE_GOLDEN = os.environ.get("PLENUM_UPDATE_SIM_GOLDEN") == "1"


def _golden() -> dict[str, list]:
    data: dict[str, list] = json.loads(GOLDEN.read_text())
    return data


# ----------------------------------------------------------------------
# Control: nobody opted in → exactly today's commands
# ----------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(CONTROL_SCENARIOS))
async def test_control_switches_off_match_golden(name, client, fake_ha, tick, monkeypatch) -> None:
    sc = CONTROL_SCENARIOS[name](adaptive="off")
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    commands = house.commands()
    if UPDATE_GOLDEN:
        data = _golden() if GOLDEN.exists() else {}
        data[name] = commands
        GOLDEN.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
    assert commands == _golden()[name], (
        f"{name}: the switches-off engine sent different vent/setpoint commands "
        "than the recorded golden — adaptive control must not change behaviour "
        "for anyone who has not opted in"
    )
    assert_common(house, sc)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(CONTROL_SCENARIOS))
async def test_learning_rooms_match_switches_off(name, client, fake_ha, tick, monkeypatch) -> None:
    """Both switches on, models seeded but NOT ready (still learning): today's
    rules, so the same commands as switches-off."""
    sc = CONTROL_SCENARIOS[name](adaptive="learning")
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    assert house.commands() == _golden()[name], (
        f"{name}: a room that is still learning must behave exactly as with the switches off"
    )


@pytest.mark.asyncio
async def test_no_outside_reading_falls_back_to_todays_ride_along(
    client, fake_ha, tick, monkeypatch
) -> None:
    """Ready models, but the outside sensor is unavailable: skip-or-ride-along
    falls back to today's rule, so the near-target back bedroom rides along
    and the cycle starts with exactly today's commands."""
    sc = near_target(43.0, outside_available=False, adaptive="ready")
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    golden = _golden()["winter_near_target_no_outside"]
    first = house.cycles()[0][0]
    assert [c for c in house.commands() if c[0] == first] == [c for c in golden if c[0] == first], (
        "the cycle must start exactly as it does today"
    )
    assert "Back bedroom" in house.cycles()[0][2], "the near-target room rides along as today"
    assert_common(house, sc)


# ----------------------------------------------------------------------
# The design's scenarios (ready models)
# ----------------------------------------------------------------------

P6 = "needs P6 engine integration (#808)"


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, reason=P6)
async def test_scenario1_cold_night_closes_early_and_settles_on_target(
    client, fake_ha, tick, monkeypatch
) -> None:
    """Back bedroom, 68°F target, 45°F outside, cooling with the main bedroom.
    Today its vent closes at target and leak + carry-over overcool it by about
    2°F (then it calls for heat). Adaptive: it closes early by carry-over +
    leak for the minutes the main bedroom still needs, and settles on target."""
    sc = cold_night(adaptive="ready")
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    assert_common(house, sc)
    early = early_by(house, sc, "Back bedroom")
    assert early is not None, "the back bedroom's vent never closed"
    assert early >= 0.5, (
        f"back bedroom vent closed {early:.2f}°F before target; expected an early "
        "close by its carry-over plus leak (about 1.4°F)"
    )
    start, end, _rooms, mode = house.cycles()[0]
    assert end is not None
    best = best_toward_target(house, mode, "Back bedroom", start, end + 15)
    assert best >= 68.0 - 0.75, f"back bedroom overcooled to {best:.2f}°F"
    heat_calls = [c for c in house.commands() if c[3].get("hvac_mode") == "heat"]
    assert not heat_calls, "the overcooled room called for heat"


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, reason=P6)
async def test_scenario2_winter_near_target_room_is_left_out(
    client, fake_ha, tick, monkeypatch
) -> None:
    """Back bedroom at 68.5°F (target 68), 25°F colder outside, the main
    bedroom starts cooling. Today it rides along. Its idle drift plus leak
    bring it to target by itself, so it is left out with its vent shut."""
    sc = near_target(43.0, adaptive="ready")
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    assert_common(house, sc)
    start, end, rooms, _mode = house.cycles()[0]
    assert "Back bedroom" not in rooms, (
        "back bedroom rode along in the main bedroom's cycle; it should be left "
        "out because drift and leak bring it to target by itself"
    )
    cycle_minutes = [m for m in house.history if start < m.minute < (end or house.minute)]
    assert not any(m.vents["Back bedroom"] for m in cycle_minutes), (
        "a left-out room's vent stays shut during the cycle"
    )
    assert min(house.temps_of("Back bedroom", start, start + 30)) <= 68.0, (
        "the left-out room reaches target by itself within 30 min"
    )


@pytest.mark.asyncio
async def test_scenario3_summer_near_target_room_rides_along(
    client, fake_ha, tick, monkeypatch
) -> None:
    """Same room and temperature, 85°F outside: it drifts up, away from
    target, so it rides along now instead of starting its own cycle soon
    after. That is today's behaviour too, and must stay so."""
    sc = near_target(85.0, adaptive="ready", minutes=75)
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    assert_common(house, sc)
    cycles = house.cycles()
    assert "Back bedroom" in cycles[0][2], "the near-target room rides along"
    end = cycles[0][1]
    assert end is not None
    assert len(cycles) == 1 and house.minute - end >= 30, (
        f"no new cycle within 30 min of the shared one ending; cycles: {cycles}"
    )


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, reason=P6)
async def test_scenario4_other_room_finishes_first_reopens_short_room(
    client, fake_ha, tick, monkeypatch
) -> None:
    """Scenario 1, but once the back bedroom closes early the main bedroom
    cools far faster on its own than its model says, so the cycle is about to
    end with the back bedroom still well short. Its vent reopens and the cycle
    runs on for it alone until it lands on target."""
    fast_main = replace(
        MAIN_BEDROOM,
        cool=replace(
            MAIN_BEDROOM.cool,
            open_rate={**MAIN_BEDROOM.cool.open_rate, 0: Fitted(median=0.40, points=40)},
        ),
    )
    sc = Scenario(
        mode="cool",
        outside=45.0,
        rooms=[
            RoomSetup(BACK_BEDROOM, 72.5, 68.0),
            RoomSetup(fast_main, 75.0, 68.0),
            RoomSetup(OFFICE, 69.0, None),
        ],
        minutes=70,
        adaptive="ready",
        believed={"Main bedroom": MAIN_BEDROOM},
    )
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    assert_common(house, sc)
    early = early_by(house, sc, "Back bedroom")
    assert early is not None and early >= 0.5, (
        f"back bedroom vent closed {early}°F before target; expected an early close"
    )
    first_close = cycle_closes(house, "Back bedroom")[0][0]
    _start, end, _rooms, _mode = house.cycles()[0]
    reopened = [
        minute
        for minute, now_open, _r in house.vent_changes("Back bedroom")
        if now_open and first_close < minute < (end or house.minute + 1)
    ]
    assert reopened, "the short room's vent reopens before the cycle ends"


@pytest.mark.asyncio
async def test_scenario5_room_that_seals_closes_at_target(
    client, fake_ha, tick, monkeypatch
) -> None:
    """The main bedroom has no leak and no carry-over, so even with a ready
    model its vent closes at target exactly as today."""
    sc = Scenario(
        mode="cool",
        outside=45.0,
        rooms=[
            RoomSetup(MAIN_BEDROOM, 73.0, 68.0),
            RoomSetup(BACK_BEDROOM, 69.0, None),
            RoomSetup(OFFICE, 69.0, None),
        ],
        minutes=50,
        adaptive="ready",
    )
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    assert_common(house, sc)
    early = early_by(house, sc, "Main bedroom")
    assert early is not None and early <= READ_TOL_F, (
        f"a room that seals must close at target, not {early}°F early"
    )


@pytest.mark.asyncio
async def test_scenario6_new_room_uses_todays_rules(client, fake_ha, tick, monkeypatch) -> None:
    """The office is still learning (4 of 7 days, 6 of 10 cycles): even with
    both switches on and its provisional numbers stored, it closes at target."""
    sc = office_heating(adaptive="learning")
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    assert_common(house, sc)
    early = early_by(house, sc, "Office")
    assert early is not None and early <= READ_TOL_F, (
        f"a learning room closes at target, not {early}°F early"
    )


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, reason=P6)
async def test_scenario6_room_switches_to_adaptive_once_learned(
    client, fake_ha, tick, monkeypatch
) -> None:
    """The same office once its heating model is ready: it closes early by its
    carry-over and lands on target instead of overheating."""
    sc = office_heating(adaptive="ready")
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    assert_common(house, sc)
    early = early_by(house, sc, "Office")
    assert early is not None and early >= 0.3, (
        f"office vent closed {early}°F before target; a ready model closes early by its carry-over"
    )
