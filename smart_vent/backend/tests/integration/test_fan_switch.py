# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fan runs through a fan switch instead of the thermostat's fan mode (Issue #779).

Some thermostats expose no fan mode to Home Assistant, and many add-on fan
controls are a plain on/off toggle (a relay on the blower's G wire, a
``fan.*`` entity, a helper). With ``fan_entity_id`` set, a run turns that
entity on and, at its end, back off; everything else about a run (when it
starts, comfort protection, the watchdog, restarts) is unchanged and pinned in
``test_fan_circulation.py``. The fake reflects ``turn_on`` / ``turn_off`` into
the entity's state, the way a real switch reports back.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from backend import db
from backend.engine.fan_controller import (
    CIRCULATION,
    CONFIRM_GRACE_SEC,
    PURGE,
    RESTORE_LOG_EVERY,
    FanController,
)

from .test_fan_circulation import (
    THERMO,
    _add_room,
    _age_run,
    _circulation_zone,
    _configure,
    _conn,
    _cool_then_finish,
    _engine,
    _fan_events,
    _fan_rows,
    _idle_for,
    _seed_thermostat,
    _set_thermostat,
)

SWITCH = "switch.hvac_fan"


def _seed_switch(fake_ha, state: str = "off", entity_id: str = SWITCH) -> None:
    fake_ha.seed_state(entity_id, state, {"friendly_name": "HVAC fan"})


def _switch(fake_ha, entity_id: str = SWITCH) -> str:
    state: str = fake_ha.get_state(entity_id)["state"]
    return state


def _switch_calls(fake_ha) -> list[tuple[str, str]]:
    return [
        (c.service, c.data["entity_id"])
        for c in fake_ha.calls
        if c.service in ("turn_on", "turn_off")
    ]


async def _switch_circulation(client, fake_ha, tick, **config) -> None:
    """A circulation zone whose runs go through ``SWITCH``, one run started."""
    _seed_switch(fake_ha)
    await _circulation_zone(client, fake_ha, tick, fan_entity_id=SWITCH, **config)
    _idle_for(client, 61)
    fake_ha.reset_calls()
    await tick()
    assert _engine(client).fan.run is not None


# ---------------------------------------------------------------------------
# A run turns the switch on, then off
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_purge_turns_the_fan_switch_on_then_off(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha, current_humidity=45)
    _seed_switch(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5, fan_entity_id=SWITCH)
    fake_ha.reset_calls()
    await _cool_then_finish(client, fake_ha, tick)

    fan = _engine(client).fan
    assert fan.run is not None and fan.run.kind == PURGE
    assert fan.run.fan_entity_id == SWITCH
    assert _switch_calls(fake_ha) == [("turn_on", SWITCH)]
    assert fake_ha.calls_for("set_fan_mode") == [], "the thermostat's fan mode is left alone"
    assert _switch(fake_ha) == "on"
    row = (await _fan_rows(client))[0]
    assert row["fan_entity_id"] == SWITCH
    assert row["fan_mode_on"] == "on" and row["fan_mode_before"] == "off"
    assert (
        f"Fan purge started on {THERMO} after the cooling cycle — {SWITCH} on for 5 min"
    ) in await _fan_events(client)
    status = await (await client.get("/api/status")).json()
    fan_run = next(z for z in status if z["thermostat_entity_id"] == THERMO)["fan_run"]
    assert fan_run["fan_entity_id"] == SWITCH and fan_run["fan_mode"] == "on"

    await tick()
    assert fan._confirmed is True, "the switch reading on confirms the run"
    _age_run(client, 6)
    fake_ha.reset_calls()
    await tick()
    assert fan.run is None
    assert _switch_calls(fake_ha) == [("turn_off", SWITCH)]
    assert _switch(fake_ha) == "off"
    assert (f"Fan purge ended on {THERMO} — completed; {SWITCH} turned off") in await _fan_events(
        client
    )


@pytest.mark.asyncio
async def test_a_thermostat_without_fan_modes_circulates_through_a_switch(
    client, fake_ha, tick
) -> None:
    """The switch is the way in for a thermostat Home Assistant cannot run
    the fan on: no ``fan_modes`` at all."""
    _seed_switch(fake_ha)
    fake_ha.seed_state(
        THERMO,
        "heat",
        {"current_temperature": 70.0, "temperature": 70.0, "hvac_action": "idle"},
    )
    await _add_room(client, fake_ha, "Bedroom", 70.0)
    await _configure(
        client, fan_circulation_min=10, fan_circulation_idle_min=60, fan_entity_id=SWITCH
    )
    await tick()
    _idle_for(client, 61)
    await tick()
    fan = _engine(client).fan
    assert fan.run is not None and fan.run.kind == CIRCULATION
    assert _switch(fake_ha) == "on"
    assert any(
        m.startswith(f"Fan circulation started on {THERMO} after the fan sat idle 61 min")
        and m.endswith(f"— {SWITCH} on for 10 min")
        for m in await _fan_events(client)
    )


@pytest.mark.parametrize("entity_id", ["fan.air_handler", "input_boolean.hvac_fan"])
@pytest.mark.asyncio
async def test_a_fan_or_helper_entity_works_like_a_switch(client, fake_ha, tick, entity_id) -> None:
    _seed_switch(fake_ha, entity_id=entity_id)
    await _circulation_zone(client, fake_ha, tick, fan_entity_id=entity_id)
    _idle_for(client, 61)
    await tick()
    assert _switch(fake_ha, entity_id) == "on"
    domain = entity_id.split(".", 1)[0]
    assert [c.domain for c in fake_ha.calls if c.service == "turn_on"] == [domain]
    _age_run(client, 11)
    await tick()
    assert _switch(fake_ha, entity_id) == "off"


@pytest.mark.asyncio
async def test_a_switch_run_does_not_need_the_thermostat_online(client, fake_ha, tick) -> None:
    """The switch is commanded and confirmed on its own, so the thermostat
    dropping off Home Assistant mid-run changes nothing."""
    await _switch_circulation(client, fake_ha, tick)
    fan = _engine(client).fan
    fake_ha.seed_state(THERMO, "unavailable", {})
    await tick()
    assert fan.run is not None and fan._confirmed is True
    _age_run(client, 11)
    await tick()
    assert fan.run is None and _switch(fake_ha) == "off"
    assert (await _fan_rows(client))[0]["end_reason"] == "completed"


# ---------------------------------------------------------------------------
# Gates
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_switch_that_is_already_on_counts_as_fan_activity(client, fake_ha, tick) -> None:
    _seed_switch(fake_ha)
    await _circulation_zone(client, fake_ha, tick, fan_entity_id=SWITCH)
    fan = _engine(client).fan
    _seed_switch(fake_ha, "on")  # someone turned the fan on by hand
    _idle_for(client, 61)
    fake_ha.reset_calls()
    await tick()
    assert fan.run is None
    assert _switch_calls(fake_ha) == []
    assert fan.last_activity_at is not None
    assert datetime.now(UTC) - fan.last_activity_at < timedelta(minutes=1)


@pytest.mark.asyncio
async def test_a_switch_that_is_already_on_blocks_a_purge_quietly(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha)
    _seed_switch(fake_ha, "on")
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5, fan_entity_id=SWITCH)
    await _cool_then_finish(client, fake_ha, tick)
    assert _engine(client).fan.run is None
    assert (
        f"Fan purge skipped on {THERMO} after the cooling cycle — fan already on"
    ) in await _fan_events(client)
    assert _switch(fake_ha) == "on", "a fan someone else turned on is left on"


@pytest.mark.asyncio
async def test_an_unavailable_switch_holds_circulation_and_says_so_once(
    client, fake_ha, tick
) -> None:
    _seed_switch(fake_ha, "unavailable")
    await _circulation_zone(client, fake_ha, tick, fan_entity_id=SWITCH)
    _idle_for(client, 61)
    await tick()
    await tick()
    assert _engine(client).fan.run is None
    waiting = (
        f"Fan circulation is due on {THERMO} but waiting — the fan switch {SWITCH} is unavailable"
    )
    assert (await _fan_events(client)).count(waiting) == 1

    _seed_switch(fake_ha, "off")
    await tick()
    assert _engine(client).fan.run is not None


@pytest.mark.asyncio
async def test_a_switch_removed_from_home_assistant_holds_circulation(
    client, fake_ha, tick
) -> None:
    _seed_switch(fake_ha)
    await _circulation_zone(client, fake_ha, tick, fan_entity_id=SWITCH)
    fake_ha._state.pop(SWITCH)
    _idle_for(client, 61)
    await tick()
    assert _engine(client).fan.run is None
    assert (
        f"Fan circulation is due on {THERMO} but waiting — the fan switch {SWITCH} is unavailable"
    ) in await _fan_events(client)


@pytest.mark.asyncio
async def test_a_switch_run_still_waits_for_a_pending_restore(client, fake_ha, tick) -> None:
    _seed_switch(fake_ha)
    await _circulation_zone(client, fake_ha, tick, fan_entity_id=SWITCH)
    fan = _engine(client).fan
    fake_ha.fail_switch = True
    fan._pending_restore = ("off", "on", SWITCH)
    _seed_switch(fake_ha, "on")
    _idle_for(client, 61)
    await tick()
    assert fan.run is None and fan._pending_restore is not None
    # With the switch reading on, the gate's answer is the pending restore.
    tc = await db.get_thermostat_config(_conn(client), THERMO)
    assert fan._start_gate(tc, fake_ha.get_state(THERMO)) == "fan restore pending"


@pytest.mark.asyncio
async def test_the_thermostat_being_off_still_blocks_a_switch_run(client, fake_ha, tick) -> None:
    _seed_switch(fake_ha)
    await _circulation_zone(client, fake_ha, tick, fan_entity_id=SWITCH)
    _set_thermostat(fake_ha, state="off")
    _idle_for(client, 61)
    await tick()
    assert _engine(client).fan.run is None
    assert _switch(fake_ha) == "off"
    assert (
        f"Fan circulation is due on {THERMO} but waiting — thermostat is off"
    ) in await _fan_events(client)


# ---------------------------------------------------------------------------
# Ending a run
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_switch_turned_off_by_hand_ends_the_run_untouched(client, fake_ha, tick) -> None:
    await _switch_circulation(client, fake_ha, tick)
    await tick()  # confirmed
    _seed_switch(fake_ha, "off")
    fake_ha.reset_calls()
    await tick()
    assert _engine(client).fan.run is None
    assert _switch_calls(fake_ha) == []
    assert (await _fan_rows(client))[0]["end_reason"] == "manual override"


@pytest.mark.asyncio
async def test_a_switch_that_never_reads_on_ends_unconfirmed(client, fake_ha, tick) -> None:
    fake_ha.reflect_switch = False
    await _switch_circulation(client, fake_ha, tick)
    run = _engine(client).fan.run
    run.started_at -= timedelta(seconds=CONFIRM_GRACE_SEC + 1)
    await tick()
    assert _engine(client).fan.run is None
    assert (await _fan_rows(client))[0]["end_reason"] == "not confirmed"
    assert _switch_calls(fake_ha)[-1] == ("turn_off", SWITCH)


@pytest.mark.asyncio
async def test_picking_another_switch_ends_the_run_and_turns_the_old_one_off(
    client, fake_ha, tick
) -> None:
    await _switch_circulation(client, fake_ha, tick)
    _seed_switch(fake_ha, entity_id="switch.other_fan")
    await _configure(client, fan_entity_id="switch.other_fan")
    fake_ha.reset_calls()
    await tick()
    assert (await _fan_rows(client))[0]["end_reason"] == "fan switch setting changed"
    assert ("turn_off", SWITCH) in _switch_calls(fake_ha)
    assert _switch(fake_ha) == "off"


@pytest.mark.asyncio
async def test_clearing_the_switch_ends_its_run(client, fake_ha, tick) -> None:
    await _switch_circulation(client, fake_ha, tick)
    await _configure(client, fan_entity_id=None)
    await tick()
    assert (await _fan_rows(client))[0]["end_reason"] == "fan switch setting changed"
    assert _switch(fake_ha) == "off"


@pytest.mark.asyncio
async def test_picking_a_switch_ends_a_fan_mode_run_and_restores_the_mode(
    client, fake_ha, tick
) -> None:
    await _circulation_zone(client, fake_ha, tick)
    _idle_for(client, 61)
    await tick()
    assert _engine(client).fan.run is not None
    _seed_switch(fake_ha)
    await _configure(client, fan_entity_id=SWITCH)
    await tick()
    assert (await _fan_rows(client))[0]["end_reason"] == "fan switch setting changed"
    assert fake_ha.get_state(THERMO)["attributes"]["fan_mode"] == "auto"
    assert _switch(fake_ha) == "off", "the new switch was never touched"


@pytest.mark.asyncio
async def test_the_fan_mode_setting_does_not_end_a_switch_run(client, fake_ha, tick) -> None:
    await _switch_circulation(client, fake_ha, tick)
    await _configure(client, fan_on_mode="auto")
    await tick()
    assert _engine(client).fan.run is not None


# ---------------------------------------------------------------------------
# An unavailable switch, failed commands and the restore retry
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_unavailable_switch_keeps_the_run_until_its_end(client, fake_ha, tick) -> None:
    await _switch_circulation(client, fake_ha, tick)
    fan = _engine(client).fan
    _seed_switch(fake_ha, "unavailable")
    await tick()
    assert fan.run is not None, "nothing can be commanded or confirmed — keep the run"

    _age_run(client, 11)
    fake_ha.reset_calls()
    await tick()
    assert fan.run is None
    assert _switch_calls(fake_ha) == []
    assert fan._pending_restore == ("off", "on", SWITCH)
    assert (await _fan_rows(client))[0]["end_reason"] == (
        f"completed while {SWITCH} was unavailable"
    )
    assert (
        f"Fan circulation ended on {THERMO} — completed while {SWITCH} was unavailable; "
        f"{SWITCH} is turned off once it is available"
    ) in await _fan_events(client)

    # Still unavailable: the restore waits.
    await tick()
    assert fan._pending_restore is not None and _switch_calls(fake_ha) == []

    # Back and still on: the restore lands.
    _seed_switch(fake_ha, "on")
    await tick()
    assert fan._pending_restore is None
    assert _switch(fake_ha) == "off"
    assert f"{SWITCH} turned off" in await _fan_events(client)


@pytest.mark.asyncio
async def test_a_pending_switch_restore_is_dropped_once_the_switch_is_off(
    client, fake_ha, tick
) -> None:
    _seed_switch(fake_ha)
    await _circulation_zone(client, fake_ha, tick, fan_entity_id=SWITCH)
    fan = _engine(client).fan
    fan._pending_restore = ("off", "on", SWITCH)
    fake_ha.reset_calls()
    await tick()
    assert fan._pending_restore is None
    assert _switch_calls(fake_ha) == []


@pytest.mark.asyncio
async def test_a_failed_switch_command_closes_the_run(client, fake_ha, tick) -> None:
    _seed_switch(fake_ha)
    await _circulation_zone(client, fake_ha, tick, fan_entity_id=SWITCH)
    fake_ha.fail_switch = True
    _idle_for(client, 61)
    await tick()
    assert _engine(client).fan.run is None
    rows = await _fan_rows(client)
    assert rows[0]["end_reason"] == "command failed" and rows[0]["ended_at"] is not None
    assert (
        f"Fan circulation on {THERMO} could not start — Home Assistant could not turn on {SWITCH}"
    ) in await _fan_events(client)


@pytest.mark.asyncio
async def test_a_failed_switch_restore_is_retried_until_it_lands(client, fake_ha, tick) -> None:
    await _switch_circulation(client, fake_ha, tick)
    fan = _engine(client).fan
    fake_ha.fail_switch = True
    _age_run(client, 11)
    await tick()
    assert fan.run is None
    assert fan._pending_restore == ("off", "on", SWITCH)
    events = await _fan_events(client)
    assert f"Could not turn {SWITCH} off — retrying every minute" in events
    assert (
        f"Fan circulation ended on {THERMO} — completed; turning {SWITCH} off failed; retrying"
    ) in events

    fan._restore_failures = RESTORE_LOG_EVERY - 1
    await tick()
    assert (
        f"Still cannot turn {SWITCH} off after {RESTORE_LOG_EVERY} attempts"
    ) in await _fan_events(client)

    fake_ha.fail_switch = False
    await tick()
    assert fan._pending_restore is None and _switch(fake_ha) == "off"
    assert (f"{SWITCH} turned off after {RESTORE_LOG_EVERY + 1} attempts") in await _fan_events(
        client
    )


# ---------------------------------------------------------------------------
# Developer mode and restarts
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_developer_mode_switch_run_only_logs_the_command(client, fake_ha, tick) -> None:
    _seed_switch(fake_ha)
    await _circulation_zone(client, fake_ha, tick, fan_entity_id=SWITCH)
    resp = await client.post("/api/system/dev-mode", json={"dev_mode": True})
    assert resp.status == 200
    _idle_for(client, 61)
    fake_ha.reset_calls()
    await tick()
    fan = _engine(client).fan
    assert fan.run is not None and fan.run.fan_entity_id == SWITCH
    assert _switch_calls(fake_ha) == [] and _switch(fake_ha) == "off"
    cur = await _conn(client).execute(
        "SELECT message FROM event_log WHERE category = 'dev' ORDER BY id"
    )
    assert f"Would turn on {SWITCH}" in [r[0] for r in await cur.fetchall()]


@pytest.mark.asyncio
async def test_a_switch_run_survives_a_restart(client, fake_ha, tick) -> None:
    await _switch_circulation(client, fake_ha, tick)
    eng = _engine(client)
    run_id = eng.fan.run.id
    eng._fan = FanController(eng)
    await eng._fan.restore(_conn(client))
    assert eng.fan.run is not None and eng.fan.run.fan_entity_id == SWITCH
    await tick()  # the switch still reads on → confirmed again
    assert eng.fan._confirmed is True and eng.fan.run.id == run_id
    _age_run(client, 11)
    await tick()
    assert eng.fan.run is None and _switch(fake_ha) == "off"


@pytest.mark.asyncio
async def test_a_restarted_switch_run_whose_switch_is_off_is_closed_untouched(
    client, fake_ha, tick
) -> None:
    await _switch_circulation(client, fake_ha, tick)
    eng = _engine(client)
    eng._fan = FanController(eng)
    await eng._fan.restore(_conn(client))
    _seed_switch(fake_ha, "off")  # turned off while Plenum was down
    fake_ha.reset_calls()
    await tick()
    assert eng.fan.run is None
    assert _switch_calls(fake_ha) == []
    assert (await _fan_rows(client))[0]["end_reason"] == "fan not on after restart"
