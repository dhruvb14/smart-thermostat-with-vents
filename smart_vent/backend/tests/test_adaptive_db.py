# SPDX-License-Identifier: AGPL-3.0-or-later
"""Database helpers for adaptive vent control (Issue #808)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import aiosqlite
import pytest
import pytest_asyncio

from backend import db
from backend.adaptive.thermal import (
    CycleType,
    Fitted,
    RoomThermalModel,
    SamplePhase,
    ThermalSample,
)
from backend.models import Room, ThermostatConfig

THERMO = "climate.upstairs"


@pytest_asyncio.fixture
async def conn() -> AsyncIterator[aiosqlite.Connection]:
    c = await aiosqlite.connect(":memory:")
    c.row_factory = aiosqlite.Row
    await db.init_db(c)
    try:
        yield c
    finally:
        await c.close()


async def _room(conn: aiosqlite.Connection, name: str = "Back bedroom") -> Room:
    room = Room.create(name=name, thermostat_entity_id=THERMO)
    await db.upsert_room(conn, room)
    return room


def _sample(room_id: str, ts: datetime, **kw) -> ThermalSample:
    base: dict = {
        "room_id": room_id,
        "thermostat_entity_id": THERMO,
        "ts": ts,
        "raw_temp": 68.0,
        "temp_offset": 0.5,
        "outside_temp": 40.0,
        "vent_open": True,
        "hvac_mode": "heat",
        "phase": SamplePhase.CALLING,
        "cycle_id": "c1",
    }
    base.update(kw)
    return ThermalSample(**base)


@pytest.mark.asyncio
async def test_switches_default_off_and_round_trip(conn: aiosqlite.Connection) -> None:
    room = await _room(conn)
    assert (await db.get_room(conn, room.id)).adaptive_vent_enabled is False  # type: ignore[union-attr]
    room.adaptive_vent_enabled = True
    await db.upsert_room(conn, room)
    assert (await db.get_room(conn, room.id)).adaptive_vent_enabled is True  # type: ignore[union-attr]

    tc = ThermostatConfig(thermostat_entity_id=THERMO)
    await db.upsert_thermostat_config(conn, tc)
    assert (await db.get_thermostat_config(conn, THERMO)).adaptive_vent_enabled is False
    tc.adaptive_vent_enabled = True
    await db.upsert_thermostat_config(conn, tc)
    assert (await db.get_thermostat_config(conn, THERMO)).adaptive_vent_enabled is True


@pytest.mark.asyncio
async def test_samples_round_trip_in_order_and_filter_by_time(
    conn: aiosqlite.Connection,
) -> None:
    room = await _room(conn)
    other = await _room(conn, "Office")
    t0 = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
    rows = [
        _sample(room.id, t0 + timedelta(minutes=2), raw_temp=68.4),
        _sample(room.id, t0, raw_temp=68.0),
        _sample(
            room.id,
            t0 + timedelta(minutes=5),
            outside_temp=None,
            vent_open=False,
            phase=SamplePhase.SERVED,
            cycle_id=None,
        ),
        _sample(other.id, t0),
    ]
    await db.insert_room_thermal_samples(conn, rows)

    got = await db.get_room_thermal_samples(conn, room.id)
    assert [s.raw_temp for s in got] == [68.0, 68.4, 68.0]
    assert got[0] == rows[1]
    assert got[2].outside_temp is None
    assert got[2].vent_open is False
    assert got[2].phase is SamplePhase.SERVED
    assert got[2].cycle_id is None

    window = await db.get_room_thermal_samples(
        conn, room.id, since=t0 + timedelta(minutes=1), until=t0 + timedelta(minutes=5)
    )
    assert [s.ts for s in window] == [t0 + timedelta(minutes=2)]


@pytest.mark.asyncio
async def test_purge_deletes_only_old_samples(conn: aiosqlite.Connection) -> None:
    room = await _room(conn)
    now = datetime.now(UTC)
    await db.insert_room_thermal_samples(
        conn,
        [
            _sample(room.id, now - timedelta(days=40)),
            _sample(room.id, now - timedelta(days=31)),
            _sample(room.id, now - timedelta(days=1)),
        ],
    )
    assert await db.purge_room_thermal_samples(conn, 30) == 2
    left = await db.get_room_thermal_samples(conn, room.id)
    assert len(left) == 1


@pytest.mark.asyncio
async def test_models_upsert_and_read_back(conn: aiosqlite.Connection) -> None:
    room = await _room(conn)
    assert await db.get_room_thermal_models(conn, room.id) == {}

    at = datetime(2027, 1, 2, 3, 0, tzinfo=UTC)
    cool = RoomThermalModel(
        room_id=room.id,
        cycle_type=CycleType.COOL,
        delay_min=6.0,
        carry_over=Fitted(median=0.6),
        cycles_used=3,
        fitted_at=at,
    )
    await db.upsert_room_thermal_model(conn, cool)
    models = await db.get_room_thermal_models(conn, room.id)
    assert models == {CycleType.COOL: cool}

    # A re-fit replaces the row rather than adding one.
    refit = RoomThermalModel(
        room_id=room.id, cycle_type=CycleType.COOL, cycles_used=12, ready=True, fitted_at=at
    )
    await db.upsert_room_thermal_model(conn, refit)
    assert (await db.get_room_thermal_models(conn, room.id))[CycleType.COOL].cycles_used == 12


@pytest.mark.asyncio
async def test_model_without_fitted_at_is_stamped_now(conn: aiosqlite.Connection) -> None:
    room = await _room(conn)
    before = datetime.now(UTC).replace(microsecond=0)
    await db.upsert_room_thermal_model(conn, RoomThermalModel.learning(room.id, CycleType.HEAT))
    stored = (await db.get_room_thermal_models(conn, room.id))[CycleType.HEAT]
    assert stored.fitted_at is not None and stored.fitted_at >= before


@pytest.mark.asyncio
async def test_deleting_a_room_removes_its_samples_and_models(
    conn: aiosqlite.Connection,
) -> None:
    room = await _room(conn)
    await db.insert_room_thermal_samples(conn, [_sample(room.id, datetime.now(UTC))])
    await db.upsert_room_thermal_model(conn, RoomThermalModel.learning(room.id, CycleType.HEAT))
    await db.delete_room(conn, room.id)
    assert await db.get_room_thermal_samples(conn, room.id) == []
    assert await db.get_room_thermal_models(conn, room.id) == {}
