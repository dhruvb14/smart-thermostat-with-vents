# SPDX-License-Identifier: AGPL-3.0-or-later
"""``GET /api/rooms/{id}/vent-leaks`` end to end (Issue #806).

Cycles are written straight into the database the way the engine records them
(``cycle_logs``, ``room_cycle_states``, ``cycle_vent_events``,
``cycle_temp_samples``), then the endpoint's counts are checked.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import aiosqlite
import pytest

from backend import db
from backend.models import CycleLog, RoomCycleState

THERMO = "climate.test_thermostat"


async def _room(client, **extra) -> str:
    resp = await client.post(
        "/api/rooms", json={"name": "Room A", "thermostat_entity_id": THERMO, **extra}
    )
    assert resp.status == 201
    room_id: str = (await resp.json())["id"]
    return room_id


async def _seed_cycle(
    conn: aiosqlite.Connection,
    cid: str,
    room_id: str,
    *,
    started: datetime,
    mode: str = "heating",
    target: float = 67.2,
    peak: float = 72.0,
    role: str = "active",
    ended: bool = True,
    close_vent: bool = True,
) -> None:
    await db.insert_cycle_log(
        conn,
        CycleLog(
            id=cid,
            thermostat_entity_id=THERMO,
            started_at=started,
            mode=mode,
            rooms_json="{}",
        ),
    )
    if ended:
        await conn.execute(
            "UPDATE cycle_logs SET ended_at=? WHERE id=?",
            ((started + timedelta(minutes=30)).replace(tzinfo=None).isoformat(), cid),
        )
    await db.upsert_room_cycle_state(
        conn, RoomCycleState(cycle_id=cid, room_id=room_id, target_temp=target, role=role)
    )
    await db.insert_cycle_vent_event(
        conn, cid, started, "cover.room_a_vent", room_id, "opened_at_start"
    )
    if close_vent:
        await db.insert_cycle_vent_event(
            conn,
            cid,
            started + timedelta(seconds=2),
            "cover.room_a_vent",
            room_id,
            "closed_reached_target",
        )
    for minute, temp in ((0, target), (15, (target + peak) / 2), (29, peak)):
        await db.insert_cycle_temp_sample(
            conn, cid, room_id, started + timedelta(minutes=minute), temp, 66.0, 74.0
        )
    await conn.commit()


def _mode(body: dict, mode: str) -> dict:
    found: dict = next(m for m in body["modes"] if m["mode"] == mode)
    return found


class TestVentLeaksApi:
    @pytest.mark.asyncio
    async def test_unknown_room_is_404(self, client) -> None:
        resp = await client.get("/api/rooms/nope/vent-leaks")
        assert resp.status == 404
        assert (await resp.json())["error"] == "Room not found"

    @pytest.mark.asyncio
    async def test_room_with_no_cycles_reports_zero_and_thresholds(self, client) -> None:
        room_id = await _room(client)
        resp = await client.get(f"/api/rooms/{room_id}/vent-leaks")
        assert resp.status == 200
        body = await resp.json()
        assert body == {
            "room_id": room_id,
            "window_days": 14,
            "min_events": 5,
            "min_rate": 0.25,
            "deadband_f": 0.5,  # the thermostat default, no room override
            "modes": [
                {
                    "mode": "heating",
                    "closed_cycles": 0,
                    "leak_cycles": 0,
                    "max_past_target_f": None,
                    "warning": False,
                },
                {
                    "mode": "cooling",
                    "closed_cycles": 0,
                    "leak_cycles": 0,
                    "max_past_target_f": None,
                    "warning": False,
                },
            ],
        }

    @pytest.mark.asyncio
    async def test_counts_only_qualifying_cycles_and_warns(self, client, db_path) -> None:
        room_id = await _room(client, deadband_override=2.0)
        now = datetime.now(UTC)
        async with aiosqlite.connect(db_path) as conn:
            conn.row_factory = aiosqlite.Row
            # Five heating leak cycles (4.8 °F past target) and three quiet ones.
            for i in range(5):
                await _seed_cycle(conn, f"leak{i}", room_id, started=now - timedelta(days=i + 1))
            for i in range(3):
                await _seed_cycle(
                    conn, f"quiet{i}", room_id, started=now - timedelta(days=i + 1), peak=68.0
                )
            # None of these count:
            await _seed_cycle(conn, "old", room_id, started=now - timedelta(days=15))
            await _seed_cycle(conn, "demo-1", room_id, started=now - timedelta(days=1))
            await _seed_cycle(
                conn, "overflow", room_id, started=now - timedelta(days=1), role="overflow"
            )
            await _seed_cycle(
                conn, "running", room_id, started=now - timedelta(hours=1), ended=False
            )
            await _seed_cycle(
                conn, "open", room_id, started=now - timedelta(days=2), close_vent=False
            )
            # One cooling leak: 3 °F under a 73 °F target.
            await _seed_cycle(
                conn,
                "cool",
                room_id,
                started=now - timedelta(days=3),
                mode="cooling",
                target=73.0,
                peak=70.0,
            )
        body = await (await client.get(f"/api/rooms/{room_id}/vent-leaks")).json()
        assert body["deadband_f"] == 2.0
        assert _mode(body, "heating") == {
            "mode": "heating",
            "closed_cycles": 8,
            "leak_cycles": 5,
            "max_past_target_f": 4.8,
            "warning": True,
        }
        assert _mode(body, "cooling") == {
            "mode": "cooling",
            "closed_cycles": 1,
            "leak_cycles": 1,
            "max_past_target_f": 3.0,
            "warning": False,
        }

    @pytest.mark.asyncio
    async def test_other_rooms_rows_do_not_count(self, client, db_path) -> None:
        room_a = await _room(client)
        resp = await client.post(
            "/api/rooms", json={"name": "Office", "thermostat_entity_id": THERMO}
        )
        office = (await resp.json())["id"]
        now = datetime.now(UTC)
        async with aiosqlite.connect(db_path) as conn:
            conn.row_factory = aiosqlite.Row
            for i in range(6):
                await _seed_cycle(conn, f"o{i}", office, started=now - timedelta(days=1, minutes=i))
        body = await (await client.get(f"/api/rooms/{room_a}/vent-leaks")).json()
        assert _mode(body, "heating")["closed_cycles"] == 0
        office_body = await (await client.get(f"/api/rooms/{office}/vent-leaks")).json()
        assert _mode(office_body, "heating")["leak_cycles"] == 6
        assert _mode(office_body, "heating")["warning"] is True
