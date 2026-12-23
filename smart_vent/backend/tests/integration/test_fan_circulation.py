# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fan purge after cycles and idle air circulation (Issue #779).

Drives the whole engine against a fake Home Assistant. The fake reflects
``climate.set_fan_mode`` into the thermostat's ``fan_mode`` attribute the way a
real HomeKit / ecobee thermostat does, so a run can be confirmed, overridden by
hand, or left unconfirmed (``reflect_fan_mode = False``).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from backend import db
from backend.engine.fan_controller import CIRCULATION, PURGE

THERMO = "climate.test_thermostat"
FAN_ATTRS = {"fan_modes": ["on", "auto"], "fan_mode": "auto"}


def _seed_thermostat(fake_ha, *, state: str = "cool", action: str = "idle", **attrs) -> None:
    fake_ha.seed_state(
        THERMO,
        state,
        {
            "current_temperature": 74.0,
            "temperature": 74.0,
            "hvac_action": action,
            **FAN_ATTRS,
            **attrs,
        },
    )


def _set_thermostat(fake_ha, *, state: str | None = None, **attrs) -> None:
    """Change the thermostat's state/attributes without firing listeners."""
    cur = fake_ha.get_state(THERMO)
    fake_ha.seed_state(THERMO, state or cur["state"], {**cur["attributes"], **attrs})


def _fan_mode(fake_ha) -> str | None:
    mode = fake_ha.get_state(THERMO)["attributes"].get("fan_mode")
    return mode if isinstance(mode, str) else None


async def _add_room(
    client,
    fake_ha,
    name: str,
    temp: float,
    *,
    vents: int = 1,
    target: float | None = None,
) -> str:
    """A room with one sensor, ``vents`` open vents and, when ``target`` is
    given, an all-day schedule at that target."""
    resp = await client.post("/api/rooms", json={"name": name, "thermostat_entity_id": THERMO})
    room_id: str = (await resp.json())["id"]
    slug = name.lower().replace(" ", "_")
    sensor = f"sensor.{slug}_temp"
    fake_ha.seed_state(sensor, str(temp), {"unit_of_measurement": "°F"})
    await client.post(f"/api/rooms/{room_id}/sensors", json={"entity_id": sensor})
    for i in range(vents):
        vent = f"cover.{slug}_vent_{i}"
        fake_ha.seed_state(vent, "open", {})
        await client.post(
            f"/api/rooms/{room_id}/vents",
            json={"entity_id": vent, "control_method": "open_close"},
        )
    if target is not None:
        await client.post(
            f"/api/rooms/{room_id}/schedules",
            json={
                "days_of_week": list(range(7)),
                "start_time": "00:00",
                "end_time": "23:59",
                "target_temp": target,
            },
        )
    return room_id


async def _set_temp(fake_ha, name: str, temp: float) -> None:
    slug = name.lower().replace(" ", "_")
    fake_ha.seed_state(f"sensor.{slug}_temp", str(temp), {"unit_of_measurement": "°F"})


async def _configure(client, **fields) -> None:
    resp = await client.put(f"/api/thermostats/{THERMO}", json=fields)
    assert resp.status == 200, await resp.text()


def _engine(client):
    return client.app["scheduler"]._engines[THERMO]


def _conn(client):
    return client.app["scheduler"]._db_conn


async def _fan_events(client) -> list[str]:
    cur = await _conn(client).execute(
        "SELECT message FROM event_log WHERE category = 'fan' ORDER BY id"
    )
    return [r[0] for r in await cur.fetchall()]


async def _fan_rows(client) -> list[dict]:
    cur = await _conn(client).execute("SELECT * FROM fan_runs ORDER BY started_at")
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row, strict=True)) for row in await cur.fetchall()]


def _age_cycle(client, minutes: float = 10) -> None:
    """Pretend the running cycle started ``minutes`` ago (purges need >= 2 min)."""
    log = _engine(client)._cycle_log
    log.started_at = log.started_at - timedelta(minutes=minutes)


def _age_run(client, minutes: float) -> None:
    run = _engine(client).fan.run
    run.started_at = run.started_at - timedelta(minutes=minutes)
    run.planned_end_at = run.planned_end_at - timedelta(minutes=minutes)


async def _cool_then_finish(client, fake_ha, tick, room: str = "Bedroom") -> None:
    """Run a real cooling cycle for ``room`` (78 → 72 °F target) to completion."""
    _set_thermostat(fake_ha, hvac_action="cooling")
    await tick()
    assert _engine(client).cycle_state.value == "running"
    _age_cycle(client)
    await _set_temp(fake_ha, room, 72.0)
    _set_thermostat(fake_ha, hvac_action="idle")
    await tick()


# ---------------------------------------------------------------------------
# Defaults: the feature is off and inert
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_defaults_are_off_and_send_no_fan_command(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, name="Hall")
    await _cool_then_finish(client, fake_ha, tick)
    await tick()
    assert fake_ha.calls_for("set_fan_mode") == []
    assert await _fan_rows(client) == []
    tcs = await (await client.get("/api/thermostats")).json()
    tc = next(t for t in tcs if t["thermostat_entity_id"] == THERMO)
    assert tc["fan_purge_heat_min"] == 0
    assert tc["fan_purge_cool_min"] == 0
    assert tc["fan_purge_max_humidity"] == 60
    assert tc["fan_circulation_min"] == 0
    assert tc["fan_circulation_idle_min"] == 60
    assert tc["fan_circulation_quiet_start"] is None
    assert tc["fan_circulation_quiet_end"] is None
    assert tc["fan_circulation_in_vacation"] is False
    assert tc["fan_on_mode"] is None


# ---------------------------------------------------------------------------
# Purge after a cycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cooling_purge_runs_and_restores_the_fan(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)

    await _cool_then_finish(client, fake_ha, tick)

    eng = _engine(client)
    run = eng.fan.run
    assert run is not None and run.kind == PURGE and run.direction == "cooling"
    assert run.fan_mode_on == "on" and run.fan_mode_before == "auto"
    assert [c.data["fan_mode"] for c in fake_ha.calls_for("set_fan_mode")] == ["on"]
    rows = await _fan_rows(client)
    assert len(rows) == 1 and rows[0]["ended_at"] is None and rows[0]["kind"] == "purge"
    # The lone room is at its target, but holding its only vent would breach
    # the airflow floor, so it stays open (soft limit, not a hard one).
    assert run.held_vents == []

    # The zone status (REST and WebSocket) shows the run.
    status = await (await client.get("/api/status")).json()
    fan_run = next(z for z in status if z["thermostat_entity_id"] == THERMO)["fan_run"]
    assert fan_run["kind"] == "purge" and fan_run["direction"] == "cooling"
    assert fan_run["fan_mode"] == "on" and fan_run["held_vents"] == []
    assert fan_run["fan_entity_id"] is None

    # Next tick: HA now shows the fan on, so the run is confirmed and continues.
    await tick()
    assert eng.fan.run is run
    assert eng.fan._confirmed is True

    # Past its planned end the run completes and the fan goes back to auto.
    _age_run(client, 6)
    await tick()
    assert eng.fan.run is None
    assert [c.data["fan_mode"] for c in fake_ha.calls_for("set_fan_mode")] == ["on", "auto"]
    assert _fan_mode(fake_ha) == "auto"
    rows = await _fan_rows(client)
    assert rows[0]["end_reason"] == "completed" and rows[0]["ended_at"] is not None
    events = await _fan_events(client)
    assert any(
        m.startswith(f"Fan purge started on {THERMO} after the cooling cycle — fan on for 5 min")
        for m in events
    )
    assert f"Fan purge ended on {THERMO} — completed; fan restored to auto" in events
    status = await (await client.get("/api/status")).json()
    assert next(z for z in status if z["thermostat_entity_id"] == THERMO)["fan_run"] is None


@pytest.mark.asyncio
async def test_heating_purge_uses_the_heating_minutes(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha, state="heat", current_temperature=66.0)
    await _add_room(client, fake_ha, "Bedroom", 66.0, target=70.0)
    await _configure(client, fan_purge_heat_min=3, fan_purge_cool_min=0)
    _set_thermostat(fake_ha, hvac_action="heating")
    await tick()
    _age_cycle(client)
    await _set_temp(fake_ha, "Bedroom", 70.0)
    _set_thermostat(fake_ha, hvac_action="idle")
    await tick()
    run = _engine(client).fan.run
    assert run is not None and run.direction == "heating"
    assert run.planned_end_at - run.started_at == timedelta(minutes=3)


@pytest.mark.asyncio
async def test_lengthening_the_purge_mid_run_extends_it(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    _age_run(client, 6)  # past the 5-minute end
    await _configure(client, fan_purge_cool_min=10)
    await tick()
    run = _engine(client).fan.run
    assert run is not None, "a longer setting keeps the run going"
    assert run.planned_end_at - run.started_at == timedelta(minutes=10)


@pytest.mark.asyncio
async def test_switching_the_purge_off_mid_run_ends_it(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    await _configure(client, fan_purge_cool_min=0)
    await tick()
    assert _engine(client).fan.run is None
    assert (await _fan_rows(client))[0]["end_reason"] == "turned off in settings"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("setup", "skip"),
    [
        ("short", "the cycle ran under 2 minutes"),
        ("never_ran", "the HVAC never reported heating or cooling during the cycle"),
        ("humid", "indoor humidity 65% is at or above the 60% limit"),
        ("off", "thermostat is off"),
    ],
)
async def test_purge_is_skipped_and_says_why(client, fake_ha, tick, setup, skip) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    if setup != "never_ran":
        _set_thermostat(fake_ha, hvac_action="cooling")
    await tick()
    if setup != "short":
        _age_cycle(client)
    if setup == "humid":
        _set_thermostat(fake_ha, current_humidity=65)
    await _set_temp(fake_ha, "Bedroom", 72.0)
    _set_thermostat(fake_ha, hvac_action="idle")
    if setup == "off":
        # The cycle ends, then the thermostat reads off by the time the fan
        # step runs: patch the read the gate uses.
        eng = _engine(client)
        real_terminate = eng._terminate_cycle

        async def terminate_then_off(conn, reason="completed"):
            await real_terminate(conn, reason)
            _set_thermostat(fake_ha, state="off")

        eng._terminate_cycle = terminate_then_off
    await tick()
    assert _engine(client).fan.run is None
    assert fake_ha.calls_for("set_fan_mode") == []
    assert f"Fan purge skipped on {THERMO} after the cooling cycle — {skip}" in (
        await _fan_events(client)
    )


@pytest.mark.asyncio
async def test_no_purge_after_a_timeout(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha, action="cooling")
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5, cycle_timeout_hours=1)
    await tick()
    _age_cycle(client, 120)  # past the one-hour timeout
    await tick()
    assert _engine(client)._cycle_log is None or _engine(client).cycle_state.value == "running"
    assert fake_ha.calls_for("set_fan_mode") == []
    assert not any("Fan purge" in m for m in await _fan_events(client))


@pytest.mark.asyncio
async def test_humidity_limit_ends_a_cooling_purge(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha, current_humidity=50)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    assert _engine(client).fan.run is not None
    _set_thermostat(fake_ha, current_humidity=61)
    await tick()
    assert _engine(client).fan.run is None
    assert (await _fan_rows(client))[0]["end_reason"] == (
        "indoor humidity 61% is at or above the 60% limit"
    )
    assert _fan_mode(fake_ha) == "auto"


@pytest.mark.asyncio
async def test_no_humidity_limit_and_unknown_humidity_both_allow_the_purge(
    client, fake_ha, tick
) -> None:
    _seed_thermostat(fake_ha)  # reports no humidity at all → the limit fails open
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5, fan_purge_max_humidity=None)
    await _cool_then_finish(client, fake_ha, tick)
    assert _engine(client).fan.run is not None


@pytest.mark.asyncio
async def test_unknown_humidity_runs_the_purge_and_says_so(client, fake_ha, tick) -> None:
    """No humidity anywhere: the limit cannot apply, and the Logs page says
    so rather than only the server log."""
    _seed_thermostat(fake_ha)  # reports no current_humidity
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)  # default 60% limit
    await _cool_then_finish(client, fake_ha, tick)
    assert _engine(client).fan.run is not None
    assert (
        f"Fan purge started on {THERMO} after the cooling cycle — fan on for 5 min; "
        "the thermostat reports no humidity, so the 60% humidity limit was not applied"
    ) in await _fan_events(client)


HUMIDITY_SENSOR = "sensor.hall_humidity"


def _seed_humidity(fake_ha, value: float, *, age_min: float = 0) -> None:
    fake_ha.seed_state(
        HUMIDITY_SENSOR,
        str(value),
        {"unit_of_measurement": "%", "device_class": "humidity"},
        last_updated=(datetime.now(UTC) - timedelta(minutes=age_min)).isoformat(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("thermostat", "sensor", "runs"),
    [(50, 65, False), (65, 50, True)],
)
async def test_a_picked_humidity_sensor_replaces_the_thermostat_reading(
    client, fake_ha, tick, thermostat, sensor, runs
) -> None:
    _seed_thermostat(fake_ha, current_humidity=thermostat)
    _seed_humidity(fake_ha, sensor)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5, fan_humidity_entity_id=HUMIDITY_SENSOR)
    await _cool_then_finish(client, fake_ha, tick)
    assert (_engine(client).fan.run is not None) is runs
    events = await _fan_events(client)
    if runs:
        assert not any("humidity" in m for m in events)
    else:
        assert (
            f"Fan purge skipped on {THERMO} after the cooling cycle — "
            "indoor humidity 65% is at or above the 60% limit"
        ) in events


@pytest.mark.asyncio
async def test_a_stale_humidity_sensor_skips_the_cooling_purge(client, fake_ha, tick) -> None:
    """A picked sensor that stopped reporting blocks the purge instead of
    letting it run unchecked: a skipped purge costs a few minutes of fan."""
    _seed_thermostat(fake_ha, current_humidity=40)
    _seed_humidity(fake_ha, 45)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5, fan_humidity_entity_id=HUMIDITY_SENSOR)
    _seed_humidity(fake_ha, 45, age_min=120)  # past the 30-minute staleness rule
    await _cool_then_finish(client, fake_ha, tick)
    assert _engine(client).fan.run is None
    assert fake_ha.calls_for("set_fan_mode") == []
    assert (
        f"Fan purge skipped on {THERMO} after the cooling cycle — "
        f"the humidity sensor {HUMIDITY_SENSOR} has no fresh reading"
    ) in await _fan_events(client)


@pytest.mark.asyncio
async def test_a_humidity_sensor_going_stale_ends_a_cooling_purge(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha)
    _seed_humidity(fake_ha, 45)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5, fan_humidity_entity_id=HUMIDITY_SENSOR)
    await _cool_then_finish(client, fake_ha, tick)
    assert _engine(client).fan.run is not None
    _seed_humidity(fake_ha, 45, age_min=120)
    await tick()
    assert _engine(client).fan.run is None
    assert (await _fan_rows(client))[0]["end_reason"] == (
        f"the humidity sensor {HUMIDITY_SENSOR} has no fresh reading"
    )
    assert _fan_mode(fake_ha) == "auto"


@pytest.mark.asyncio
async def test_a_heating_purge_ignores_the_humidity_sensor(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha, state="heat", current_temperature=66.0)
    _seed_humidity(fake_ha, 45)
    await _add_room(client, fake_ha, "Bedroom", 66.0, target=70.0)
    await _configure(client, fan_purge_heat_min=3, fan_humidity_entity_id=HUMIDITY_SENSOR)
    _seed_humidity(fake_ha, 99, age_min=120)  # humid AND stale: neither matters for heat
    _set_thermostat(fake_ha, hvac_action="heating")
    await tick()
    _age_cycle(client)
    await _set_temp(fake_ha, "Bedroom", 70.0)
    _set_thermostat(fake_ha, hvac_action="idle")
    await tick()
    run = _engine(client).fan.run
    assert run is not None and run.direction == "heating"
    assert not any("humidity" in m for m in await _fan_events(client))


@pytest.mark.asyncio
async def test_purge_holds_a_room_already_past_its_target(client, fake_ha, tick) -> None:
    """Two rooms: the cycle's room plus a second that is already cool enough.
    The purge pushes cold air, so the over-cooled room is held closed."""
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _add_room(client, fake_ha, "Office", 71.0, vents=2, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    run = _engine(client).fan.run
    assert run is not None
    # Office (71 °F, cooling target 72 with a 0.5 band) is past its band edge;
    # its two vents are held, Bedroom's stays open for the airflow floor.
    assert run.held_vents == ["cover.office_vent_0", "cover.office_vent_1"]
    assert fake_ha.get_state("cover.office_vent_0")["state"] == "closed"
    assert fake_ha.get_state("cover.bedroom_vent_0")["state"] == "open"
    rows = await _fan_rows(client)
    assert json.loads(rows[0]["held_vents"]) == run.held_vents
    events = await _fan_events(client)
    assert any(m.startswith("Holding vents closed in Office during the fan purge") for m in events)

    # The idle reconcile leaves a held vent alone.
    await _configure(client, reconciliation_interval_min=1)
    _engine(client)._last_reconcile_at = None
    await tick()
    assert fake_ha.get_state("cover.office_vent_0")["state"] == "closed"

    # When the run ends, the held vents re-open.
    _age_run(client, 6)
    await tick()
    assert _engine(client).fan.run is None
    assert fake_ha.get_state("cover.office_vent_0")["state"] == "open"
    assert fake_ha.get_state("cover.office_vent_1")["state"] == "open"


@pytest.mark.asyncio
async def test_purge_ends_when_a_hard_limit_room_cannot_be_held(client, fake_ha, tick) -> None:
    """A room past its band edge with no smart vents cannot be protected."""
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _add_room(client, fake_ha, "Den", 71.0, vents=0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    assert _engine(client).fan.run is None
    assert any(
        "Den is at its comfort-band edge 71.5°F and has no smart vents to close" in m
        for m in await _fan_events(client)
    )


@pytest.mark.asyncio
async def test_purge_ends_mid_run_when_protection_becomes_infeasible(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    # Den has no schedule, so it is judged against the safety envelope
    # (min_setpoint 60 + its 0.5 band when the purge pushes it cooler).
    await _add_room(client, fake_ha, "Den", 70.0, vents=0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    assert _engine(client).fan.run is not None
    await _set_temp(fake_ha, "Den", 60.0)  # now at the envelope, no vents
    await tick()
    assert _engine(client).fan.run is None
    assert (await _fan_rows(client))[0]["end_reason"] == (
        "protection infeasible: Den is at the safety envelope 60.5°F and has no smart vents "
        "to close"
    )


@pytest.mark.asyncio
async def test_a_hard_limit_room_that_would_breach_the_floor_ends_the_run(
    client, fake_ha, tick
) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, vents=0, target=72.0)
    await _add_room(client, fake_ha, "Office", 71.0, vents=1, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick, room="Bedroom")
    assert _engine(client).fan.run is None
    assert any(
        "Office is at its comfort-band edge 71.5°F and closing its vents would breach "
        "the airflow floor (1 must stay open)" in m
        for m in await _fan_events(client)
    )


# ---------------------------------------------------------------------------
# Supervising a run
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_manual_fan_change_is_left_alone(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    await tick()  # confirmed
    _set_thermostat(fake_ha, fan_mode="auto")  # someone turned it back by hand
    fake_ha.reset_calls()
    await tick()
    assert _engine(client).fan.run is None
    assert fake_ha.calls_for("set_fan_mode") == []
    assert f"Fan purge ended on {THERMO} — manual override; fan left as it is" in (
        await _fan_events(client)
    )


@pytest.mark.asyncio
async def test_an_unconfirmed_run_is_abandoned_after_the_grace(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha)
    fake_ha.reflect_fan_mode = False  # the thermostat ignores the command
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    await tick()  # inside the grace: still waiting
    assert _engine(client).fan.run is not None
    _age_run(client, 2.5)
    await tick()
    assert _engine(client).fan.run is None
    assert (await _fan_rows(client))[0]["end_reason"] == "not confirmed"


@pytest.mark.asyncio
async def test_a_cycle_starting_ends_the_run_first(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _add_room(client, fake_ha, "Office", 71.0, vents=2, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    assert _engine(client).fan.run.held_vents
    _engine(client)._last_cycle_ended_at = datetime.now(UTC) - timedelta(hours=1)
    await _set_temp(fake_ha, "Bedroom", 79.0)  # needs cooling again
    _set_thermostat(fake_ha, hvac_action="cooling")
    await tick()
    eng = _engine(client)
    assert eng.cycle_state.value == "running"
    assert eng.fan.run is None
    assert (await _fan_rows(client))[0]["end_reason"] == "cycle starting"


@pytest.mark.asyncio
async def test_thermostat_turned_off_ends_the_run(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    _set_thermostat(fake_ha, state="off")
    await tick()
    assert _engine(client).fan.run is None
    assert (await _fan_rows(client))[0]["end_reason"] == "thermostat turned off"


@pytest.mark.asyncio
async def test_changing_the_fan_mode_setting_ends_the_run(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    await _configure(client, fan_on_mode="auto")
    await tick()
    assert _engine(client).fan.run is None
    assert (await _fan_rows(client))[0]["end_reason"] == "fan mode setting changed"


@pytest.mark.asyncio
async def test_the_closed_vent_watchdog_ends_a_run(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _add_room(client, fake_ha, "Office", 71.0, vents=2, target=72.0)
    await _configure(client, fan_purge_cool_min=30, max_vent_closed_min=10)
    await _cool_then_finish(client, fake_ha, tick)
    fan = _engine(client).fan
    assert fan.run.held_vents
    for vid in fan._held_since:
        fan._held_since[vid] -= timedelta(minutes=11)
    await tick()
    assert fan.run is None
    assert (await _fan_rows(client))[0]["end_reason"] == (
        "vent cover.office_vent_0 reached max_vent_closed_min"
    )


@pytest.mark.asyncio
async def test_an_unavailable_thermostat_keeps_the_run_until_its_end(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _add_room(client, fake_ha, "Office", 71.0, vents=2, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    fan = _engine(client).fan
    fake_ha.seed_state(THERMO, "unavailable", {})
    await tick()
    assert fan.run is not None, "nothing can be commanded or confirmed — keep the run"

    # At its planned end the held vents re-open and the restore waits.
    _age_run(client, 6)
    fake_ha.reset_calls()
    await tick()
    assert fan.run is None
    assert fake_ha.calls_for("set_fan_mode") == []
    assert fake_ha.get_state("cover.office_vent_0")["state"] == "open"
    assert fan._pending_restore == ("auto", "on", None)
    assert (await _fan_rows(client))[0]["end_reason"] == (
        "completed while the thermostat was unavailable"
    )
    assert (
        f"Fan purge ended on {THERMO} — completed while the thermostat was unavailable; "
        "the fan goes back to auto once the thermostat is available"
    ) in await _fan_events(client)

    # Back online and still on: the restore lands.
    _seed_thermostat(fake_ha, fan_mode="on")
    await tick()
    assert fan._pending_restore is None
    assert _fan_mode(fake_ha) == "auto"
    assert f"Fan on {THERMO} restored to 'auto'" in await _fan_events(client)


@pytest.mark.asyncio
async def test_an_unavailable_thermostat_does_not_outlast_the_vent_watchdog(
    client, fake_ha, tick
) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _add_room(client, fake_ha, "Office", 71.0, vents=2, target=72.0)
    await _configure(client, fan_purge_cool_min=30, max_vent_closed_min=10)
    await _cool_then_finish(client, fake_ha, tick)
    fan = _engine(client).fan
    for vid in fan._held_since:
        fan._held_since[vid] -= timedelta(minutes=11)
    fake_ha.seed_state(THERMO, "unavailable", {})
    await tick()
    assert fan.run is None
    assert fake_ha.get_state("cover.office_vent_0")["state"] == "open"


# ---------------------------------------------------------------------------
# Idle circulation
# ---------------------------------------------------------------------------


async def _circulation_zone(client, fake_ha, tick, **config) -> None:
    _seed_thermostat(fake_ha, state="heat")
    await _add_room(client, fake_ha, "Bedroom", 70.0)
    await _add_room(client, fake_ha, "Office", 70.0, vents=2)
    await _configure(client, fan_circulation_min=10, fan_circulation_idle_min=60, **config)
    await tick()  # first look: starts the idle clock


def _idle_for(client, minutes: float) -> None:
    _engine(client).fan._last_activity_at = datetime.now(UTC) - timedelta(minutes=minutes)


@pytest.mark.asyncio
async def test_circulation_runs_once_the_fan_has_sat_idle(client, fake_ha, tick) -> None:
    await _circulation_zone(client, fake_ha, tick)
    fan = _engine(client).fan
    assert fan.run is None and fan.last_activity_at is not None
    _idle_for(client, 30)
    await tick()
    assert fan.run is None, "not idle long enough yet"
    _idle_for(client, 61)
    await tick()
    assert fan.run is not None and fan.run.kind == CIRCULATION
    assert fan.run.direction is None and fan.run.cycle_id is None
    assert any(
        m.startswith(f"Fan circulation started on {THERMO} after the fan sat idle 61 min")
        for m in await _fan_events(client)
    )
    _age_run(client, 11)
    await tick()
    assert fan.run is None and _fan_mode(fake_ha) == "auto"
    # The run itself counts as fan activity: no back-to-back runs.
    await tick()
    assert fan.run is None


@pytest.mark.asyncio
async def test_fan_activity_resets_the_idle_clock(client, fake_ha, tick) -> None:
    await _circulation_zone(client, fake_ha, tick)
    fan = _engine(client).fan
    _idle_for(client, 61)
    _set_thermostat(fake_ha, hvac_action="fan")  # the thermostat's own fan program
    await tick()
    assert fan.run is None
    assert datetime.now(UTC) - fan.last_activity_at < timedelta(minutes=1)


@pytest.mark.asyncio
async def test_a_fan_already_on_counts_as_activity(client, fake_ha, tick) -> None:
    await _circulation_zone(client, fake_ha, tick)
    fan = _engine(client).fan
    _idle_for(client, 61)
    _set_thermostat(fake_ha, fan_mode="on")
    await tick()
    assert fan.run is None
    assert datetime.now(UTC) - fan.last_activity_at < timedelta(minutes=1)


@pytest.mark.asyncio
async def test_quiet_hours_hold_circulation_and_end_a_run(
    client, fake_ha, tick, monkeypatch
) -> None:
    from backend.engine import fan_controller

    await _circulation_zone(
        client,
        fake_ha,
        tick,
        fan_circulation_quiet_start="22:00",
        fan_circulation_quiet_end="07:00",
    )
    fan = _engine(client).fan
    night = datetime(2026, 12, 23, 23, 30)
    day = datetime(2026, 12, 23, 12, 0)
    monkeypatch.setattr(fan_controller.tz, "now_local", lambda: night)
    _idle_for(client, 61)
    await tick()
    assert fan.run is None
    assert f"Fan circulation is due on {THERMO} but waiting — quiet hours" in (
        await _fan_events(client)
    )
    await tick()  # announced once per episode
    assert (await _fan_events(client)).count(
        f"Fan circulation is due on {THERMO} but waiting — quiet hours"
    ) == 1

    monkeypatch.setattr(fan_controller.tz, "now_local", lambda: day)
    await tick()
    assert fan.run is not None
    monkeypatch.setattr(fan_controller.tz, "now_local", lambda: night)
    await tick()
    assert fan.run is None
    assert (await _fan_rows(client))[0]["end_reason"] == "quiet hours"


@pytest.mark.asyncio
async def test_vacation_holds_circulation_unless_opted_in(client, fake_ha, tick) -> None:
    await _circulation_zone(client, fake_ha, tick)
    sched = client.app["scheduler"]
    fan = _engine(client).fan
    eng = _engine(client)
    eng._get_vacation_mode = lambda: True
    _idle_for(client, 61)
    await tick()
    assert fan.run is None
    assert f"Fan circulation is due on {THERMO} but waiting — vacation mode" in (
        await _fan_events(client)
    )
    await _configure(client, fan_circulation_in_vacation=True)
    await tick()
    assert fan.run is not None, "opted in: circulation runs during vacation"
    await _configure(client, fan_circulation_in_vacation=False)
    await tick()
    assert fan.run is None
    assert (await _fan_rows(client))[0]["end_reason"] == "vacation mode"
    assert sched is not None


@pytest.mark.asyncio
async def test_circulation_holds_the_room_it_would_push_past_its_target(
    client, fake_ha, tick
) -> None:
    """Mixing pulls every room toward the zone average. Office (71.8 °F, a
    72 °F schedule, inside its band so no cycle starts) sits above the 69.3 °F
    average, so mixing would cool it further below its target: its vents are
    held. The rooms with no target are nowhere near the safety envelope."""
    _seed_thermostat(fake_ha, state="heat")
    await _add_room(client, fake_ha, "Bedroom", 66.0)
    await _add_room(client, fake_ha, "Office", 71.8, vents=2, target=72.0)
    await _add_room(client, fake_ha, "Den", 70.0, vents=1)
    await _configure(client, fan_circulation_min=10)
    await tick()
    assert _engine(client).cycle_state.value == "idle"
    _idle_for(client, 61)
    await tick()
    run = _engine(client).fan.run
    assert run is not None
    assert run.held_vents == ["cover.office_vent_0", "cover.office_vent_1"]
    assert any(
        m == "Holding vents closed in Office during the fan circulation — the room is "
        "at its target 72.0°F"
        for m in await _fan_events(client)
    )


@pytest.mark.asyncio
async def test_circulation_leaves_rooms_near_the_average_alone(client, fake_ha, tick) -> None:
    """A room within the dead zone of the average gets no push; a room with no
    reading is skipped; neither is held."""
    _seed_thermostat(fake_ha, state="heat")
    await _add_room(client, fake_ha, "Bedroom", 70.0, target=70.1)
    await _add_room(client, fake_ha, "Office", 70.1, vents=2)
    await _add_room(client, fake_ha, "Den", 70.0)
    fake_ha.seed_state("sensor.den_temp", "unavailable", {"unit_of_measurement": "°F"})
    await _configure(client, fan_circulation_min=10)
    await tick()
    _idle_for(client, 61)
    await tick()
    run = _engine(client).fan.run
    assert run is not None and run.held_vents == []


@pytest.mark.asyncio
async def test_circulation_waits_when_no_fan_mode_runs_the_fan(client, fake_ha, tick) -> None:
    await _circulation_zone(client, fake_ha, tick)
    _set_thermostat(fake_ha, fan_modes=["auto", "low"])
    _idle_for(client, 61)
    await tick()
    assert _engine(client).fan.run is None
    assert (
        f"Fan circulation is due on {THERMO} but waiting — "
        "the thermostat reports no fan mode that runs the fan"
    ) in await _fan_events(client)


@pytest.mark.asyncio
async def test_an_explicit_fan_mode_is_used_and_checked(client, fake_ha, tick) -> None:
    await _circulation_zone(client, fake_ha, tick, fan_on_mode="low")
    _set_thermostat(fake_ha, fan_modes=["auto", "low"])
    _idle_for(client, 61)
    await tick()
    run = _engine(client).fan.run
    assert run is not None and run.fan_mode_on == "low"
    _age_run(client, 11)
    await tick()
    await _configure(client, fan_on_mode="turbo")
    _idle_for(client, 61)
    await tick()
    assert _engine(client).fan.run is None
    assert (
        f"Fan circulation is due on {THERMO} but waiting — "
        "the thermostat does not report fan mode 'turbo'"
    ) in await _fan_events(client)


@pytest.mark.asyncio
async def test_a_rejected_fan_command_closes_the_run(client, fake_ha, tick) -> None:
    await _circulation_zone(client, fake_ha, tick)
    fake_ha.fail_fan_mode = True
    _idle_for(client, 61)
    await tick()
    assert _engine(client).fan.run is None
    rows = await _fan_rows(client)
    assert rows[0]["end_reason"] == "command failed" and rows[0]["ended_at"] is not None
    assert (
        f"Fan circulation on {THERMO} could not start — Home Assistant rejected the fan mode 'on'"
    ) in await _fan_events(client)


@pytest.mark.asyncio
async def test_a_failed_restore_is_retried_until_it_lands(client, fake_ha, tick) -> None:
    await _circulation_zone(client, fake_ha, tick)
    fan = _engine(client).fan
    _idle_for(client, 61)
    await tick()
    assert fan.run is not None
    fake_ha.fail_fan_mode = True
    _age_run(client, 11)
    await tick()
    assert fan.run is None
    assert fan._pending_restore == ("auto", "on", None)
    events = await _fan_events(client)
    assert f"Could not restore the fan on {THERMO} to 'auto' — retrying every minute" in events
    assert (
        f"Fan circulation ended on {THERMO} — completed; restoring the fan to auto failed; retrying"
    ) in events

    # Still failing: no new run may start while the restore is pending.
    _idle_for(client, 120)
    await tick()
    assert fan.run is None and fan._restore_failures == 2

    fake_ha.fail_fan_mode = False
    await tick()
    assert fan._pending_restore is None and _fan_mode(fake_ha) == "auto"
    assert f"Fan on {THERMO} restored to 'auto' after 3 attempts" in await _fan_events(client)


@pytest.mark.asyncio
async def test_a_pending_restore_is_dropped_once_the_fan_is_off(client, fake_ha, tick) -> None:
    await _circulation_zone(client, fake_ha, tick)
    fan = _engine(client).fan
    fan._pending_restore = ("auto", "on", None)
    _set_thermostat(fake_ha, fan_mode="auto")
    await tick()
    assert fan._pending_restore is None
    assert fake_ha.calls_for("set_fan_mode") == []


@pytest.mark.asyncio
async def test_a_still_failing_restore_is_logged_again_every_hour(client, fake_ha, tick) -> None:
    from backend.engine.fan_controller import RESTORE_LOG_EVERY

    await _circulation_zone(client, fake_ha, tick)
    fan = _engine(client).fan
    _set_thermostat(fake_ha, fan_mode="on")
    fan._pending_restore = ("auto", "on", None)
    fan._restore_failures = RESTORE_LOG_EVERY - 1
    fake_ha.fail_fan_mode = True
    await tick()
    assert fan._restore_failures == RESTORE_LOG_EVERY
    assert (
        f"Still cannot restore the fan on {THERMO} to 'auto' after {RESTORE_LOG_EVERY} attempts"
    ) in await _fan_events(client)


@pytest.mark.asyncio
async def test_a_pending_restore_waits_while_the_thermostat_is_unavailable(
    client, fake_ha, tick
) -> None:
    await _circulation_zone(client, fake_ha, tick)
    fan = _engine(client).fan
    fan._pending_restore = ("auto", "on", None)
    fake_ha.seed_state(THERMO, "unavailable", {})
    await tick()
    assert fan._pending_restore == ("auto", "on", None)
    assert fake_ha.calls_for("set_fan_mode") == []


# ---------------------------------------------------------------------------
# System / developer mode and restarts
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_disabling_the_system_ends_the_run(client, fake_ha, tick) -> None:
    await _circulation_zone(client, fake_ha, tick)
    _idle_for(client, 61)
    await tick()
    assert _engine(client).fan.run is not None
    resp = await client.post("/api/system/enabled", json={"enabled": False})
    assert resp.status == 200
    assert _engine(client).fan.run is None
    assert _fan_mode(fake_ha) == "auto"


@pytest.mark.asyncio
async def test_entering_developer_mode_ends_a_real_run_with_a_real_restore(
    client, fake_ha, tick
) -> None:
    await _circulation_zone(client, fake_ha, tick)
    _idle_for(client, 61)
    await tick()
    assert _engine(client).fan.run is not None
    resp = await client.post("/api/system/dev-mode", json={"dev_mode": True})
    assert resp.status == 200
    assert _engine(client).fan.run is None
    assert _fan_mode(fake_ha) == "auto", "restored before writes became simulated"
    assert (await _fan_rows(client))[0]["end_reason"] == "developer mode enabled"


@pytest.mark.asyncio
async def test_a_developer_mode_run_is_simulated_end_to_end(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await client.post("/api/system/dev-mode", json={"dev_mode": True})
    # HVAC never reports cooling in dev mode — the purge still runs (simulated).
    await tick()
    _age_cycle(client)
    await _set_temp(fake_ha, "Bedroom", 72.0)
    await tick()
    fan = _engine(client).fan
    assert fan.run is not None
    assert fake_ha.calls_for("set_fan_mode") == [], "dev mode only logs the command"
    await tick()
    assert fan.run is not None, "no confirmation is expected in dev mode"

    # Leaving dev mode ends the simulated run without a real restore.
    resp = await client.post("/api/system/dev-mode", json={"dev_mode": False})
    assert resp.status == 200
    assert fan.run is None
    assert fake_ha.calls_for("set_fan_mode") == []
    assert any(
        "simulated in developer mode, so the fan is left as it is" in m
        for m in await _fan_events(client)
    )


@pytest.mark.asyncio
async def test_a_run_survives_a_restart(client, fake_ha, tick) -> None:
    await _circulation_zone(client, fake_ha, tick)
    _idle_for(client, 61)
    await tick()
    eng = _engine(client)
    run = eng.fan.run
    # Simulate a restart: a fresh controller reloads the run from the DB.
    from backend.engine.fan_controller import FanController

    eng._fan = FanController(eng)
    await eng._fan.restore(_conn(client))
    assert eng.fan.run is not None and eng.fan.run.id == run.id
    assert eng.fan._loaded is True
    await tick()  # HA still shows the fan on → confirmed again
    assert eng.fan._confirmed is True
    _age_run(client, 11)
    await tick()
    assert eng.fan.run is None and _fan_mode(fake_ha) == "auto"


@pytest.mark.asyncio
async def test_a_restarted_run_whose_fan_is_off_is_closed_untouched(client, fake_ha, tick) -> None:
    await _circulation_zone(client, fake_ha, tick)
    _idle_for(client, 61)
    await tick()
    eng = _engine(client)
    from backend.engine.fan_controller import FanController

    eng._fan = FanController(eng)
    await eng._fan.restore(_conn(client))
    _set_thermostat(fake_ha, fan_mode="auto")  # changed while Plenum was down
    fake_ha.reset_calls()
    await tick()
    assert eng.fan.run is None
    assert fake_ha.calls_for("set_fan_mode") == []
    assert (await _fan_rows(client))[0]["end_reason"] == "fan not on after restart"


@pytest.mark.asyncio
async def test_restore_seeds_the_idle_clock_and_closes_duplicate_runs(
    client, fake_ha, tick
) -> None:
    await _circulation_zone(client, fake_ha, tick)
    conn = _conn(client)
    from backend.engine.fan_controller import FanController
    from backend.models import FanRun

    now = datetime.now(UTC)
    older = FanRun(
        id="run-old",
        thermostat_entity_id=THERMO,
        kind=CIRCULATION,
        started_at=now - timedelta(minutes=30),
        planned_end_at=now - timedelta(minutes=20),
        fan_mode_on="on",
        fan_mode_before="auto",
    )
    newer = FanRun(
        id="run-new",
        thermostat_entity_id=THERMO,
        kind=CIRCULATION,
        started_at=now - timedelta(minutes=5),
        planned_end_at=now + timedelta(minutes=5),
        fan_mode_on="on",
        fan_mode_before="auto",
        held_vents=["cover.office_vent_0"],
    )
    await db.insert_fan_run(conn, older)
    await db.insert_fan_run(conn, newer)
    eng = _engine(client)
    fan = FanController(eng)
    await fan.restore(conn)
    assert fan.run is not None and fan.run.id == "run-new"
    assert set(fan._held_since) == {"cover.office_vent_0"}
    rows = {r["id"]: r for r in await _fan_rows(client)}
    assert rows["run-old"]["end_reason"] == "duplicate open run"
    assert rows["run-new"]["ended_at"] is None


@pytest.mark.asyncio
async def test_restore_without_any_history_leaves_the_idle_clock_unset(client, fake_ha) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 70.0)
    await client.app["scheduler"]._sync_engines()
    from backend.engine.fan_controller import FanController

    fan = FanController(_engine(client))
    await fan.restore(_conn(client))
    assert fan.last_activity_at is None and fan.run is None


@pytest.mark.asyncio
async def test_restore_seeds_the_idle_clock_from_the_latest_end(client, fake_ha, tick) -> None:
    await _circulation_zone(client, fake_ha, tick)
    _idle_for(client, 61)
    await tick()
    _age_run(client, 11)
    await tick()  # one completed run on record
    from backend.engine.fan_controller import FanController

    ended = (await _fan_rows(client))[0]["ended_at"]
    fan = FanController(_engine(client))
    await fan.restore(_conn(client))
    assert fan.last_activity_at is not None
    assert fan.last_activity_at.isoformat().startswith(ended[:19])


@pytest.mark.asyncio
async def test_a_failing_restore_read_is_logged_not_raised(client, fake_ha, monkeypatch) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 70.0)
    await client.app["scheduler"]._sync_engines()
    from backend.engine.fan_controller import FanController

    async def boom(*_a, **_k):
        raise RuntimeError("db gone")

    monkeypatch.setattr(db, "get_open_fan_runs", boom)
    fan = FanController(_engine(client))
    await fan.restore(_conn(client))
    assert fan.run is None


@pytest.mark.asyncio
async def test_a_fan_step_fault_never_breaks_the_tick(client, fake_ha, tick, monkeypatch) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    eng = _engine(client) if THERMO in client.app["scheduler"]._engines else None
    await tick()
    eng = _engine(client)

    async def boom(_conn):
        raise RuntimeError("fan step bug")

    monkeypatch.setattr(eng._fan, "step", boom)
    await tick()  # must not raise, and the cycle keeps running
    assert eng.cycle_state.value == "running"
