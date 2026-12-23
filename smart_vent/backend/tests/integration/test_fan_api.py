# SPDX-License-Identifier: AGPL-3.0-or-later
"""The fan purge / circulation settings over REST and MQTT (Issue #779).

The behaviour is pinned in ``test_fan_circulation.py``; this file pins the
write boundary: what each of the nine thermostat fields accepts, what it
refuses and with which message, on both ``POST`` and ``PUT``.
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
