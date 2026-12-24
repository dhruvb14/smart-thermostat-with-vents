# SPDX-License-Identifier: AGPL-3.0-or-later
"""Non-temperature sensors on a room's temperature list (Issue #782).

The issue's repro: a room whose temperature sensor reads 72 °F read 58 °F once
the humidity sensor from the same multi-sensor (44 %) was added, and Plenum
called for heat to raise a reading the room could not reach. These tests pin
the four parts of the fix end to end against the full app:

* the add-sensor write boundary refuses such a sensor with a 400 naming what it
  measures;
* the Rooms page picker query (``temperature_sensor=true``) leaves it out;
* a row that is already stored (an install upgraded from before the fix) stays
  where it is but is skipped by the engine, announced once in the event log,
  and listed by ``/api/sensor-health`` so the UI banner can name it;
* removing it clears the report.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import aiosqlite
import pytest

from backend import db
from backend.models import RoomSensor

THERMO = "climate.test_thermostat"
TEMP = "sensor.den_temperature"
HUMIDITY = "sensor.den_humidity"


def _seed_den(fake_ha) -> None:
    """The issue's table: 72 °F temperature, 44 % humidity; the room wants 72 °F."""
    fake_ha.seed_state(
        THERMO,
        "heat",
        {"current_temperature": 72.0, "temperature": 72.0, "hvac_action": "idle"},
    )
    fake_ha.seed_state(TEMP, "72.0", {"unit_of_measurement": "°F", "device_class": "temperature"})
    fake_ha.seed_state(HUMIDITY, "44.0", {"unit_of_measurement": "%", "device_class": "humidity"})
    fake_ha.seed_state("cover.den_vent", "open", {})


async def _create_den(client) -> str:
    resp = await client.post("/api/rooms", json={"name": "Den", "thermostat_entity_id": THERMO})
    room_id: str = (await resp.json())["id"]
    await client.post(f"/api/rooms/{room_id}/sensors", json={"entity_id": TEMP})
    await client.post(
        f"/api/rooms/{room_id}/vents",
        json={"entity_id": "cover.den_vent", "control_method": "open_close"},
    )
    now = datetime.now(UTC)
    await client.post(
        f"/api/rooms/{room_id}/schedules",
        json={
            "days_of_week": list(range(7)),
            "start_time": (now - timedelta(hours=1)).time().isoformat(timespec="minutes"),
            "end_time": (now + timedelta(hours=1)).time().isoformat(timespec="minutes"),
            "target_temp": 72.0,
        },
    )
    return room_id


class TestWriteBoundary:
    @pytest.mark.asyncio
    async def test_humidity_sensor_is_refused(self, client, fake_ha) -> None:
        _seed_den(fake_ha)
        room_id = await _create_den(client)

        resp = await client.post(f"/api/rooms/{room_id}/sensors", json={"entity_id": HUMIDITY})

        assert resp.status == 400
        assert (await resp.json())["error"] == (
            "sensor.den_humidity is not a temperature sensor: it measures humidity in %. "
            "Pick a sensor that reports °F or °C."
        )
        sensors = await (await client.get(f"/api/rooms/{room_id}/sensors")).json()
        assert [s["entity_id"] for s in sensors] == [TEMP]

    @pytest.mark.asyncio
    async def test_kelvin_sensor_is_refused(self, client, fake_ha) -> None:
        _seed_den(fake_ha)
        fake_ha.seed_state("sensor.den_kelvin", "295", {"unit_of_measurement": "K"})
        room_id = await _create_den(client)

        resp = await client.post(
            f"/api/rooms/{room_id}/sensors", json={"entity_id": "sensor.den_kelvin"}
        )

        assert resp.status == 400
        assert "reports in K, not °F or °C" in (await resp.json())["error"]

    @pytest.mark.asyncio
    async def test_unitless_and_unknown_sensors_are_accepted(self, client, fake_ha) -> None:
        _seed_den(fake_ha)
        fake_ha.seed_state("sensor.den_template", "71.5", {})
        room_id = await _create_den(client)

        for eid in ("sensor.den_template", "sensor.not_reported_yet"):
            resp = await client.post(f"/api/rooms/{room_id}/sensors", json={"entity_id": eid})
            assert resp.status == 201, eid


class TestPicker:
    @pytest.mark.asyncio
    async def test_temperature_sensor_filter_hides_the_humidity_sibling(
        self, client, fake_ha
    ) -> None:
        _seed_den(fake_ha)
        fake_ha.seed_state("sensor.den_template", "71.5", {})
        fake_ha.seed_state("sensor.den_power", "12", {"unit_of_measurement": "W"})

        everything = await (await client.get("/api/ha/entities?domain=sensor")).json()
        filtered = await (
            await client.get("/api/ha/entities?domain=sensor&temperature_sensor=true")
        ).json()

        assert {e["entity_id"] for e in everything} == {
            TEMP,
            HUMIDITY,
            "sensor.den_template",
            "sensor.den_power",
        }
        assert {e["entity_id"] for e in filtered} == {TEMP, "sensor.den_template"}


async def _insert_pre_upgrade_row(db_path: str, room_id: str, entity_id: str) -> None:
    """Store a sensor row the way a pre-#782 install has it: no check applied."""
    async with aiosqlite.connect(db_path) as conn:
        await db.add_room_sensor(conn, RoomSensor.create(room_id=room_id, entity_id=entity_id))


class TestUpgradedInstall:
    @pytest.mark.asyncio
    async def test_stored_humidity_sensor_is_skipped_reported_and_cleared(
        self, make_client, fake_ha, db_path
    ) -> None:
        _seed_den(fake_ha)

        # Before the upgrade: the room exists and the humidity sensor sits on
        # its temperature list (written straight to the database, as the old
        # add-sensor route accepted anything).
        old = await make_client(require_auth=False)
        room_id = await _create_den(old)
        await old.close()
        await _insert_pre_upgrade_row(db_path, room_id, HUMIDITY)

        # The upgrade: a new app on the same database runs every migration.
        client = await make_client(require_auth=False)

        # Nothing was deleted or migrated away.
        sensors = await (await client.get(f"/api/rooms/{room_id}/sensors")).json()
        assert {s["entity_id"] for s in sensors} == {TEMP, HUMIDITY}

        # The banner's data names the room, the sensor and what it measures,
        # and does not also call it stale.
        health = await (await client.get("/api/sensor-health")).json()
        assert health["rooms"] == [
            {
                "room_id": room_id,
                "room_name": "Den",
                "thermostat_entity_id": THERMO,
                "stale_sensors": [],
                "ignored_sensors": [
                    {
                        "entity_id": HUMIDITY,
                        "reason": "not_temperature",
                        "device_class": "humidity",
                        "unit": "%",
                        "detail": "measures humidity in %",
                    }
                ],
            }
        ]

        # The engine reads 72 °F, not (72 + 44) / 2 = 58 °F, so the room is at
        # its 72 °F target and no heating cycle starts to chase 14 °F.
        scheduler = client.app["scheduler"]
        await scheduler._tick_all()
        assert await (await client.get("/api/logs")).json() == []
        engine = scheduler._engines[THERMO]
        room = await db.get_room(await scheduler.get_db(), room_id)
        assert engine._get_avg_temp(room) == 72.0
        assert engine._sensor_counts(room) == (2, 1)

        # One warning, however many ticks.
        await scheduler._tick_all()
        events = await (await client.get("/api/logs/events?level=warning")).json()
        warnings = [e["message"] for e in events if HUMIDITY in e["message"]]
        assert warnings == [
            "Sensor sensor.den_humidity in room 'Den' is not a temperature sensor: it "
            "measures humidity in %. It is left out of the room temperature average; "
            "remove it from the room's Temperature Sensors."
        ]

        # The fix: removing the sensor clears the report, so the banner goes.
        resp = await client.delete(f"/api/rooms/{room_id}/sensors/{HUMIDITY}")
        assert resp.status == 200
        health = await (await client.get("/api/sensor-health")).json()
        assert health["rooms"] == []


class TestE2ESeedRoute:
    """``POST /api/dev/seed-unchecked-sensor``: the E2E stack's way to build the
    upgraded-install state the banner goldens need (#782)."""

    URL = "/api/dev/seed-unchecked-sensor"

    @pytest.mark.asyncio
    async def test_absent_outside_the_e2e_stack(self, client, fake_ha, monkeypatch) -> None:
        monkeypatch.delenv("PLENUM_E2E_FIXTURES", raising=False)
        await client.post("/api/system/dev-mode", json={"dev_mode": True})
        resp = await client.post(self.URL, json={"room_id": "x", "entity_id": HUMIDITY})
        assert resp.status == 404

    @pytest.mark.asyncio
    async def test_needs_dev_mode(self, client, fake_ha, monkeypatch) -> None:
        monkeypatch.setenv("PLENUM_E2E_FIXTURES", "1")
        resp = await client.post(self.URL, json={"room_id": "x", "entity_id": HUMIDITY})
        assert resp.status == 403

    @pytest.mark.asyncio
    async def test_validates_its_body(self, client, fake_ha, monkeypatch) -> None:
        monkeypatch.setenv("PLENUM_E2E_FIXTURES", "1")
        await client.post("/api/system/dev-mode", json={"dev_mode": True})
        assert (await client.post(self.URL, json={"room_id": "x"})).status == 400
        missing = await client.post(self.URL, json={"room_id": "nope", "entity_id": HUMIDITY})
        assert missing.status == 404

    @pytest.mark.asyncio
    async def test_stores_the_sensor_without_the_check(self, client, fake_ha, monkeypatch) -> None:
        monkeypatch.setenv("PLENUM_E2E_FIXTURES", "1")
        _seed_den(fake_ha)
        room_id = await _create_den(client)
        await client.post("/api/system/dev-mode", json={"dev_mode": True})

        resp = await client.post(self.URL, json={"room_id": room_id, "entity_id": HUMIDITY})

        assert resp.status == 201
        health = await (await client.get("/api/sensor-health")).json()
        assert [s["entity_id"] for s in health["rooms"][0]["ignored_sensors"]] == [HUMIDITY]
