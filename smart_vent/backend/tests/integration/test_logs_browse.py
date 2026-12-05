# SPDX-License-Identifier: AGPL-3.0-or-later
"""Logs page browse API: event/cycle filters and the day-strip summaries.

The round-2 Logs page shows one house-local day at a time, picked from a strip
of per-day counts, with search and level / category / thermostat / room
filters on Events and mode / outcome / thermostat / room filters on Cycles.
These pin the API that page reads:

* ``GET /api/logs/events`` — ``q``, comma-separated ``category``, ``thermostat``
  and ``room`` (a room matches its own ``room_id`` or one of its entities).
* ``GET /api/logs/events/summary`` — per-day counts (filtered and unfiltered)
  and per-value filter counts for one day.
* ``GET /api/logs`` — ``mode`` / ``outcome`` / ``thermostat`` / ``room``.
* ``GET /api/logs/summary`` — the same for cycles, inside the display window.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, time, timedelta

import pytest

from backend import db, tz
from backend.models import (
    CycleLog,
    Room,
    RoomCycleState,
    RoomPresenceSensor,
    RoomSensor,
    RoomVent,
    ThermostatConfig,
)

UP = "climate.upstairs"
DOWN = "climate.downstairs"


async def _conn(client):
    return await client.app["scheduler"].get_db()


def _local(days_ago: int, hour: int, minute: int = 0) -> datetime:
    """A house-local wall-clock time `days_ago` days back, as naive UTC (how the
    log tables store it)."""
    day = tz.today_local() - timedelta(days=days_ago)
    aware = datetime.combine(day, time(hour, minute), tzinfo=tz.get_timezone())
    return aware.astimezone(UTC).replace(tzinfo=None)


def _day(days_ago: int) -> str:
    return (tz.today_local() - timedelta(days=days_ago)).isoformat()


async def _event(conn, when: datetime, level: str, category: str, message: str, **details):
    await db.insert_event_log(
        conn, when.isoformat(), level, category, message, json.dumps(details) if details else None
    )


async def _setup_house(conn) -> None:
    await db.upsert_thermostat_config(
        conn, ThermostatConfig(thermostat_entity_id=UP, name="Upstairs")
    )
    await db.upsert_thermostat_config(conn, ThermostatConfig(thermostat_entity_id=DOWN))
    await db.upsert_room(conn, Room(id="room-bed", name="Bedroom", thermostat_entity_id=UP))
    await db.upsert_room(conn, Room(id="room-den", name="Den", thermostat_entity_id=DOWN))
    await db.add_room_vent(conn, RoomVent(id="v1", room_id="room-bed", entity_id="cover.bed_vent"))
    await db.add_room_sensor(
        conn, RoomSensor(id="s1", room_id="room-den", entity_id="sensor.den_temp")
    )
    await db.add_room_presence_sensor(
        conn,
        RoomPresenceSensor(id="p1", room_id="room-den", entity_id="binary_sensor.den_occ"),
    )


@pytest.fixture
async def house(client):
    conn = await _conn(client)
    await _setup_house(conn)
    await conn.execute("DELETE FROM event_log")  # startup's own events
    # Today
    await _event(
        conn, _local(0, 9), "info", "engine", "Cycle started for climate.upstairs", thermostat=UP
    )
    await _event(
        conn,
        _local(0, 9, 1),
        "info",
        "engine",
        "Opened vent cover.bed_vent",
        entity_id="cover.bed_vent",
    )
    await _event(
        conn,
        _local(0, 9, 2),
        "warning",
        "reconcile",
        "Drift: vent re-closed",
        room_id="room-bed",
        thermostat=UP,
    )
    await _event(
        conn, _local(0, 10), "error", "ha", "Service call timed out at 50% done", thermostat=DOWN
    )
    await _event(
        conn, _local(0, 11), "info", "presence", "Presence on", entity_id="binary_sensor.den_occ"
    )
    await _event(
        conn, _local(0, 12), "info", "presence", "Sensor stale", entity_id="sensor.den_temp"
    )
    await _event(conn, _local(0, 13), "info", "system", "Retention purge completed")
    await _event(conn, _local(0, 14), "info", "engine", "Room gone", room_id="room-deleted-1234")
    # Two days ago
    await _event(conn, _local(2, 8), "warning", "engine", "Thermostat unavailable", thermostat=UP)
    return client


class TestEventFilters:
    @pytest.mark.asyncio
    async def test_search_is_case_insensitive_and_literal(self, house):
        resp = await house.get("/api/logs/events?q=DRIFT")
        assert [e["message"] for e in await resp.json()] == ["Drift: vent re-closed"]
        # `%` and `_` are literal text, not LIKE wildcards.
        resp = await house.get("/api/logs/events?q=50%25")
        assert [e["message"] for e in await resp.json()] == ["Service call timed out at 50% done"]
        resp = await house.get("/api/logs/events?q=r_t")
        assert await resp.json() == []  # unescaped, `_` would match "Ret" in "Retention"
        resp = await house.get("/api/logs/events?q=ed_ve")
        assert [e["message"] for e in await resp.json()] == ["Opened vent cover.bed_vent"]
        # Blank search is no filter.
        resp = await house.get("/api/logs/events?q=%20%20")
        assert len(await resp.json()) == 9

    @pytest.mark.asyncio
    async def test_categories_are_a_comma_list(self, house):
        resp = await house.get("/api/logs/events?category=ha,reconcile")
        assert {e["category"] for e in await resp.json()} == {"ha", "reconcile"}
        # A single category still works as before.
        resp = await house.get("/api/logs/events?category=system")
        assert [e["category"] for e in await resp.json()] == ["system"]

    @pytest.mark.asyncio
    async def test_thermostat_filter_matches_the_details_key(self, house):
        resp = await house.get(f"/api/logs/events?thermostat={UP}")
        assert sorted(e["message"] for e in await resp.json()) == [
            "Cycle started for climate.upstairs",
            "Drift: vent re-closed",
            "Thermostat unavailable",
        ]

    @pytest.mark.asyncio
    async def test_room_filter_follows_room_id_and_assigned_entities(self, house):
        resp = await house.get("/api/logs/events?room=room-bed")
        assert sorted(e["message"] for e in await resp.json()) == [
            "Drift: vent re-closed",
            "Opened vent cover.bed_vent",
        ]
        resp = await house.get("/api/logs/events?room=room-den")
        assert sorted(e["message"] for e in await resp.json()) == ["Presence on", "Sensor stale"]

    @pytest.mark.asyncio
    async def test_filters_combine_with_levels_and_day_bounds(self, house):
        since, until = _bounds(0)
        resp = await house.get(
            "/api/logs/events",
            params={
                "since": since,
                "until": until,
                "level": "warning,error",
                "thermostat": f"{UP},{DOWN}",
            },
        )
        assert sorted(e["message"] for e in await resp.json()) == [
            "Drift: vent re-closed",
            "Service call timed out at 50% done",
        ]


def _bounds(days_ago: int) -> tuple[str, str]:
    start = _local(days_ago, 0)
    return start.isoformat(), (start + timedelta(days=1) - timedelta(microseconds=1)).isoformat()


class TestEventSummary:
    @pytest.mark.asyncio
    async def test_days_count_filtered_and_all(self, house):
        resp = await house.get(
            "/api/logs/events/summary",
            params={"start": _day(2), "end": _day(0), "level": "warning,error"},
        )
        assert resp.status == 200
        body = await resp.json()
        assert body["start"] == _day(2) and body["end"] == _day(0) and body["day"] == _day(0)
        days = {d["date"]: d for d in body["days"]}
        assert list(days) == [_day(2), _day(1), _day(0)]
        assert days[_day(0)] == {
            "date": _day(0),
            "total": 2,
            "info": 0,
            "warning": 1,
            "error": 1,
            "all": 8,
        }
        assert days[_day(1)]["total"] == 0 and days[_day(1)]["all"] == 0
        assert days[_day(2)]["warning"] == 1 and days[_day(2)]["all"] == 1

    @pytest.mark.asyncio
    async def test_facets_count_every_value_with_labels(self, house):
        resp = await house.get("/api/logs/events/summary", params={"day": _day(0), "q": "nothing"})
        facets = (await resp.json())["facets"]
        assert facets["level"] == [
            {"value": "info", "label": "Info", "count": 6},
            {"value": "error", "label": "Error", "count": 1},
            {"value": "warning", "label": "Warning", "count": 1},
        ]
        assert {f["value"]: f["count"] for f in facets["category"]} == {
            "engine": 3,
            "presence": 2,
            "reconcile": 1,
            "ha": 1,
            "system": 1,
        }
        # A named thermostat shows its name; an unnamed one its entity id.
        assert facets["thermostat"] == [
            {"value": UP, "label": "Upstairs", "count": 2},
            {"value": DOWN, "label": DOWN, "count": 1},
        ]
        rooms = {f["value"]: (f["label"], f["count"]) for f in facets["room"]}
        assert rooms == {
            "room-bed": ("Bedroom", 2),
            "room-den": ("Den", 2),
            "room-deleted-1234": ("Removed room (room-del)", 1),
        }

    @pytest.mark.asyncio
    async def test_defaults_are_the_last_fourteen_days_ending_today(self, house):
        body = await (await house.get("/api/logs/events/summary")).json()
        assert len(body["days"]) == 14
        assert body["end"] == _day(0) and body["day"] == _day(0) and body["start"] == _day(13)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "params",
        [
            {"start": "12/01/2026"},
            {"end": "tomorrow"},
            {"day": "2026-13-01"},
            {"start": "2026-12-05", "end": "2026-12-01"},
            {"start": "2026-01-01", "end": "2026-12-01"},
        ],
    )
    async def test_bad_ranges_are_400_on_both_summaries(self, house, params):
        for path in ("/api/logs/events/summary", "/api/logs/summary"):
            resp = await house.get(path, params=params)
            assert resp.status == 400, (path, params)
            assert "error" in await resp.json()


async def _cycle(
    conn, cid, started, *, minutes=20, mode="cooling", reason="completed", thermo=UP, rooms=()
):
    await db.insert_cycle_log(
        conn,
        CycleLog(
            id=cid, thermostat_entity_id=thermo, started_at=started, mode=mode, rooms_json="{}"
        ),
    )
    if reason is not None:
        await db.close_cycle_log(
            conn, cid, ended_at=started + timedelta(minutes=minutes), ended_reason=reason
        )
    for rid in rooms:
        await db.upsert_room_cycle_state(
            conn, RoomCycleState(cycle_id=cid, room_id=rid, target_temp=70.0)
        )


@pytest.fixture
async def cycles(client):
    conn = await _conn(client)
    await _setup_house(conn)
    await _cycle(conn, "c-cool", _local(0, 9), minutes=30, rooms=("room-bed",))
    await _cycle(
        conn,
        "c-heat",
        _local(0, 11),
        mode="heating",
        reason="aborted: vacation mode",
        rooms=("room-bed", "room-den"),
    )
    await _cycle(
        conn,
        "c-timeout",
        _local(0, 13),
        minutes=10,
        reason="timeout",
        thermo=DOWN,
        rooms=("room-den",),
    )
    await _cycle(conn, "c-odd", _local(0, 15), minutes=5, reason="superseded")
    await _cycle(conn, "c-old", _local(1, 9), minutes=15)
    return client


class TestCycleFilters:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            ("mode=heating", {"c-heat"}),
            ("outcome=aborted,timeout", {"c-heat", "c-timeout"}),
            ("outcome=other", {"c-odd"}),
            (f"thermostat={DOWN}", {"c-timeout"}),
            ("room=room-den", {"c-heat", "c-timeout"}),
            ("room=room-bed&mode=cooling", {"c-cool"}),
        ],
    )
    async def test_filters(self, cycles, query, expected):
        resp = await cycles.get(f"/api/logs?{query}")
        assert resp.status == 200
        assert {c["id"] for c in await resp.json()} == expected

    @pytest.mark.asyncio
    async def test_running_cycle_is_active(self, cycles):
        conn = await _conn(cycles)
        await _cycle(
            conn,
            "c-run",
            datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=5),
            reason=None,
        )
        resp = await cycles.get("/api/logs?outcome=active")
        assert [c["id"] for c in await resp.json()] == ["c-run"]


class TestCycleSummary:
    @pytest.mark.asyncio
    async def test_days_and_facets(self, cycles):
        resp = await cycles.get(
            "/api/logs/summary", params={"start": _day(1), "end": _day(0), "room": "room-den"}
        )
        assert resp.status == 200
        body = await resp.json()
        today = body["days"][1]
        assert today["date"] == _day(0)
        assert today["total"] == 2 and today["all"] == 4
        assert today["run_seconds"] == (20 + 10) * 60
        assert body["days"][0] == {"date": _day(1), "total": 0, "run_seconds": 0, "all": 1}
        facets = body["facets"]
        assert {f["value"]: f["count"] for f in facets["mode"]} == {"cooling": 3, "heating": 1}
        assert {f["value"]: f["count"] for f in facets["outcome"]} == {
            "completed": 1,
            "aborted": 1,
            "timeout": 1,
            "other": 1,
        }
        assert facets["thermostat"][0] == {"value": UP, "label": "Upstairs", "count": 3}
        assert {f["label"]: f["count"] for f in facets["room"]} == {"Bedroom": 2, "Den": 2}

    @pytest.mark.asyncio
    async def test_days_before_the_display_window_count_nothing(self, cycles):
        conn = await _conn(cycles)
        await _cycle(conn, "c-ancient", _local(3, 9))
        await db.set_system_setting(conn, "cycle_log_retention_days", "1")
        params = {"start": _day(3), "end": _day(3), "day": _day(3)}
        body = await (await cycles.get("/api/logs/summary", params=params)).json()
        assert body["days"] == [{"date": _day(3), "total": 0, "run_seconds": 0, "all": 0}]
        assert body["facets"]["mode"] == []
