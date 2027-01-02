# SPDX-License-Identifier: AGPL-3.0-or-later
"""``GET /api/rooms/{id}/adaptive`` end to end (Issue #808).

Learned models are written straight into ``room_thermal_models`` the way the
learner stores them, then the endpoint's status and values are checked.
"""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp.test_utils import TestClient

from backend import db
from backend.adaptive.thermal import CycleType, Fitted, RoomThermalModel

from .fake_ha import FakeHomeAssistant

THERMO = "climate.test_thermostat"
SENSOR = "sensor.back_bedroom_temp"
OUTSIDE = "sensor.outside_temp"


async def _thermostat(client: TestClient, **extra: Any) -> None:
    resp = await client.post(
        "/api/thermostats",
        json={
            "thermostat_entity_id": THERMO,
            "name": "Upstairs",
            "total_vents_count": 4,
            **extra,
        },
    )
    assert resp.status in (200, 201), await resp.text()


async def _room(client: TestClient, **extra: Any) -> str:
    resp = await client.post(
        "/api/rooms", json={"name": "Back bedroom", "thermostat_entity_id": THERMO, **extra}
    )
    assert resp.status == 201, await resp.text()
    room_id: str = (await resp.json())["id"]
    return room_id


async def _get(client: TestClient, room_id: str) -> dict:
    resp = await client.get(f"/api/rooms/{room_id}/adaptive")
    assert resp.status == 200, await resp.text()
    body: dict = await resp.json()
    return body


def _ready_cool(room_id: str) -> RoomThermalModel:
    return RoomThermalModel(
        room_id=room_id,
        cycle_type=CycleType.COOL,
        delay_min=6.0,
        open_rate={
            0: Fitted(median=0.21, points=12),
            1: Fitted(median=0.18, points=8),
            2: Fitted(median=0.14, points=6),
        },
        carry_over=Fitted(median=0.6, points=10),
        leak=Fitted(median=-0.06, points=10),
        # Signed °F/h: 0.041 per °F of outside gap, no offset.
        idle_drift=Fitted(median=-0.5, slope=0.041, intercept=0.0, points=40),
        cycles_used=14,
        days_used=9.5,
        ready=True,
    )


LEARNING_VALUES = {
    "delay_min": {"value": None, "source": "default"},
    "open_rate_f_per_min": {
        "0": {"value": None, "source": "default"},
        "1": {"value": None, "source": "default"},
        "2": {"value": None, "source": "default"},
    },
    "carry_over_f": {"value": None, "source": "default"},
    "leak_f_per_min": {"value": None, "source": "default"},
    "idle_drift_f_per_hour": {"value": None, "source": "default"},
    "early_close_now_f": {"value": 0.0, "source": "default"},
}


@pytest.mark.asyncio
async def test_unknown_room_is_404(client: TestClient) -> None:
    resp = await client.get("/api/rooms/no-such-room/adaptive")
    assert resp.status == 404
    assert (await resp.json())["error"] == "Room not found"


@pytest.mark.asyncio
async def test_a_new_room_is_learning_both_types_with_no_values(client: TestClient) -> None:
    room_id = await _room(client)
    body = await _get(client, room_id)
    assert body["room_id"] == room_id
    assert body["thermostat_enabled"] is False
    assert body["room_enabled"] is False
    assert body["offset_warn_f"] == 2.0
    # No thermostat engine and no outside sensor: nothing to evaluate at.
    assert body["outside_temp_f"] is None
    assert body["room_temp_f"] is None
    for ct in ("heat", "cool"):
        assert body["cycle_types"][ct] == {
            "status": "learning",
            "days_used": 0.0,
            "days_needed": 7,
            "cycles_used": 0,
            "cycles_needed": 10,
            "early_close_cap_f": 3.0,
            **LEARNING_VALUES,
        }


@pytest.mark.asyncio
async def test_switches_are_reported(client: TestClient) -> None:
    await _thermostat(client, adaptive_vent_enabled=True)
    room_id = await _room(client, adaptive_vent_enabled=True)
    body = await _get(client, room_id)
    assert body["thermostat_enabled"] is True
    assert body["room_enabled"] is True


@pytest.mark.asyncio
async def test_a_model_still_learning_shows_progress_but_default_values(
    client: TestClient,
) -> None:
    room_id = await _room(client)
    conn = client.app["scheduler"]._db_conn
    learning = RoomThermalModel(
        room_id=room_id,
        cycle_type=CycleType.HEAT,
        delay_min=7.0,
        carry_over=Fitted(median=0.4, points=3),
        cycles_used=6,
        days_used=4.0,
        ready=False,
    )
    await db.upsert_room_thermal_model(conn, learning)
    heat = (await _get(client, room_id))["cycle_types"]["heat"]
    assert heat["status"] == "learning"
    assert heat["days_used"] == 4.0
    assert heat["cycles_used"] == 6
    # Not ready: the engine runs today's rules, so no learned value is in use.
    for key, expected in LEARNING_VALUES.items():
        assert heat[key] == expected


@pytest.mark.asyncio
async def test_one_type_ready_shows_learned_values_at_the_median_without_readings(
    client: TestClient,
) -> None:
    room_id = await _room(client)
    conn = client.app["scheduler"]._db_conn
    await db.upsert_room_thermal_model(conn, _ready_cool(room_id))
    body = await _get(client, room_id)
    assert body["cycle_types"]["heat"]["status"] == "learning"
    cool = body["cycle_types"]["cool"]
    assert cool["status"] == "adaptive"
    assert cool["days_used"] == 9.5
    assert cool["cycles_used"] == 14
    assert cool["delay_min"] == {"value": 6.0, "source": "learned"}
    assert cool["open_rate_f_per_min"] == {
        "0": {"value": 0.21, "source": "learned"},
        "1": {"value": 0.18, "source": "learned"},
        "2": {"value": 0.14, "source": "learned"},
    }
    assert cool["carry_over_f"] == {"value": 0.6, "source": "learned"}
    assert cool["leak_f_per_min"] == {"value": -0.06, "source": "learned"}
    # No outside reading: the idle-drift fit falls back to its median.
    # Learned: no reason is attached.
    assert cool["idle_drift_f_per_hour"] == {"value": -0.5, "source": "learned"}
    # The live early-close amount comes from the engine; the key is kept.
    assert cool["early_close_now_f"] == {"value": None, "source": "learned"}
    assert cool["early_close_cap_f"] == 3.0


@pytest.mark.asyncio
async def test_a_ready_value_with_no_observations_is_the_default(client: TestClient) -> None:
    room_id = await _room(client)
    conn = client.app["scheduler"]._db_conn
    model = RoomThermalModel(room_id=room_id, cycle_type=CycleType.HEAT, delay_min=5.0, ready=True)
    await db.upsert_room_thermal_model(conn, model)
    heat = (await _get(client, room_id))["cycle_types"]["heat"]
    assert heat["status"] == "adaptive"
    assert heat["delay_min"] == {"value": 5.0, "source": "learned"}
    assert heat["leak_f_per_min"] == {"value": 0.0, "source": "default"}
    assert heat["open_rate_f_per_min"]["2"] == {"value": 0.0, "source": "default"}
    # No quiet sample was ever seen, so idle drift says so (Issue #838).
    assert heat["idle_drift_f_per_hour"] == {
        "value": 0.0,
        "source": "default",
        "reason": {"code": "no_quiet_samples", "longest_quiet_min": None, "needed_min": 20.0},
    }


@pytest.mark.asyncio
async def test_a_default_idle_drift_names_the_longest_quiet_stretch(client: TestClient) -> None:
    room_id = await _room(client)
    conn = client.app["scheduler"]._db_conn
    model = RoomThermalModel(
        room_id=room_id,
        cycle_type=CycleType.COOL,
        delay_min=5.0,
        ready=True,
        idle_longest_quiet_min=14.0,
    )
    await db.upsert_room_thermal_model(conn, model)
    cool = (await _get(client, room_id))["cycle_types"]["cool"]
    assert cool["idle_drift_f_per_hour"]["reason"] == {
        "code": "quiet_too_short",
        "longest_quiet_min": 14.0,
        "needed_min": 20.0,
    }
    # A learning cycle type gives no reason: the Status row already says why.
    assert (
        "reason"
        not in (await _get(client, room_id))["cycle_types"]["heat"]["idle_drift_f_per_hour"]
    )


@pytest.mark.asyncio
async def test_a_learned_open_rate_of_zero_or_less_is_shown_as_the_default(
    client: TestClient,
) -> None:
    """Issue #836: the engine treats it as not learned yet, so the page says so."""
    room_id = await _room(client)
    conn = client.app["scheduler"]._db_conn
    base = _ready_cool(room_id)
    rates = {
        0: Fitted(median=0.176, points=12),
        1: Fitted(median=0.0, points=3),  # real points, rate 0
        2: Fitted(median=-0.01, points=2),  # real points, moving away
    }
    await db.upsert_room_thermal_model(
        conn,
        RoomThermalModel(
            room_id=room_id,
            cycle_type=CycleType.COOL,
            delay_min=base.delay_min,
            open_rate=rates,
            carry_over=base.carry_over,
            leak=base.leak,
            idle_drift=base.idle_drift,
            cycles_used=base.cycles_used,
            days_used=base.days_used,
            ready=True,
        ),
    )
    cool = (await _get(client, room_id))["cycle_types"]["cool"]
    assert cool["open_rate_f_per_min"] == {
        "0": {"value": 0.176, "source": "learned"},
        "1": {"value": 0.0, "source": "default"},
        "2": {"value": -0.01, "source": "default"},
    }
    # Only the open rate is affected: a negative learned leak stays learned.
    assert cool["leak_f_per_min"] == {"value": -0.06, "source": "learned"}


async def _with_readings(
    client: TestClient, fake_ha: FakeHomeAssistant, tick: Any, *, offset: float
) -> str:
    """A registered thermostat, a room with one sensor at 70°F, 45°F outside."""
    await _thermostat(client)
    room_id = await _room(client, temp_offset=offset)
    resp = await client.post(f"/api/rooms/{room_id}/sensors", json={"entity_id": SENSOR})
    assert resp.status == 201, await resp.text()
    fake_ha.seed_state(SENSOR, "70.0", {"unit_of_measurement": "°F", "device_class": "temperature"})
    fake_ha.seed_state(OUTSIDE, "45.0", {"unit_of_measurement": "°F"})
    fake_ha.seed_state(
        THERMO, "off", {"current_temperature": 70.0, "temperature": None, "hvac_action": "idle"}
    )
    resp = await client.put("/api/settings/outside-temp-entity", json={"entity_id": OUTSIDE})
    assert resp.status == 200, await resp.text()
    await tick()  # the engine now knows the room's sensors
    conn = client.app["scheduler"]._db_conn
    await db.upsert_room_thermal_model(conn, _ready_cool(room_id))
    return room_id


@pytest.mark.asyncio
async def test_idle_drift_is_evaluated_at_the_current_outside_gap(
    client: TestClient, fake_ha: FakeHomeAssistant, tick: Any
) -> None:
    room_id = await _with_readings(client, fake_ha, tick, offset=0.0)
    body = await _get(client, room_id)
    assert body["outside_temp_f"] == 45.0
    assert body["room_temp_f"] == 70.0
    drift = body["cycle_types"]["cool"]["idle_drift_f_per_hour"]
    # 0.041 °F/h per °F × (45 − 70) = −1.025 °F/h.
    assert drift == {"value": pytest.approx(-1.025), "source": "learned"}


@pytest.mark.asyncio
async def test_the_gap_uses_the_sensor_corrected_room_temperature(
    client: TestClient, fake_ha: FakeHomeAssistant, tick: Any
) -> None:
    room_id = await _with_readings(client, fake_ha, tick, offset=-2.0)
    body = await _get(client, room_id)
    assert body["room_temp_f"] == 68.0
    drift = body["cycle_types"]["cool"]["idle_drift_f_per_hour"]["value"]
    assert drift == pytest.approx(0.041 * (45.0 - 68.0))


@pytest.mark.asyncio
async def test_a_stale_room_sensor_falls_back_to_the_median(
    client: TestClient, fake_ha: FakeHomeAssistant, tick: Any
) -> None:
    room_id = await _with_readings(client, fake_ha, tick, offset=0.0)
    fake_ha.seed_state(
        SENSOR,
        "70.0",
        {"unit_of_measurement": "°F", "device_class": "temperature"},
        last_updated="2020-01-01T00:00:00+00:00",
    )
    body = await _get(client, room_id)
    assert body["room_temp_f"] is None
    assert body["outside_temp_f"] == 45.0
    assert body["cycle_types"]["cool"]["idle_drift_f_per_hour"]["value"] == -0.5


@pytest.mark.asyncio
async def test_celsius_mode_returns_the_same_fahrenheit_numbers(
    client: TestClient, fake_ha: FakeHomeAssistant, tick: Any
) -> None:
    room_id = await _with_readings(client, fake_ha, tick, offset=0.0)
    in_f = await _get(client, room_id)
    client.app["scheduler"]._active_unit = "C"
    try:
        in_c = await _get(client, room_id)
    finally:
        client.app["scheduler"]._active_unit = "F"
    # A read of °F deltas: the UI converts, the backend never does.
    assert in_c == in_f


@pytest.mark.asyncio
async def test_before_the_engine_exists_there_is_no_room_temperature(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    room_id = await _room(client)
    # Right after startup, before the scheduler builds the thermostat's engine.
    monkeypatch.setattr(client.app["scheduler"], "get_engine", lambda _eid: None)
    body = await _get(client, room_id)
    assert body["room_temp_f"] is None
    assert body["cycle_types"]["cool"]["status"] == "learning"
