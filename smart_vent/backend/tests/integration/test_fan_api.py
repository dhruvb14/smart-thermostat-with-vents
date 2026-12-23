# SPDX-License-Identifier: AGPL-3.0-or-later
"""The fan purge / circulation settings over REST and MQTT (Issue #779).

The behaviour is pinned in ``test_fan_circulation.py`` and
``test_fan_switch.py``; this file pins the write boundary: what each of the
eleven thermostat fields accepts, what it refuses and with which message, on
both ``POST`` and ``PUT``. The fan switch (``fan_entity_id``) and the humidity
sensor (``fan_humidity_entity_id``) are checked against Home Assistant, so
each has its own section below rather than a place in ``EVERY_FIELD``.
"""

from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient

from backend import db

from .test_mqtt_bridge import PREFIX, bridge  # noqa: F401  (fixture re-export)

THERMO = "climate.test_thermostat"
FAN_FIELDS = (
    "fan_purge_heat_min",
    "fan_purge_cool_min",
    "fan_purge_max_humidity",
    "fan_circulation_min",
    "fan_circulation_idle_min",
    "fan_circulation_quiet_start",
    "fan_circulation_quiet_end",
    "fan_circulation_in_vacation",
    "fan_on_mode",
)
EVERY_FIELD = {
    "fan_purge_heat_min": 4,
    "fan_purge_cool_min": 3,
    "fan_purge_max_humidity": 55,
    "fan_circulation_min": 10,
    "fan_circulation_idle_min": 90,
    "fan_circulation_quiet_start": "22:30",
    "fan_circulation_quiet_end": "06:45",
    "fan_circulation_in_vacation": True,
    "fan_on_mode": "on",
}


async def _register(client: TestClient, **extra) -> None:
    resp = await client.post(
        "/api/thermostats",
        json={"thermostat_entity_id": THERMO, "total_vents_count": 4, **extra},
    )
    assert resp.status in (200, 201), await resp.text()


async def _row(client: TestClient) -> dict:
    rows = await (await client.get("/api/thermostats")).json()
    row: dict = next(r for r in rows if r["thermostat_entity_id"] == THERMO)
    return row


async def _put(client: TestClient, body: dict):
    return await client.put(f"/api/thermostats/{THERMO}", json=body)


@pytest.mark.asyncio
async def test_a_new_thermostat_reads_the_defaults(client: TestClient) -> None:
    await _register(client)
    row = await _row(client)
    assert {f: row[f] for f in FAN_FIELDS} == {
        "fan_purge_heat_min": 0,
        "fan_purge_cool_min": 0,
        "fan_purge_max_humidity": 60,
        "fan_circulation_min": 0,
        "fan_circulation_idle_min": 60,
        "fan_circulation_quiet_start": None,
        "fan_circulation_quiet_end": None,
        "fan_circulation_in_vacation": False,
        "fan_on_mode": None,
    }


@pytest.mark.asyncio
async def test_every_field_round_trips_on_put(client: TestClient) -> None:
    await _register(client)
    resp = await _put(client, EVERY_FIELD)
    assert resp.status == 200, await resp.text()
    row = await _row(client)
    assert {f: row[f] for f in FAN_FIELDS} == EVERY_FIELD


@pytest.mark.asyncio
async def test_every_field_is_accepted_on_create(client: TestClient) -> None:
    await _register(client, **EVERY_FIELD)
    row = await _row(client)
    assert {f: row[f] for f in FAN_FIELDS} == EVERY_FIELD


@pytest.mark.asyncio
async def test_nullable_fields_clear_and_blank_mode_means_auto_detect(client: TestClient) -> None:
    await _register(client, **EVERY_FIELD)
    resp = await _put(
        client,
        {
            "fan_purge_max_humidity": None,
            "fan_circulation_quiet_start": None,
            "fan_circulation_quiet_end": None,
            "fan_on_mode": "   ",
        },
    )
    assert resp.status == 200, await resp.text()
    row = await _row(client)
    assert row["fan_purge_max_humidity"] is None
    assert row["fan_circulation_quiet_start"] is None and row["fan_circulation_quiet_end"] is None
    assert row["fan_on_mode"] is None


@pytest.mark.asyncio
async def test_a_fan_mode_is_stored_without_surrounding_spaces(client: TestClient) -> None:
    await _register(client)
    assert (await _put(client, {"fan_on_mode": "  circulate "})).status == 200
    assert (await _row(client))["fan_on_mode"] == "circulate"


@pytest.mark.asyncio
async def test_a_whole_float_is_stored_as_an_int(client: TestClient) -> None:
    await _register(client)
    assert (await _put(client, {"fan_purge_cool_min": 5.0})).status == 200
    tc = await db.get_thermostat_config(client.app["scheduler"]._db_conn, THERMO)
    assert tc.fan_purge_cool_min == 5 and isinstance(tc.fan_purge_cool_min, int)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field, value, message",
    [
        ("fan_purge_heat_min", None, "fan_purge_heat_min cannot be null"),
        ("fan_purge_heat_min", "5", "fan_purge_heat_min must be a whole number"),
        ("fan_purge_heat_min", True, "fan_purge_heat_min must be a whole number"),
        ("fan_purge_heat_min", 2.5, "fan_purge_heat_min must be a whole number"),
        ("fan_purge_heat_min", float("nan"), "fan_purge_heat_min must be a whole number"),
        ("fan_purge_heat_min", float("inf"), "fan_purge_heat_min must be a whole number"),
        ("fan_purge_heat_min", -1, "fan_purge_heat_min must be between 0 and 30"),
        ("fan_purge_heat_min", 31, "fan_purge_heat_min must be between 0 and 30"),
        # A huge int must stay a 400, never overflow into a 500.
        ("fan_purge_heat_min", 10**400, "fan_purge_heat_min must be between 0 and 30"),
        ("fan_purge_cool_min", 31, "fan_purge_cool_min must be between 0 and 30"),
        ("fan_purge_max_humidity", 0, "fan_purge_max_humidity must be between 1 and 100"),
        ("fan_purge_max_humidity", 101, "fan_purge_max_humidity must be between 1 and 100"),
        ("fan_circulation_min", 61, "fan_circulation_min must be between 0 and 60"),
        ("fan_circulation_min", None, "fan_circulation_min cannot be null"),
        ("fan_circulation_idle_min", 9, "fan_circulation_idle_min must be between 10 and 720"),
        ("fan_circulation_idle_min", 721, "fan_circulation_idle_min must be between 10 and 720"),
        (
            "fan_circulation_quiet_start",
            "7:00",
            "fan_circulation_quiet_start must be a time written as HH:MM",
        ),
        (
            "fan_circulation_quiet_start",
            "24:00",
            "fan_circulation_quiet_start must be a time written as HH:MM",
        ),
        (
            "fan_circulation_quiet_end",
            "07-00",
            "fan_circulation_quiet_end must be a time written as HH:MM",
        ),
        (
            "fan_circulation_quiet_end",
            700,
            "fan_circulation_quiet_end must be a time written as HH:MM",
        ),
        (
            "fan_circulation_in_vacation",
            "yes",
            "fan_circulation_in_vacation must be true or false",
        ),
        ("fan_circulation_in_vacation", None, "fan_circulation_in_vacation cannot be null"),
        ("fan_on_mode", 1, "fan_on_mode must be text of at most 64 characters"),
        ("fan_on_mode", "x" * 65, "fan_on_mode must be text of at most 64 characters"),
    ],
)
async def test_bad_values_are_refused_on_put(client: TestClient, field, value, message) -> None:
    await _register(client)
    resp = await _put(client, {field: value})
    assert resp.status == 400
    assert (await resp.json())["error"] == message


@pytest.mark.asyncio
async def test_bad_values_are_refused_on_create(client: TestClient) -> None:
    resp = await client.post(
        "/api/thermostats",
        json={"thermostat_entity_id": THERMO, "total_vents_count": 4, "fan_circulation_min": 99},
    )
    assert resp.status == 400
    assert (await resp.json())["error"] == "fan_circulation_min must be between 0 and 60"
    rows = await (await client.get("/api/thermostats")).json()
    assert all(r["thermostat_entity_id"] != THERMO for r in rows), "nothing was stored"


@pytest.mark.asyncio
async def test_quiet_hours_need_both_ends(client: TestClient) -> None:
    await _register(client)
    resp = await _put(client, {"fan_circulation_quiet_start": "22:00"})
    assert resp.status == 400
    assert (await resp.json())["error"] == (
        "Set both fan_circulation_quiet_start and fan_circulation_quiet_end, or neither"
    )
    # The pair goes in together; afterwards one end can move on its own.
    pair = {"fan_circulation_quiet_start": "22:00", "fan_circulation_quiet_end": "07:00"}
    assert (await _put(client, pair)).status == 200
    assert (await _put(client, {"fan_circulation_quiet_end": "06:00"})).status == 200
    assert (await _row(client))["fan_circulation_quiet_end"] == "06:00"
    # Clearing just one end is refused too.
    resp = await _put(client, {"fan_circulation_quiet_end": None})
    assert resp.status == 400


@pytest.mark.asyncio
async def test_quiet_hours_must_differ(client: TestClient) -> None:
    await _register(client)
    resp = await _put(
        client, {"fan_circulation_quiet_start": "22:00", "fan_circulation_quiet_end": "22:00"}
    )
    assert resp.status == 400
    assert (await resp.json())["error"] == (
        "fan_circulation_quiet_start and fan_circulation_quiet_end must differ"
    )


@pytest.mark.asyncio
async def test_quiet_hours_are_checked_on_create(client: TestClient) -> None:
    resp = await client.post(
        "/api/thermostats",
        json={
            "thermostat_entity_id": THERMO,
            "total_vents_count": 4,
            "fan_circulation_quiet_end": "07:00",
        },
    )
    assert resp.status == 400


@pytest.mark.asyncio
async def test_mqtt_sets_the_three_exposed_durations(client, bridge, fake_ha) -> None:  # noqa: F811
    await _register(client)
    node = "climate_test_thermostat"
    for key, payload in (
        ("fan_purge_heat_min", "4"),
        ("fan_purge_cool_min", "5.0"),
        ("fan_circulation_min", "15"),
    ):
        await bridge.handle_message(f"{PREFIX}/thermostat/{node}/{key}/set", payload)
        result = bridge.transport.results()[f"{PREFIX}/thermostat/{node}/{key}/set/result"]
        assert result == {"ok": True}, key
    row = await _row(client)
    assert (row["fan_purge_heat_min"], row["fan_purge_cool_min"], row["fan_circulation_min"]) == (
        4,
        5,
        15,
    )
    await bridge.handle_message(f"{PREFIX}/thermostat/{node}/fan_circulation_min/set", "61")
    result = bridge.transport.results()[
        f"{PREFIX}/thermostat/{node}/fan_circulation_min/set/result"
    ]
    assert result["ok"] is False
    assert (await _row(client))["fan_circulation_min"] == 15


# ---------------------------------------------------------------------------
# fan_humidity_entity_id: where the cooling purge's humidity limit reads
# ---------------------------------------------------------------------------

HUMIDITY_SENSOR = "sensor.hall_humidity"


def _seed_sensor(fake_ha, entity_id: str = HUMIDITY_SENSOR, device_class: str | None = "humidity"):
    attrs = {"unit_of_measurement": "%"}
    if device_class is not None:
        attrs["device_class"] = device_class
    fake_ha.seed_state(entity_id, "48", attrs)


@pytest.mark.asyncio
async def test_humidity_sensor_defaults_to_the_thermostat_and_round_trips(
    client: TestClient, fake_ha
) -> None:
    await _register(client)
    assert (await _row(client))["fan_humidity_entity_id"] is None
    _seed_sensor(fake_ha)
    resp = await _put(client, {"fan_humidity_entity_id": f"  {HUMIDITY_SENSOR} "})
    assert resp.status == 200, await resp.text()
    assert (await _row(client))["fan_humidity_entity_id"] == HUMIDITY_SENSOR
    tc = await db.get_thermostat_config(client.app["scheduler"]._db_conn, THERMO)
    assert tc.fan_humidity_entity_id == HUMIDITY_SENSOR


@pytest.mark.asyncio
@pytest.mark.parametrize("blank", [None, "", "   "])
async def test_a_blank_humidity_sensor_goes_back_to_the_thermostat(
    client: TestClient, fake_ha, blank
) -> None:
    _seed_sensor(fake_ha)
    await _register(client, fan_humidity_entity_id=HUMIDITY_SENSOR)
    assert (await _row(client))["fan_humidity_entity_id"] == HUMIDITY_SENSOR
    assert (await _put(client, {"fan_humidity_entity_id": blank})).status == 200
    assert (await _row(client))["fan_humidity_entity_id"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value, device_class, message",
    [
        (5, None, "fan_humidity_entity_id must be a sensor entity id or null"),
        (
            "sensor." + "x" * 300,
            None,
            "fan_humidity_entity_id must be a sensor entity id or null",
        ),
        ("climate.hall", None, "fan_humidity_entity_id must be a sensor.* entity"),
        ("sensor.nowhere", None, "Entity 'sensor.nowhere' not found in Home Assistant"),
        # A battery reports % too: the device class, not the unit, decides.
        (
            "sensor.hall_battery",
            "battery",
            "sensor.hall_battery is not a humidity sensor (its device class is 'battery')",
        ),
        (
            "sensor.hall_level",
            "",
            "sensor.hall_level is not a humidity sensor (it has no device class)",
        ),
    ],
)
async def test_bad_humidity_sensors_are_refused(
    client: TestClient, fake_ha, value, device_class, message
) -> None:
    await _register(client)
    if device_class is not None:
        _seed_sensor(fake_ha, value, device_class or None)
    for send in (_put, None):
        if send is None:
            resp = await client.post(
                "/api/thermostats",
                json={
                    "thermostat_entity_id": "climate.other",
                    "total_vents_count": 4,
                    "fan_humidity_entity_id": value,
                },
            )
        else:
            resp = await send(client, {"fan_humidity_entity_id": value})
        assert resp.status == 400
        assert (await resp.json())["error"] == message
    assert (await _row(client))["fan_humidity_entity_id"] is None


@pytest.mark.asyncio
async def test_an_offline_humidity_sensor_does_not_block_other_changes(
    client: TestClient, fake_ha
) -> None:
    """Saving the form re-sends the stored sensor; Home Assistant not knowing
    it right now must not refuse an unrelated edit."""
    _seed_sensor(fake_ha)
    await _register(client, fan_humidity_entity_id=HUMIDITY_SENSOR)
    fake_ha._state.pop(HUMIDITY_SENSOR)
    resp = await _put(client, {"fan_humidity_entity_id": HUMIDITY_SENSOR, "fan_purge_cool_min": 4})
    assert resp.status == 200, await resp.text()
    row = await _row(client)
    assert row["fan_humidity_entity_id"] == HUMIDITY_SENSOR
    assert row["fan_purge_cool_min"] == 4


@pytest.mark.asyncio
async def test_the_entity_list_filters_by_device_class(client: TestClient, fake_ha) -> None:
    _seed_sensor(fake_ha)
    _seed_sensor(fake_ha, "sensor.hall_battery", "battery")
    _seed_sensor(fake_ha, "sensor.hall_plain", None)
    resp = await client.get("/api/ha/entities?domain=sensor&device_class=humidity")
    assert resp.status == 200
    assert [e["entity_id"] for e in await resp.json()] == [HUMIDITY_SENSOR]


# ---------------------------------------------------------------------------
# fan_entity_id: a switch that runs the fan instead of the thermostat's fan mode
# ---------------------------------------------------------------------------

FAN_SWITCH = "switch.hvac_fan"
NOT_A_SWITCH = "fan_entity_id must be a switch.*, fan.* or input_boolean.* entity"


@pytest.mark.asyncio
@pytest.mark.parametrize("entity_id", [FAN_SWITCH, "fan.air_handler", "input_boolean.hvac_fan"])
async def test_a_fan_switch_defaults_to_the_fan_mode_and_round_trips(
    client: TestClient, fake_ha, entity_id
) -> None:
    await _register(client)
    assert (await _row(client))["fan_entity_id"] is None
    fake_ha.seed_state(entity_id, "off", {})
    resp = await _put(client, {"fan_entity_id": f"  {entity_id} "})
    assert resp.status == 200, await resp.text()
    assert (await _row(client))["fan_entity_id"] == entity_id
    tc = await db.get_thermostat_config(client.app["scheduler"]._db_conn, THERMO)
    assert tc.fan_entity_id == entity_id


@pytest.mark.asyncio
@pytest.mark.parametrize("blank", [None, "", "   "])
async def test_a_blank_fan_switch_goes_back_to_the_fan_mode(
    client: TestClient, fake_ha, blank
) -> None:
    fake_ha.seed_state(FAN_SWITCH, "off", {})
    await _register(client, fan_entity_id=FAN_SWITCH)
    assert (await _row(client))["fan_entity_id"] == FAN_SWITCH
    assert (await _put(client, {"fan_entity_id": blank})).status == 200
    assert (await _row(client))["fan_entity_id"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value, message",
    [
        (5, "fan_entity_id must be an entity id or null"),
        ("switch." + "x" * 300, "fan_entity_id must be an entity id or null"),
        # A light is on/off too, but nothing about it says it runs the blower.
        ("light.hall", NOT_A_SWITCH),
        (THERMO, NOT_A_SWITCH),
        ("switch.nowhere", "Entity 'switch.nowhere' not found in Home Assistant"),
    ],
)
async def test_bad_fan_switches_are_refused(client: TestClient, fake_ha, value, message) -> None:
    await _register(client)
    fake_ha.seed_state("light.hall", "off", {})
    for send in (_put, None):
        if send is None:
            resp = await client.post(
                "/api/thermostats",
                json={
                    "thermostat_entity_id": "climate.other",
                    "total_vents_count": 4,
                    "fan_entity_id": value,
                },
            )
        else:
            resp = await send(client, {"fan_entity_id": value})
        assert resp.status == 400
        assert (await resp.json())["error"] == message
    assert (await _row(client))["fan_entity_id"] is None


@pytest.mark.asyncio
async def test_an_offline_fan_switch_does_not_block_other_changes(
    client: TestClient, fake_ha
) -> None:
    fake_ha.seed_state(FAN_SWITCH, "off", {})
    await _register(client, fan_entity_id=FAN_SWITCH)
    fake_ha._state.pop(FAN_SWITCH)
    resp = await _put(client, {"fan_entity_id": FAN_SWITCH, "fan_circulation_min": 12})
    assert resp.status == 200, await resp.text()
    row = await _row(client)
    assert row["fan_entity_id"] == FAN_SWITCH
    assert row["fan_circulation_min"] == 12
