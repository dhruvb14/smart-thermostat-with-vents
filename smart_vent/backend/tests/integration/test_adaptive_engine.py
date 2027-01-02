# SPDX-License-Identifier: AGPL-3.0-or-later
"""Adaptive vent control inside the real engine (Issue #808), end to end.

Drives the real ``CycleEngine`` with the room simulator from
``tests/sim/room_sim.py`` (the same harness and house as
``test_adaptive_scenarios.py``), and checks what the scenarios do not: a
restart in the middle of a cycle rebuilds the adaptive state from the DB, a
left-out room is brought back at most once, and the Rooms page's "closes vent
early by (now)" value is the margin the engine is using.

Every temperature is °F; nothing here converts units.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from backend import db
from backend.adaptive.thermal import CycleType, Fitted
from backend.engine.cycle_engine import (
    ADAPTIVE_BRING_BACK_ACTION,
    ADAPTIVE_CLOSE_REASON,
    ADAPTIVE_END_REOPEN_ACTION,
    CycleEngine,
)
from backend.tests.integration.test_adaptive_scenarios import (
    BACK_BEDROOM,
    MAIN_BEDROOM,
    OFFICE,
    THERMO,
    RoomSetup,
    Scenario,
    assert_common,
    cold_night,
    near_target,
    run_scenario,
)
from backend.tests.sim.room_sim import CyclePhysics, HouseSim, RoomPhysics


def _engine(client: Any) -> CycleEngine:
    eng: CycleEngine = client.app["scheduler"]._engines[THERMO]
    return eng


def _engine_of(client: Any):
    return lambda: client.app["scheduler"]._engines.get(THERMO)


async def _restart(client: Any) -> CycleEngine:
    """An add-on restart: a fresh engine restores the running cycle from the DB."""
    sched = client.app["scheduler"]
    new_eng: CycleEngine = sched._new_engine(THERMO, sched._vent_ctrl)
    await new_eng.restore_from_db(sched._db_conn)
    sched._engines[THERMO] = new_eng
    return new_eng


async def _run_until(house: HouseSim, client: Any, tick: Any, cond, limit: int = 60) -> None:
    for _ in range(limit):
        if cond():
            return
        await house.run(tick, _engine_of(client), 1)
    raise AssertionError("condition never met")


async def _events(client: Any, cycle_id: str | None, action: str) -> list:
    assert cycle_id is not None
    conn = client.app["scheduler"]._db_conn
    return [e for e in await db.get_cycle_vent_events(conn, cycle_id) if e.action == action]


async def _log_messages(client: Any, needle: str) -> list[str]:
    conn = client.app["scheduler"]._db_conn
    async with conn.execute("SELECT message FROM event_log ORDER BY id") as cur:
        return [r[0] for r in await cur.fetchall() if needle in r[0]]


def _other_room_finishes_first() -> Scenario:
    """Scenario 4: the main bedroom cools much faster alone than its model says."""
    fast_main = replace(
        MAIN_BEDROOM,
        cool=replace(
            MAIN_BEDROOM.cool,
            open_rate={**MAIN_BEDROOM.cool.open_rate, 0: Fitted(median=0.40, points=40)},
        ),
    )
    return Scenario(
        mode="cool",
        outside=45.0,
        rooms=[
            RoomSetup(BACK_BEDROOM, 72.5, 68.0),
            RoomSetup(fast_main, 75.0, 68.0),
            RoomSetup(OFFICE, 69.0, None),
        ],
        minutes=0,
        adaptive="ready",
        believed={"Main bedroom": MAIN_BEDROOM},
    )


# ----------------------------------------------------------------------
# The Rooms page's live margin
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_api_reports_the_margin_the_engine_is_using(
    client, fake_ha, tick, monkeypatch
) -> None:
    sc = replace(cold_night(adaptive="ready"), minutes=10)
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    eng = _engine(client)
    rid = house.room("Back bedroom").room_id
    margin = eng.adaptive_margin(rid, CycleType.COOL)
    assert margin is not None and 0 < margin <= 3.0
    assert eng.adaptive_margin(rid) == margin
    assert eng.adaptive_margin(rid, CycleType.HEAT) is None, "no heating cycle is running"

    resp = await client.get(f"/api/rooms/{rid}/adaptive")
    assert resp.status == 200
    body = await resp.json()
    assert body["cycle_types"]["cool"]["early_close_now_f"] == {
        "value": margin,
        "source": "learned",
    }
    assert body["cycle_types"]["heat"]["early_close_now_f"] == {"value": None, "source": "learned"}

    # Once the cycle ends there is no margin in use.
    await _run_until(house, client, tick, lambda: eng.cycle_state.value == "idle")
    assert eng.adaptive_margin(rid) is None
    body = await (await client.get(f"/api/rooms/{rid}/adaptive")).json()
    assert body["cycle_types"]["cool"]["early_close_now_f"]["value"] is None


@pytest.mark.asyncio
async def test_api_margin_is_null_for_a_room_that_is_not_adaptive(
    client, fake_ha, tick, monkeypatch
) -> None:
    """Switches on and models learning: the engine uses no margin at all."""
    sc = replace(cold_night(adaptive="learning"), minutes=10)
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    rid = house.room("Back bedroom").room_id
    assert _engine(client).adaptive_margin(rid) is None
    body = await (await client.get(f"/api/rooms/{rid}/adaptive")).json()
    assert body["cycle_types"]["cool"]["early_close_now_f"] == {"value": 0.0, "source": "default"}


# ----------------------------------------------------------------------
# Restart in the middle of a cycle
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_restart_after_an_early_close_keeps_it_and_the_end_check(
    client, fake_ha, tick, monkeypatch
) -> None:
    """The early close is rebuilt from the vent event's reason, so after a
    restart the room still stays shut (no #86/#423 drift reopen) and the
    end-of-cycle check still reopens it once."""
    sc = _other_room_finishes_first()
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    rid = house.room("Back bedroom").room_id
    await _run_until(house, client, tick, lambda: rid in _engine(client)._adaptive_early_closed)
    cycle_id = _engine(client).current_cycle_id
    assert cycle_id is not None
    closes = await _events(client, cycle_id, "closed_reached_target")
    assert any(e.reason.startswith(ADAPTIVE_CLOSE_REASON) for e in closes)

    eng = await _restart(client)
    assert eng.cycle_state.value == "running"
    assert eng._adaptive_early_closed == {rid}
    assert eng._adaptive_end_reopened == set()

    await _run_until(house, client, tick, lambda: rid in _engine(client)._adaptive_end_reopened)
    # A second restart right after the reopen: it is still "reopened once".
    eng = await _restart(client)
    assert eng._adaptive_end_reopened == {rid}
    assert rid in eng._adaptive_opened_at
    assert eng._adaptive_early_closed == set(), "its vent is open again"

    await _run_until(house, client, tick, lambda: _engine(client).cycle_state.value == "idle")
    await house.run(tick, _engine_of(client), 10)
    reopens = await _events(client, cycle_id, ADAPTIVE_END_REOPEN_ACTION)
    assert len(reopens) == 1, "the end-of-cycle check reopens a room at most once per cycle"
    assert await _log_messages(client, "Reopened Back bedroom: would finish")
    assert_common(house, sc)


@pytest.mark.asyncio
async def test_restart_with_a_normal_close_does_not_count_it_as_early(
    client, fake_ha, tick, monkeypatch
) -> None:
    """The main bedroom seals, so its close is at target: the restore must not
    mark it early-closed. The office (slow to cool) keeps the cycle running."""
    sc = Scenario(
        mode="cool",
        outside=45.0,
        rooms=[
            RoomSetup(MAIN_BEDROOM, 70.0, 68.0),
            RoomSetup(OFFICE, 71.0, 67.0),
            RoomSetup(BACK_BEDROOM, 69.0, None),
        ],
        minutes=0,
        adaptive="ready",
    )
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    main = house.room("Main bedroom").room_id

    def main_closed() -> bool:
        rcs = _engine(client)._room_cycle_states.get(main)
        return rcs is not None and rcs.vent_closed_at is not None

    await _run_until(house, client, tick, main_closed)
    assert _engine(client).cycle_state.value == "running", "the office still needs air"
    assert main not in _engine(client)._adaptive_early_closed
    eng = await _restart(client)
    assert eng._room_cycle_states[main].vent_closed_at is not None
    assert main not in eng._adaptive_early_closed


# ----------------------------------------------------------------------
# Skip or ride along: bring back at most once
# ----------------------------------------------------------------------

# The back bedroom as the model believes it (drifts and leaks toward target in
# winter) versus a room that, in fact, barely moves with its vent shut.
STUBBORN_BACK_BEDROOM = RoomPhysics(
    name="Back bedroom",
    idle_k=0.0,
    heat=BACK_BEDROOM.heat,
    cool=CyclePhysics(
        delay_min=BACK_BEDROOM.cool.delay_min,
        open_rate=BACK_BEDROOM.cool.open_rate,
        carry_over=BACK_BEDROOM.cool.carry_over,
        leak=Fitted(median=0.0, points=40),
    ),
)


def _wrong_prediction(**kw: Any) -> Scenario:
    sc = near_target(43.0, adaptive="ready", **kw)
    rooms = [
        RoomSetup(STUBBORN_BACK_BEDROOM, s.temp, s.target)
        if s.physics.name == "Back bedroom"
        else s
        for s in sc.rooms
    ]
    return replace(sc, rooms=rooms, believed={"Back bedroom": BACK_BEDROOM})


@pytest.mark.asyncio
async def test_left_out_room_that_does_not_drift_is_brought_back_once(
    client, fake_ha, tick, monkeypatch
) -> None:
    sc = _wrong_prediction(minutes=0)
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    rid = house.room("Back bedroom").room_id
    await house.run(tick, _engine_of(client), 1)
    eng = _engine(client)
    assert eng.cycle_state.value == "running"
    assert rid in eng._left_out, "predicted to drift to target, so left out"
    assert rid not in eng._active_rooms
    assert await _log_messages(client, "Left Back bedroom out of this cycle")

    await _run_until(house, client, tick, lambda: rid in _engine(client)._active_rooms)
    eng = _engine(client)
    assert rid not in eng._left_out
    assert eng._cycle_log is not None
    minutes_out = (house.clock.now - eng._cycle_log.started_at).total_seconds() / 60
    assert minutes_out >= BACK_BEDROOM.cool.delay_min, "judged only past its delay"
    assert await _log_messages(client, "Brought Back bedroom back: drifting slower")
    assert await _events(client, eng.current_cycle_id, ADAPTIVE_BRING_BACK_ACTION)

    # A restart keeps it a member: it is never left out (or brought back) again.
    eng = await _restart(client)
    assert rid in eng._active_rooms
    cycle_id = eng.current_cycle_id
    await _run_until(house, client, tick, lambda: _engine(client).cycle_state.value == "idle")
    assert len(await _log_messages(client, "Brought Back bedroom back")) == 1
    assert len(await _events(client, cycle_id, ADAPTIVE_BRING_BACK_ACTION)) == 1
    assert_common(house, sc)


@pytest.mark.asyncio
async def test_left_out_room_drifting_as_predicted_stays_out(
    client, fake_ha, tick, monkeypatch
) -> None:
    sc = near_target(43.0, adaptive="ready", minutes=20)
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    assert not await _log_messages(client, "Brought Back bedroom back")
    assert "Back bedroom" not in house.cycles()[0][2]
    # It was announced once, not on every tick it stayed out.
    assert len(await _log_messages(client, "Left Back bedroom out of this cycle")) == 1


# ----------------------------------------------------------------------
# Heating and the learning/readiness boundary
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_room_adaptive_for_cooling_only_keeps_todays_rules_for_heating(
    client, fake_ha, tick, monkeypatch
) -> None:
    """Models are per cycle type: a ready cooling model says nothing about a
    heating cycle, so the office (heating) closes at target."""
    sc = Scenario(
        mode="heat",
        outside=30.0,
        rooms=[
            RoomSetup(OFFICE, 64.0, 68.0),
            RoomSetup(BACK_BEDROOM, 69.0, None),
            RoomSetup(MAIN_BEDROOM, 68.0, None),
        ],
        minutes=0,
        adaptive="ready",
    )
    house = await run_scenario(client, fake_ha, tick, monkeypatch, sc)
    conn = client.app["scheduler"]._db_conn
    office = house.room("Office").room_id
    await db.upsert_room_thermal_model(
        conn, OFFICE.model(office, CycleType.HEAT, ready=False, cycles_used=3, days_used=2.0)
    )
    await house.run(tick, _engine_of(client), 40)
    assert not await _log_messages(client, "Closed Office vent")
    assert await _log_messages(client, "Room Office reached target")
    assert _engine(client).adaptive_margin(office) is None
