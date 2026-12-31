# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fan cooling while the outdoor cooling lockout blocks a cooling cycle (Issue #805).

When the lockout (``cooling_lockout_below_f``) refuses a cooling cycle that
rooms are calling for, the fan controller may run the blower alone, like a
cycle: a 20-minute trial, then on with no limit while the rooms keep cooling.
Drives the whole engine against the fake Home Assistant
used by ``test_fan_circulation.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from backend import db
from backend.engine.fan_controller import LOCKOUT, LockoutDemand, _CallingRoom

from .test_fan_circulation import (
    THERMO,
    _add_room,
    _age_run,
    _configure,
    _conn,
    _engine,
    _fan_events,
    _fan_mode,
    _fan_rows,
    _seed_thermostat,
    _set_temp,
    _set_thermostat,
)

OUTDOOR = "sensor.outdoor_temp"


def _set_outdoor(fake_ha, value: float) -> None:
    fake_ha.seed_state(OUTDOOR, str(value), {"unit_of_measurement": "°F"})


async def _lockout_zone(
    client, fake_ha, tick, *, enabled: bool = True, outdoor: float = 30.0, **config
) -> None:
    """Room A is warm (74 °F, target 70) and calls for cooling; the Bedroom is
    at its target. It is 30 °F outside, below the 36 °F lockout."""
    _seed_thermostat(fake_ha)
    _set_outdoor(fake_ha, outdoor)
    resp = await client.put("/api/settings/outside-temp-entity", json={"entity_id": OUTDOOR})
    assert resp.status == 200, await resp.text()
    await _add_room(client, fake_ha, "Room A", 74.0, target=70.0)
    await _add_room(client, fake_ha, "Bedroom", 70.0, target=70.0)
    await _configure(
        client,
        cooling_lockout_below_f=36,
        fan_lockout_cooling_enabled=enabled,
        **config,
    )


async def _run_started(client, fake_ha, tick, **config) -> None:
    await _lockout_zone(client, fake_ha, tick, **config)
    await tick()
    run = _engine(client).fan.run
    assert run is not None and run.kind == LOCKOUT, await _fan_events(client)


async def _ended(client) -> str:
    rows = await _fan_rows(client)
    assert rows and rows[-1]["ended_at"] is not None, rows
    reason: str = rows[-1]["end_reason"]
    return reason


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


async def _room_a(client):
    rooms = await db.get_rooms_for_thermostat(_conn(client), THERMO)
    return next(r for r in rooms if r.name == "Room A")


@pytest.mark.asyncio
async def test_defaults_are_off_with_a_20_minute_cap(client, fake_ha, tick) -> None:
    await _lockout_zone(client, fake_ha, tick, enabled=False)
    tcs = await (await client.get("/api/thermostats")).json()
    tc = next(t for t in tcs if t["thermostat_entity_id"] == THERMO)
    assert tc["fan_lockout_cooling_enabled"] is False
    assert tc["fan_lockout_cooling_check_min"] == 10
    assert tc["fan_lockout_cooling_min_drop"] == 0.3
    assert tc["fan_lockout_cooling_trial_min"] == 20
    assert tc["fan_lockout_cooling_backoff_min"] == 60
    await tick()
    assert _engine(client).cycle_state.value == "idle"
    assert _engine(client).fan.run is None
    assert fake_ha.calls_for("set_fan_mode") == []
    assert await _fan_events(client) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("fan_lockout_cooling_enabled", 1, "fan_lockout_cooling_enabled must be true or false"),
        (
            "fan_lockout_cooling_check_min",
            4,
            "fan_lockout_cooling_check_min must be between 5 and 60",
        ),
        (
            "fan_lockout_cooling_trial_min",
            121,
            "fan_lockout_cooling_trial_min must be between 5 and 120",
        ),
        (
            "fan_lockout_cooling_backoff_min",
            7.5,
            "fan_lockout_cooling_backoff_min must be a whole number",
        ),
        ("fan_lockout_cooling_min_drop", True, "fan_lockout_cooling_min_drop must be a number"),
        ("fan_lockout_cooling_min_drop", "0.3", "fan_lockout_cooling_min_drop must be a number"),
        (
            "fan_lockout_cooling_min_drop",
            0.05,
            "fan_lockout_cooling_min_drop must be between 0.1 and 5°F",
        ),
        (
            "fan_lockout_cooling_min_drop",
            5.5,
            "fan_lockout_cooling_min_drop must be between 0.1 and 5°F",
        ),
    ],
)
async def test_invalid_values_are_refused(client, fake_ha, field, value, message) -> None:
    _seed_thermostat(fake_ha)
    resp = await client.put(f"/api/thermostats/{THERMO}", json={field: value})
    assert resp.status == 400
    assert (await resp.json())["error"] == message


@pytest.mark.asyncio
async def test_registering_with_a_bad_min_drop_is_refused(client, fake_ha) -> None:
    resp = await client.post(
        "/api/thermostats",
        json={
            "thermostat_entity_id": "climate.other",
            "total_vents_count": 4,
            "fan_lockout_cooling_min_drop": 9,
        },
    )
    assert resp.status == 400
    assert (await resp.json())["error"] == (
        "fan_lockout_cooling_min_drop must be between 0.1 and 5°F"
    )


@pytest.mark.asyncio
async def test_registering_a_thermostat_stores_every_lockout_setting(client, fake_ha) -> None:
    fake_ha.seed_state("climate.other", "cool", {"current_temperature": 70})
    resp = await client.post(
        "/api/thermostats",
        json={
            "thermostat_entity_id": "climate.other",
            "total_vents_count": 4,
            "fan_lockout_cooling_enabled": True,
            "fan_lockout_cooling_check_min": 8,
            "fan_lockout_cooling_min_drop": 0.5,
            "fan_lockout_cooling_trial_min": 30,
            "fan_lockout_cooling_backoff_min": 0,
        },
    )
    assert resp.status == 201, await resp.text()
    tc = await db.get_thermostat_config(_conn(client), "climate.other")
    assert tc.fan_lockout_cooling_enabled is True
    assert (
        tc.fan_lockout_cooling_check_min,
        tc.fan_lockout_cooling_min_drop,
        tc.fan_lockout_cooling_trial_min,
        tc.fan_lockout_cooling_backoff_min,
    ) == (8, 0.5, 30, 0)


@pytest.mark.asyncio
async def test_celsius_min_drop_is_stored_as_a_fahrenheit_delta(client, fake_ha) -> None:
    """0.5 °C of drop is 0.9 °F: ×9/5 with no −32 (a delta, #231)."""
    _seed_thermostat(fake_ha)
    client.app["scheduler"]._active_unit = "C"
    try:
        resp = await client.put(
            f"/api/thermostats/{THERMO}", json={"fan_lockout_cooling_min_drop": 0.5}
        )
        assert resp.status == 200, await resp.text()
        assert (await resp.json())["fan_lockout_cooling_min_drop"] == 0.9
        resp = await client.put(
            f"/api/thermostats/{THERMO}", json={"fan_lockout_cooling_min_drop": 3}
        )
        assert resp.status == 400
        assert (await resp.json())["error"] == (
            "fan_lockout_cooling_min_drop must be between 0.06 and 2.78°C"
        )
    finally:
        client.app["scheduler"]._active_unit = "F"
    tc = await db.get_thermostat_config(_conn(client), THERMO)
    assert tc.fan_lockout_cooling_min_drop == 0.9


# ---------------------------------------------------------------------------
# Starting
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_refused_cooling_cycle_starts_a_fan_run(client, fake_ha, tick) -> None:
    await _run_started(client, fake_ha, tick)
    engine = _engine(client)
    assert engine.cycle_state.value == "idle", "the lockout still refuses the cycle"
    run = engine.fan.run
    assert run.direction == "cooling"
    assert run.planned_end_at - run.started_at == timedelta(minutes=20)
    assert _fan_mode(fake_ha) == "on"
    assert run.held_vents == ["cover.bedroom_vent_0"], "the room at target is held closed"
    events = await _fan_events(client)
    start = next(e for e in events if e.startswith("Fan cooling started"))
    assert start.startswith(
        f"Fan cooling started on {THERMO} in place of a cooling cycle the outdoor lockout "
        "refused — fan on for 20 min, longer while the rooms keep cooling; outdoor 30.0°F "
        "is below the 36.0°F cooling lockout; Room A 74.0°F (target 70.0°F, trend unknown)"
    ), start
    assert "Holding vents closed in Bedroom during the fan cooling" in " ".join(events)
    status = engine.fan.status_dict()
    assert status["kind"] == LOCKOUT


@pytest.mark.asyncio
async def test_the_start_event_records_the_rooms(client, fake_ha, tick) -> None:
    await _run_started(client, fake_ha, tick)
    cur = await _conn(client).execute(
        "SELECT details FROM event_log WHERE message LIKE 'Fan cooling started%'"
    )
    import json

    details = json.loads((await cur.fetchone())[0])
    assert details["kind"] == LOCKOUT
    assert details["outside_temp"] == 30.0
    assert details["cooling_lockout_below_f"] == 36.0
    (room,) = details["rooms"]
    assert room["room_name"] == "Room A"
    assert room["start_temp"] == 74.0
    assert room["target"] == 70.0
    assert room["rate_before_per_min"] is None


@pytest.mark.asyncio
async def test_the_trend_before_the_run_comes_from_recent_ticks(client, fake_ha, tick) -> None:
    """The run starts with the room's trend over the minutes before it."""
    await _lockout_zone(client, fake_ha, tick, enabled=True, outdoor=40.0)
    await tick()  # 40 °F: not locked out, a real cycle would start — stop it.
    engine = _engine(client)
    if engine.cycle_state.value != "idle":
        await engine.force_abort(_conn(client), "test")
    fan = engine.fan
    now = datetime.now(UTC)
    room_a = next(
        r for r in await db.get_rooms_for_thermostat(_conn(client), THERMO) if r.name == "Room A"
    )
    fan._temp_history.clear()
    fan._temp_history.extend(
        [
            (now - timedelta(minutes=19), {room_a.id: 70.0}),  # too old: skipped
            (now - timedelta(minutes=10), {}),  # no reading for the room
            (now - timedelta(minutes=8), {room_a.id: 73.2}),
            (now - timedelta(minutes=2), {room_a.id: 73.9}),
        ]
    )
    assert fan._pre_rate(room_a.id, 74.0, now) == pytest.approx(0.1)
    assert fan._pre_rate("no-such-room", 74.0, now) is None
    fan._temp_history.clear()
    fan._temp_history.append((now - timedelta(minutes=1), {room_a.id: 73.9}))
    assert fan._pre_rate(room_a.id, 74.0, now) is None, "too recent to be a trend"


@pytest.mark.asyncio
async def test_no_run_without_the_setting(client, fake_ha, tick) -> None:
    await _lockout_zone(client, fake_ha, tick, enabled=False)
    fan = _engine(client).fan
    # Even a lockout handed straight to the fan step does nothing.
    fan.note_lockout(LockoutDemand(outside_temp=30.0, threshold=36.0, rooms={}))
    await _configure(client, fan_purge_heat_min=5)
    await fan.step(_conn(client))
    assert fan.run is None
    assert fake_ha.calls_for("set_fan_mode") == []


@pytest.mark.asyncio
async def test_no_run_while_the_thermostat_is_off(client, fake_ha, tick) -> None:
    await _lockout_zone(client, fake_ha, tick)
    _set_thermostat(fake_ha, state="off")
    await tick()
    assert _engine(client).fan.run is None
    assert fake_ha.calls_for("set_fan_mode") == []


@pytest.mark.asyncio
async def test_no_run_and_no_event_while_the_fan_is_already_on(client, fake_ha, tick) -> None:
    await _lockout_zone(client, fake_ha, tick)
    _set_thermostat(fake_ha, fan_mode="on")
    await tick()
    assert _engine(client).fan.run is None
    assert await _fan_events(client) == []


@pytest.mark.asyncio
async def test_a_skip_is_announced_once_per_lockout(client, fake_ha, tick) -> None:
    await _lockout_zone(client, fake_ha, tick)
    fan = _engine(client).fan
    room = next(
        r for r in await db.get_rooms_for_thermostat(_conn(client), THERMO) if r.name == "Room A"
    )
    demand = LockoutDemand(outside_temp=80.0, threshold=90.0, rooms={room.id: (room, 74.0, 70.0)})
    for _ in range(2):
        fan.note_lockout(demand)
        await fan.step(_conn(client))
    skip = (
        f"Fan cooling skipped on {THERMO} while cooling is locked out — it is not colder "
        "outside than the rooms calling for cooling"
    )
    # A real lockout tick in between lands too, so count only this reason.
    assert (await _fan_events(client)).count(skip) == 1
    await fan.step(_conn(client))  # a tick with no lockout ends the episode
    fan.note_lockout(demand)
    await fan.step(_conn(client))
    assert (await _fan_events(client)).count(skip) == 2


@pytest.mark.asyncio
async def test_no_calling_room_with_a_reading_means_no_run(client, fake_ha, tick) -> None:
    await _lockout_zone(client, fake_ha, tick)
    fan = _engine(client).fan
    fan.note_lockout(LockoutDemand(outside_temp=30.0, threshold=36.0, rooms={}))
    await fan.step(_conn(client))
    assert fan.run is None
    assert (
        f"Fan cooling skipped on {THERMO} while cooling is locked out — no room with a "
        "reading is calling for cooling"
    ) in await _fan_events(client)


@pytest.mark.asyncio
async def test_a_room_with_no_reading_of_its_own_is_not_a_calling_room(
    client, fake_ha, tick
) -> None:
    await _lockout_zone(client, fake_ha, tick)
    # A third room whose sensor is unavailable: the vote may fall back to the
    # thermostat, but the fan run cannot measure it.
    await _add_room(client, fake_ha, "Office", 74.0, target=70.0)
    fake_ha.seed_state("sensor.office_temp", "unavailable", {})
    await tick()
    cur = await _conn(client).execute(
        "SELECT details FROM event_log WHERE message LIKE 'Fan cooling started%'"
    )
    import json

    details = json.loads((await cur.fetchone())[0])
    assert [r["room_name"] for r in details["rooms"]] == ["Room A"]


@pytest.mark.asyncio
async def test_a_rejected_fan_command_is_logged_as_fan_cooling(client, fake_ha, tick) -> None:
    await _lockout_zone(client, fake_ha, tick)
    fake_ha.fail_fan_mode = True
    await tick()
    assert _engine(client).fan.run is None
    assert _engine(client).fan._trial is None
    assert (
        f"Fan cooling on {THERMO} could not start — Home Assistant rejected the fan mode 'on'"
    ) in await _fan_events(client)


# ---------------------------------------------------------------------------
# The trial and the end of the run
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_cooling_run_goes_past_the_trial_until_it_levels_out(client, fake_ha, tick) -> None:
    """While the rooms keep setting new lows the fan keeps going past 20
    minutes; once none has for 10 minutes, it ends without a backoff."""
    await _run_started(client, fake_ha, tick)
    fan = _engine(client).fan
    _age_run(client, 15)
    await _set_temp(fake_ha, "Room A", 73.6)
    await tick()
    assert fan.run is not None and not fan._trial.passed, "not judged before 20 min"
    _age_run(client, 5)
    await _set_temp(fake_ha, "Room A", 73.4)
    await tick()
    assert fan.run is not None and fan._trial.passed
    assert (
        f"Fan cooling on {THERMO} is working — the rooms dropped 0.60°F in 20 min "
        "(-0.030°F/min with the fan on, unknown before); running on until they reach "
        "target or have not dropped for 10 min"
    ) in await _fan_events(client)
    assert fan.run.planned_end_at > datetime.now(UTC) + timedelta(minutes=9)
    room = next(iter(fan._trial.rooms.values()))
    assert room.low_mark == 73.4
    # Nine minutes on with no new low: goes on.
    room.low_at = datetime.now(UTC) - timedelta(minutes=9)
    await tick()
    assert fan.run is not None
    # Ten: leveled out.
    room.low_at = datetime.now(UTC) - timedelta(minutes=10)
    await tick()
    assert await _ended(client) == (
        "leveled out: no new low for 10 min (Room A has held at 73.4°F)"
    )
    assert _fan_mode(fake_ha) == "auto"
    assert fan._backoff_until is None, "a run that cooled does not back off"
    end = (await _fan_events(client))[-1]
    assert end.startswith(f"Fan cooling ended on {THERMO} — leveled out: ")
    assert "Room A 74.0→73.4°F (" in end
    assert fake_ha.get_state("cover.bedroom_vent_0")["state"] == "open"


@pytest.mark.asyncio
async def test_the_trial_verdict_compares_against_the_trend_before_the_run(
    client, fake_ha, tick
) -> None:
    """With a recorded trend from before the run, the start event and the
    trial's "is working" verdict both state it (#805): Room A was warming at
    +0.100 °F/min before the fan came on, and cools at -0.030 °F/min with it."""
    await _lockout_zone(client, fake_ha, tick)
    fan = _engine(client).fan
    room_a = await _room_a(client)
    fan._temp_history.append((datetime.now(UTC) - timedelta(minutes=8), {room_a.id: 73.2}))
    await tick()
    assert fan.run is not None and fan.run.kind == LOCKOUT
    # The seeded reading is 8 min old when the test starts; the tick's own
    # run time lengthens that a little, so allow a few seconds' slack.
    assert fan._trial.rooms[room_a.id].pre_rate == pytest.approx(0.1, abs=1e-3)
    events = await _fan_events(client)
    start = next(e for e in events if e.startswith("Fan cooling started"))
    assert start.endswith("Room A 74.0°F (target 70.0°F, trend +0.100°F/min)"), start
    _age_run(client, 20)
    await _set_temp(fake_ha, "Room A", 73.4)
    await tick()
    assert fan._trial.passed
    assert (
        f"Fan cooling on {THERMO} is working — the rooms dropped 0.60°F in 20 min "
        "(-0.030°F/min with the fan on, +0.100°F/min before); running on until they "
        "reach target or have not dropped for 10 min"
    ) in await _fan_events(client)


@pytest.mark.asyncio
async def test_a_window_with_no_reading_ends_the_run(client, fake_ha, tick) -> None:
    await _run_started(client, fake_ha, tick)
    fan = _engine(client).fan
    _age_run(client, 20)
    await _set_temp(fake_ha, "Room A", 73.5)
    await tick()
    assert fan._trial.passed
    fake_ha.seed_state("sensor.room_a_temp", "unavailable", {})
    await tick()
    assert await _ended(client) == "leveled out: no room still cooling has a reading"


@pytest.mark.asyncio
async def test_a_run_that_does_not_cool_ends_at_the_trial_and_backs_off(
    client, fake_ha, tick
) -> None:
    await _run_started(client, fake_ha, tick)
    _age_run(client, 20)
    await _set_temp(fake_ha, "Room A", 74.2)  # warmer: going the wrong way
    await tick()
    assert await _ended(client) == (
        "not cooling: the rooms dropped -0.20°F in 20 min, less than 0.30°F"
    )
    assert _fan_mode(fake_ha) == "auto"
    fan = _engine(client).fan
    assert fan._backoff_until is not None
    await tick()
    assert fan.run is None
    assert (
        f"Fan cooling skipped on {THERMO} while cooling is locked out — backing off for 60 "
        "more min after a run that did not cool"
    ) in await _fan_events(client)
    fan._backoff_until = datetime.now(UTC) - timedelta(seconds=1)
    await tick()
    assert fan.run is not None, "the backoff is over"


@pytest.mark.asyncio
async def test_a_room_warming_ends_the_run_early_and_backs_off(client, fake_ha, tick) -> None:
    """A clear rise ends the run at any point, inside the 20 minutes too."""
    await _run_started(client, fake_ha, tick)
    fan = _engine(client).fan
    _age_run(client, 3)
    await _set_temp(fake_ha, "Room A", 73.6)
    await tick()
    await _set_temp(fake_ha, "Room A", 74.0)  # +0.4 from its lowest: noise, goes on
    await tick()
    assert fan.run is not None
    await _set_temp(fake_ha, "Room A", 74.1)  # +0.5 from its lowest
    await tick()
    assert await _ended(client) == "warming: Room A rose 0.50°F from its lowest 73.6°F"
    assert fan._backoff_until is not None


@pytest.mark.asyncio
async def test_a_warming_room_is_not_hidden_by_one_that_cools(client, fake_ha, tick) -> None:
    await _run_started(client, fake_ha, tick)
    fan = _engine(client).fan
    other = next(iter(fan._trial.rooms.values()))
    fan._trial.rooms["fake-room"] = _CallingRoom(
        room=other.room, target=70.0, start_temp=75.0, pre_rate=None
    )
    # The real room warms 0.6 °F; the fake one reads 75 → 73 (on average cooling).
    real = fan._room_now
    fan._room_now = lambda c: 73.0 if c.start_temp == 75.0 else real(c)
    await _set_temp(fake_ha, "Room A", 74.6)
    await tick()
    assert (await _ended(client)).startswith("warming: Room A rose 0.60°F")


@pytest.mark.asyncio
async def test_a_room_at_target_that_warms_does_not_end_the_run(client, fake_ha, tick) -> None:
    await _run_started(client, fake_ha, tick)
    fan = _engine(client).fan
    c = next(iter(fan._trial.rooms.values()))
    c.lowest = 69.0  # it had cooled below target
    await _set_temp(fake_ha, "Room A", 70.0)  # +1 from lowest, but at target
    fan._trial.rooms["fake-room"] = _CallingRoom(
        room=c.room, target=70.0, start_temp=75.0, pre_rate=None
    )
    real = fan._room_now
    fan._room_now = lambda x: 75.0 if x.start_temp == 75.0 else real(x)
    await tick()
    assert fan.run is not None


@pytest.mark.asyncio
async def test_a_trial_with_no_reading_fails(client, fake_ha, tick) -> None:
    await _run_started(client, fake_ha, tick, fan_lockout_cooling_backoff_min=0)
    _age_run(client, 20)
    fake_ha.seed_state("sensor.room_a_temp", "unavailable", {})
    await tick()
    assert await _ended(client) == "not cooling: no room it was cooling has a reading"
    end = (await _fan_events(client))[-1]
    assert "Room A 74.0→?°F (unknown, before unknown)" in end


@pytest.mark.asyncio
async def test_the_run_ends_when_the_rooms_reach_target(client, fake_ha, tick) -> None:
    await _run_started(client, fake_ha, tick)
    _age_run(client, 3)
    await _set_temp(fake_ha, "Room A", 70.0)
    await tick()
    assert await _ended(client) == "the rooms reached their targets"


@pytest.mark.asyncio
async def test_a_cycle_starting_when_the_lockout_lifts_ends_the_run(client, fake_ha, tick) -> None:
    await _run_started(client, fake_ha, tick)
    _set_outdoor(fake_ha, 50.0)
    await tick()
    assert _engine(client).cycle_state.value == "running"
    assert await _ended(client) == "cycle starting"


@pytest.mark.asyncio
async def test_turning_the_setting_off_ends_the_run(client, fake_ha, tick) -> None:
    await _run_started(client, fake_ha, tick)
    await _configure(client, fan_lockout_cooling_enabled=False)
    await tick()
    assert await _ended(client) == "turned off in settings"


@pytest.mark.asyncio
async def test_a_run_reloaded_after_a_restart_is_ended(client, fake_ha, tick) -> None:
    """The trial lives in memory, so a reloaded run cannot be judged."""
    await _run_started(client, fake_ha, tick)
    fan = _engine(client).fan
    fan._trial = None
    await tick()
    assert await _ended(client) == "Plenum restarted during the run"
    assert _fan_mode(fake_ha) == "auto"


@pytest.mark.asyncio
async def test_switching_the_setting_off_clears_the_temperature_history(
    client, fake_ha, tick
) -> None:
    await _lockout_zone(client, fake_ha, tick, outdoor=40.0)
    await tick()
    fan = _engine(client).fan
    assert fan._temp_history, "the history is kept while the feature is on"
    await _configure(client, fan_lockout_cooling_enabled=False, fan_circulation_min=10)
    await tick()
    assert not fan._temp_history


@pytest.mark.asyncio
async def test_old_history_is_dropped(client, fake_ha, tick) -> None:
    await _lockout_zone(client, fake_ha, tick, outdoor=40.0)
    fan = _engine(client).fan
    fan._temp_history.append((datetime.now(UTC) - timedelta(minutes=30), {}))
    await fan._record_temps(_conn(client), datetime.now(UTC))
    assert len(fan._temp_history) == 1


@pytest.mark.asyncio
async def test_no_trend_when_the_window_has_no_reading_for_the_room(client, fake_ha, tick) -> None:
    await _lockout_zone(client, fake_ha, tick, outdoor=40.0)
    fan = _engine(client).fan
    now = datetime.now(UTC)
    fan._temp_history.clear()
    fan._temp_history.append((now - timedelta(minutes=8), {"another-room": 70.0}))
    assert fan._pre_rate("room-a", 74.0, now) is None


@pytest.mark.asyncio
async def test_the_run_goes_on_before_the_trial_is_due(client, fake_ha, tick) -> None:
    await _run_started(client, fake_ha, tick)
    _age_run(client, 15)
    await _set_temp(fake_ha, "Room A", 73.9)
    await tick()
    fan = _engine(client).fan
    assert fan.run is not None
    assert not fan._trial.passed


# ---------------------------------------------------------------------------
# Scenarios, minute by minute (Issue #805)
# ---------------------------------------------------------------------------


def _advance(client, minutes: float = 1) -> None:
    """Move the run, its temperature history and any backoff *minutes* into
    the past, as if that much time had gone by."""
    fan = _engine(client).fan
    shift = timedelta(minutes=minutes)
    if fan.run is not None:
        fan.run.started_at -= shift
        fan.run.planned_end_at -= shift
    fan._temp_history = type(fan._temp_history)((at - shift, t) for at, t in fan._temp_history)
    if fan._backoff_until is not None:
        fan._backoff_until -= shift
    for c in fan._trial.rooms.values() if fan._trial else ():
        if c.low_at is not None:
            c.low_at -= shift


async def _minutes(client, fake_ha, tick, temps: list[float]) -> int | None:
    """Feed Room A one reading per minute; the minute the run ended, or None."""
    fan = _engine(client).fan
    for minute, temp in enumerate(temps, start=1):
        _advance(client)
        await _set_temp(fake_ha, "Room A", temp)
        await tick()
        if fan.run is None:
            return minute
    return None


@pytest.mark.asyncio
async def test_scenario_cooling_for_30_min_then_flat_ends_when_it_levels_out(
    client, fake_ha, tick
) -> None:
    """Cools 0.05 °F/min for 30 minutes (74 → 72.5, past the 20 minutes),
    then sits at 72.5: the run ends 10 minutes later, at minute 40, without a
    backoff."""
    await _run_started(client, fake_ha, tick)
    cooling = [round(74.0 - 0.05 * m, 2) for m in range(1, 31)]
    assert await _minutes(client, fake_ha, tick, cooling + [72.5] * 15) == 40
    assert await _ended(client) == (
        "leveled out: no new low for 10 min (Room A has held at 72.5°F)"
    )
    assert _engine(client).fan._backoff_until is None


@pytest.mark.asyncio
async def test_scenario_slow_cooling_keeps_running(client, fake_ha, tick) -> None:
    """0.2 °F per 10 minutes after the trial (1.2 °F an hour) is still
    cooling: the run goes on."""
    await _run_started(client, fake_ha, tick)
    fast = [round(74.0 - 0.02 * m, 2) for m in range(1, 21)]  # 0.4 °F by 20 min
    slow = [round(73.6 - 0.02 * m, 2) for m in range(1, 41)]
    assert await _minutes(client, fake_ha, tick, fast + slow) is None


@pytest.mark.asyncio
async def test_scenario_one_step_flicker_is_not_movement(client, fake_ha, tick) -> None:
    """A 0.1 °C sensor flicking one step (0.18 °F) up and back never makes a
    new low, so it does not keep a flat run going."""
    await _run_started(client, fake_ha, tick)
    cooling = [round(74.0 - 0.05 * m, 2) for m in range(1, 25)]  # to 72.8 at 24
    flicker = [72.98, 72.8] * 10
    assert await _minutes(client, fake_ha, tick, cooling + flicker) == 34


@pytest.mark.asyncio
async def test_scenario_small_wander_is_not_movement(client, fake_ha, tick) -> None:
    """A finer sensor wandering a few hundredths below its low does not count
    as a new low (LOCKOUT_NEW_LOW_F is 0.1 °F)."""
    await _run_started(client, fake_ha, tick)
    cooling = [round(74.0 - 0.05 * m, 2) for m in range(1, 25)]  # to 72.8 at 24
    wander = [72.76, 72.82, 72.74, 72.79, 72.75] * 3
    assert await _minutes(client, fake_ha, tick, cooling + wander) == 34


@pytest.mark.asyncio
async def test_scenario_still_cooling_keeps_running_past_20_min(client, fake_ha, tick) -> None:
    await _run_started(client, fake_ha, tick)
    temps = [round(74.0 - 0.05 * m, 2) for m in range(1, 46)]  # 45 min, 74 → 71.75
    assert await _minutes(client, fake_ha, tick, temps) is None
    assert _engine(client).fan.run is not None


@pytest.mark.asyncio
async def test_scenario_cooling_until_target_ends_at_target(client, fake_ha, tick) -> None:
    await _run_started(client, fake_ha, tick)
    temps = [round(74.0 - 0.1 * m, 2) for m in range(1, 46)]
    assert await _minutes(client, fake_ha, tick, temps) == 40  # 74 - 4.0 = 70.0
    assert await _ended(client) == "the rooms reached their targets"


@pytest.mark.asyncio
async def test_scenario_flat_for_the_first_20_min_ends_at_20_and_backs_off(
    client, fake_ha, tick
) -> None:
    await _run_started(client, fake_ha, tick)
    assert await _minutes(client, fake_ha, tick, [74.0, 74.1, 73.9] * 8) == 20
    assert (await _ended(client)).startswith("not cooling: ")
    assert _engine(client).fan._backoff_until is not None


@pytest.mark.asyncio
async def test_scenario_warming_ends_the_run_early(client, fake_ha, tick) -> None:
    await _run_started(client, fake_ha, tick)
    temps = [73.8, 73.7, 73.8, 73.9, 74.0, 74.1, 74.2, 74.3]
    assert await _minutes(client, fake_ha, tick, temps) == 7  # 74.2 is 0.5 above 73.7
    assert await _ended(client) == "warming: Room A rose 0.50°F from its lowest 73.7°F"


@pytest.mark.asyncio
async def test_scenario_lockout_lifts_after_20_min_and_the_ac_takes_over(
    client, fake_ha, tick
) -> None:
    """The lockout is checked every tick: once it lifts with the rooms still
    calling, the cycle starts that tick, with no wait for the fan run."""
    await _run_started(client, fake_ha, tick, min_cycle_offtime_min=10)
    temps = [round(74.0 - 0.05 * m, 2) for m in range(1, 26)]
    assert await _minutes(client, fake_ha, tick, temps) is None
    assert _engine(client).fan._trial.passed
    _set_outdoor(fake_ha, 50.0)
    await tick()
    assert _engine(client).cycle_state.value == "running"
    assert await _ended(client) == "cycle starting"


@pytest.mark.asyncio
async def test_scenario_lockout_lifts_with_the_rooms_no_longer_calling(
    client, fake_ha, tick
) -> None:
    """Cooled below where the AC would be called: the lockout lifting ends
    the fan run and no cycle starts."""
    await _run_started(client, fake_ha, tick)
    await _set_temp(fake_ha, "Room A", 70.4)
    await tick()
    assert _engine(client).fan.run is not None, "still above target, still locked out"
    _set_outdoor(fake_ha, 50.0)
    await tick()
    assert await _ended(client) == "the cooling lockout lifted: outdoor 50.0°F"
    assert _engine(client).cycle_state.value == "idle"


@pytest.mark.asyncio
async def test_scenario_outdoor_sensor_lost_with_the_rooms_no_longer_calling(
    client, fake_ha, tick
) -> None:
    """The lockout fails open when the outdoor reading is lost, so it no
    longer refuses a cycle: the fan run ends and says why, and with no room
    calling no cycle starts."""
    await _run_started(client, fake_ha, tick)
    await _set_temp(fake_ha, "Room A", 70.4)
    await tick()
    assert _engine(client).fan.run is not None, "still above target, still locked out"
    fake_ha.seed_state(OUTDOOR, "unavailable", {})
    await tick()
    assert await _ended(client) == "the cooling lockout lifted: no outdoor reading"
    assert _engine(client).cycle_state.value == "idle"
    assert _fan_mode(fake_ha) == "auto"


@pytest.mark.asyncio
async def test_scenario_the_backoff_never_delays_the_ac(client, fake_ha, tick) -> None:
    """A failed run's backoff only holds back the next fan run; and a fan run
    does not start the compressor off-time clock."""
    await _run_started(client, fake_ha, tick, min_cycle_offtime_min=10)
    assert await _minutes(client, fake_ha, tick, [74.0] * 20) == 20
    engine = _engine(client)
    assert engine.fan._backoff_until is not None
    assert not engine._in_offtime_lockout(await db.get_thermostat_config(_conn(client), THERMO))
    _set_outdoor(fake_ha, 50.0)
    await tick()
    assert engine.cycle_state.value == "running"


@pytest.mark.asyncio
async def test_scenario_a_real_cycle_off_time_still_applies(client, fake_ha, tick) -> None:
    """A cycle that ended 3 minutes ago still owes the rest of its 10-minute
    off time when the lockout lifts."""
    await _run_started(client, fake_ha, tick, min_cycle_offtime_min=10)
    engine = _engine(client)
    engine._last_cycle_ended_at = datetime.now(UTC) - timedelta(minutes=3)
    _set_outdoor(fake_ha, 50.0)
    await tick()
    assert engine.cycle_state.value == "idle"
    assert await _ended(client) == "the cooling lockout lifted: outdoor 50.0°F"
    engine._last_cycle_ended_at = datetime.now(UTC) - timedelta(minutes=11)
    await tick()
    assert engine.cycle_state.value == "running"
