# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fan controller paths the end-to-end tests in ``test_fan_circulation.py``
do not reach on their own (Issue #779): rare timings, the defensive guards,
and what happens when a database or Home Assistant call fails mid-run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from backend import db
from backend.engine.fan_controller import FanController, FinishedCycle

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
    _fan_mode,
    _fan_rows,
    _idle_for,
    _seed_thermostat,
    _set_thermostat,
)


def _finished(*, ended_ago_min: float = 0.0, ran_min: float = 10.0) -> FinishedCycle:
    ended = datetime.now(UTC) - timedelta(minutes=ended_ago_min)
    return FinishedCycle(
        cycle_id="cycle-x",
        mode="cooling",
        reason="completed",
        started_at=ended - timedelta(minutes=ran_min),
        ended_at=ended,
        hvac_ran=True,
    )


async def _idle_purge_zone(client, fake_ha, tick, **attrs) -> None:
    """A zone at its target (no cycle starts) with a cooling purge set."""
    _seed_thermostat(fake_ha, **attrs)
    await _add_room(client, fake_ha, "Bedroom", 72.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await tick()


# ---------------------------------------------------------------------------
# Purge start: settings, timing and gates
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_cooling_cycle_with_only_a_heating_purge_set_does_nothing(
    client, fake_ha, tick
) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_heat_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    assert _engine(client).fan.run is None
    assert fake_ha.calls_for("set_fan_mode") == []
    assert await _fan_events(client) == [], "a purge that is off is not 'skipped'"


@pytest.mark.asyncio
async def test_a_cycle_end_seen_too_late_is_not_purged(client, fake_ha, tick) -> None:
    """A tick that raises before the fan step leaves the cycle end for a
    later tick; by then the residual heat or cold is gone."""
    await _idle_purge_zone(client, fake_ha, tick)
    fan = _engine(client).fan
    fan._finished = _finished(ended_ago_min=6)
    await fan.step(_conn(client))
    assert fan.run is None
    assert (
        f"Fan purge skipped on {THERMO} after the cooling cycle — the cycle ended too long ago"
    ) in await _fan_events(client)


@pytest.mark.asyncio
async def test_a_cycle_end_seen_while_the_system_is_off_starts_nothing_quietly(
    client, fake_ha, tick
) -> None:
    await _idle_purge_zone(client, fake_ha, tick)
    resp = await client.post("/api/system/enabled", json={"enabled": False})
    assert resp.status == 200
    fan = _engine(client).fan
    fan._finished = _finished()
    await fan.step(_conn(client))
    assert fan.run is None
    assert await _fan_events(client) == []
    assert fake_ha.calls_for("set_fan_mode") == []


@pytest.mark.asyncio
async def test_a_purge_is_skipped_when_the_fan_is_already_on(client, fake_ha, tick) -> None:
    """Someone keeps the fan on by hand: the purge has nothing to add and
    must not take ownership of a fan mode it would later "restore"."""
    _seed_thermostat(fake_ha, fan_mode="on")
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    assert _engine(client).fan.run is None
    assert fake_ha.calls_for("set_fan_mode") == []
    assert (
        f"Fan purge skipped on {THERMO} after the cooling cycle — fan already on"
    ) in await _fan_events(client)


@pytest.mark.asyncio
async def test_a_purge_waits_behind_a_failed_restore(client, fake_ha, tick) -> None:
    await _idle_purge_zone(client, fake_ha, tick, fan_mode="on")
    fan = _engine(client).fan
    fan._pending_restore = ("auto", "on", None)
    fake_ha.fail_fan_mode = True
    fan._finished = _finished()
    await fan.step(_conn(client))
    assert fan.run is None
    assert fan._pending_restore == ("auto", "on", None)
    assert (
        f"Fan purge skipped on {THERMO} after the cooling cycle — fan restore pending"
    ) in await _fan_events(client)


@pytest.mark.asyncio
async def test_the_start_gate_refuses_a_busy_or_unreachable_thermostat(
    client, fake_ha, tick, monkeypatch
) -> None:
    await _idle_purge_zone(client, fake_ha, tick)
    fan = _engine(client).fan
    tc = await db.get_thermostat_config(_conn(client), THERMO)
    state = fake_ha.get_state(THERMO)
    assert fan._start_gate(tc, state) is None
    assert fan._start_gate(tc, {"state": "unavailable", "attributes": {}}) == (
        "thermostat unavailable"
    )
    monkeypatch.setattr(fan, "_engine_idle", lambda: False)
    assert fan._start_gate(tc, state) == "cycle running"
    monkeypatch.setattr(fan, "_enabled", lambda: False)
    assert fan._start_gate(tc, state) == "system disabled"


# ---------------------------------------------------------------------------
# Supervising a run
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_run_reloaded_with_the_system_off_ends_and_restores(client, fake_ha, tick) -> None:
    """After a restart with the system switched off, Plenum still undoes its
    own fan change — the same exception the cycle abort makes."""
    await _circulation_zone(client, fake_ha, tick)
    _idle_for(client, 61)
    await tick()
    eng = _engine(client)
    assert eng.fan.run is not None and _fan_mode(fake_ha) == "on"
    client.app["scheduler"]._system_enabled = False
    eng._fan = FanController(eng)
    await eng._fan.restore(_conn(client))
    await tick()
    assert eng.fan.run is None
    assert _fan_mode(fake_ha) == "auto"
    assert (await _fan_rows(client))[0]["end_reason"] == "system disabled"


@pytest.mark.asyncio
async def test_a_run_reloaded_beside_a_running_cycle_ends(
    client, fake_ha, tick, monkeypatch
) -> None:
    """Both can be open after a restart only when closing the run failed as
    the cycle started; the cycle wins."""
    await _circulation_zone(client, fake_ha, tick)
    _idle_for(client, 61)
    await tick()
    fan = _engine(client).fan
    tc = await db.get_thermostat_config(_conn(client), THERMO)
    state = fake_ha.get_state(THERMO)
    monkeypatch.setattr(fan, "_engine_idle", lambda: False)
    assert fan._end_reason(tc, fan.run, state, datetime.now(UTC)) == "cycle running"


@pytest.mark.asyncio
async def test_held_vents_under_the_watchdog_limit_keep_the_run(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _add_room(client, fake_ha, "Office", 71.0, vents=2, target=72.0)
    await _configure(client, fan_purge_cool_min=30, max_vent_closed_min=10)
    await _cool_then_finish(client, fake_ha, tick)
    fan = _engine(client).fan
    assert len(fan.run.held_vents) == 2
    for vid in fan._held_since:
        fan._held_since[vid] -= timedelta(minutes=5)
    await tick()
    assert fan.run is not None, "both vents are inside the 10-minute limit"


@pytest.mark.asyncio
async def test_a_room_at_its_target_with_no_vents_does_not_block_a_purge(
    client, fake_ha, tick
) -> None:
    """Den is already a little past its cooling target, but still inside its
    band: it cannot be held (no smart vents) and does not need to be."""
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _add_room(client, fake_ha, "Den", 71.8, vents=0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    run = _engine(client).fan.run
    assert run is not None and run.held_vents == []


# ---------------------------------------------------------------------------
# Ending a run: fan restore and vent re-open when something fails
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_run_with_no_known_fan_mode_ends_without_a_restore(client, fake_ha, tick) -> None:
    """The thermostat showed no fan mode before the run, and by its end
    reports no mode other than on: nothing sensible to put back."""
    _seed_thermostat(fake_ha, fan_mode=None)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    fan = _engine(client).fan
    assert fan.run is not None and fan.run.fan_mode_before is None
    _set_thermostat(fake_ha, fan_modes=["on"])
    _age_run(client, 6)
    fake_ha.reset_calls()
    await tick()
    assert fan.run is None and fan._pending_restore is None
    assert fake_ha.calls_for("set_fan_mode") == []
    assert f"Fan purge ended on {THERMO} — completed; no fan mode to restore" in (
        await _fan_events(client)
    )


@pytest.mark.asyncio
async def test_an_unavailable_end_with_no_known_mode_queues_nothing(client, fake_ha, tick) -> None:
    _seed_thermostat(fake_ha, fan_mode=None)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    fan = _engine(client).fan
    fake_ha.seed_state(THERMO, "unavailable", {})
    _age_run(client, 6)
    await tick()
    assert fan.run is None and fan._pending_restore is None
    assert (
        f"Fan purge ended on {THERMO} — completed while the thermostat was unavailable; "
        "no fan mode to restore"
    ) in await _fan_events(client)


@pytest.mark.asyncio
async def test_a_failed_close_is_logged_and_the_fan_still_restored(
    client, fake_ha, tick, monkeypatch
) -> None:
    await _circulation_zone(client, fake_ha, tick)
    _idle_for(client, 61)
    await tick()
    fan = _engine(client).fan
    assert fan.run is not None

    async def boom(*_a, **_k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(db, "close_fan_run", boom)
    _age_run(client, 11)
    await tick()
    assert fan.run is None
    assert _fan_mode(fake_ha) == "auto"
    # The row stays open; a restart finds the fan off and closes it untouched.
    assert (await _fan_rows(client))[0]["ended_at"] is None


@pytest.mark.asyncio
async def test_a_failed_vent_reopen_is_logged_and_the_run_still_ends(
    client, fake_ha, tick, monkeypatch
) -> None:
    _seed_thermostat(fake_ha)
    await _add_room(client, fake_ha, "Bedroom", 78.0, target=72.0)
    await _add_room(client, fake_ha, "Office", 71.0, vents=2, target=72.0)
    await _configure(client, fan_purge_cool_min=5)
    await _cool_then_finish(client, fake_ha, tick)
    eng = _engine(client)
    assert eng.fan.run.held_vents

    async def boom(*_a, **_k):
        raise RuntimeError("cover service timed out")

    monkeypatch.setattr(eng._vent, "open_room_vents", boom)
    _age_run(client, 6)
    await tick()
    assert eng.fan.run is None
    assert eng.fan._held_since == {}
    assert _fan_mode(fake_ha) == "auto"


# ---------------------------------------------------------------------------
# Guards that only a direct call reaches
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_guards_with_no_run_are_no_ops(client, fake_ha, tick) -> None:
    await _idle_purge_zone(client, fake_ha, tick)
    fan = _engine(client).fan
    fan._pending_holds = {"cover.bedroom_vent_0": ("r1", "Bedroom", "at its target 72.0°F")}
    assert await fan._apply_pending_holds(_conn(client)) == []
    assert fan._pending_holds == {}
    await fan._end(_conn(client), "nothing to end", restore=True)
    assert fake_ha.calls_for("set_fan_mode") == []
    assert await _fan_rows(client) == []


@pytest.mark.asyncio
async def test_a_cycle_end_with_no_cycle_log_only_marks_activity(client, fake_ha, tick) -> None:
    await _idle_purge_zone(client, fake_ha, tick)
    fan = _engine(client).fan
    when = datetime.now(UTC) - timedelta(minutes=3)
    fan.note_cycle_finished(None, "cooling", "completed", when)
    assert fan._finished is None
    assert fan.last_activity_at == when


@pytest.mark.asyncio
async def test_a_run_without_an_event_logger_still_runs(client, fake_ha, tick) -> None:
    await _circulation_zone(client, fake_ha, tick)
    eng = _engine(client)
    eng._logger = None
    _idle_for(client, 61)
    await tick()
    assert eng.fan.run is not None
    _age_run(client, 11)
    await tick()
    assert eng.fan.run is None and _fan_mode(fake_ha) == "auto"
    assert [r["end_reason"] for r in await _fan_rows(client)] == ["completed"]


# ---------------------------------------------------------------------------
# Scheduler: entering developer mode
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dev_mode_still_switches_on_when_ending_a_run_fails(
    client, fake_ha, tick, monkeypatch
) -> None:
    await _circulation_zone(client, fake_ha, tick)
    eng = _engine(client)

    async def boom(*_a, **_k):
        raise RuntimeError("engine lock wedged")

    monkeypatch.setattr(eng, "end_fan_run", boom)
    resp = await client.post("/api/system/dev-mode", json={"dev_mode": True})
    assert resp.status == 200
    assert client.app["scheduler"].get_dev_mode() is True
    await client.post("/api/system/dev-mode", json={"dev_mode": False})
