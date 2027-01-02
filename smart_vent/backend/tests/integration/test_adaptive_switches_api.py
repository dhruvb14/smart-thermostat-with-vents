# SPDX-License-Identifier: AGPL-3.0-or-later
"""The adaptive vent control switches on the REST write boundary (Issue #808)."""

from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient

THERMO = "climate.test_thermostat"


async def _room(client: TestClient, **extra) -> dict:
    resp = await client.post(
        "/api/rooms", json={"name": "Back bedroom", "thermostat_entity_id": THERMO, **extra}
    )
    return {"status": resp.status, "body": await resp.json()}


@pytest.mark.asyncio
async def test_room_switch_defaults_off_and_can_be_set(client: TestClient) -> None:
    created = await _room(client)
    assert created["status"] == 201
    room = created["body"]
    assert room["adaptive_vent_enabled"] is False

    resp = await client.put(f"/api/rooms/{room['id']}", json={"adaptive_vent_enabled": True})
    assert resp.status == 200
    assert (await resp.json())["adaptive_vent_enabled"] is True
    fetched = await (await client.get(f"/api/rooms/{room['id']}")).json()
    assert fetched["adaptive_vent_enabled"] is True


@pytest.mark.asyncio
async def test_room_can_be_created_with_the_switch_on(client: TestClient) -> None:
    created = await _room(client, adaptive_vent_enabled=True)
    assert created["status"] == 201
    assert created["body"]["adaptive_vent_enabled"] is True


@pytest.mark.asyncio
async def test_room_switch_rejects_non_booleans(client: TestClient) -> None:
    created = await _room(client, adaptive_vent_enabled="yes")
    assert created["status"] == 400
    assert created["body"]["error"] == "adaptive_vent_enabled must be true or false"

    room = (await _room(client))["body"]
    resp = await client.put(f"/api/rooms/{room['id']}", json={"adaptive_vent_enabled": 1})
    assert resp.status == 400
    assert (await resp.json())["error"] == "adaptive_vent_enabled must be true or false"
    fetched = await (await client.get(f"/api/rooms/{room['id']}")).json()
    assert fetched["adaptive_vent_enabled"] is False


async def _thermostats(client: TestClient) -> dict:
    rows = await (await client.get("/api/thermostats")).json()
    row: dict = next(r for r in rows if r["thermostat_entity_id"] == THERMO)
    return row


@pytest.mark.asyncio
async def test_thermostat_switch_on_create_and_update(client: TestClient) -> None:
    resp = await client.post(
        "/api/thermostats",
        json={"thermostat_entity_id": THERMO, "total_vents_count": 4},
    )
    assert resp.status in (200, 201), await resp.text()
    assert (await _thermostats(client))["adaptive_vent_enabled"] is False

    resp = await client.put(f"/api/thermostats/{THERMO}", json={"adaptive_vent_enabled": True})
    assert resp.status == 200, await resp.text()
    assert (await _thermostats(client))["adaptive_vent_enabled"] is True


@pytest.mark.asyncio
async def test_thermostat_created_with_switch_on(client: TestClient) -> None:
    resp = await client.post(
        "/api/thermostats",
        json={
            "thermostat_entity_id": THERMO,
            "total_vents_count": 4,
            "adaptive_vent_enabled": True,
        },
    )
    assert resp.status in (200, 201), await resp.text()
    assert (await _thermostats(client))["adaptive_vent_enabled"] is True


@pytest.mark.asyncio
async def test_thermostat_switch_rejects_non_booleans(client: TestClient) -> None:
    resp = await client.post(
        "/api/thermostats",
        json={
            "thermostat_entity_id": THERMO,
            "total_vents_count": 4,
            "adaptive_vent_enabled": "on",
        },
    )
    assert resp.status == 400
    assert (await resp.json())["error"] == "adaptive_vent_enabled must be true or false"

    await client.post(
        "/api/thermostats", json={"thermostat_entity_id": THERMO, "total_vents_count": 4}
    )
    resp = await client.put(f"/api/thermostats/{THERMO}", json={"adaptive_vent_enabled": 0})
    assert resp.status == 400
    assert (await _thermostats(client))["adaptive_vent_enabled"] is False
