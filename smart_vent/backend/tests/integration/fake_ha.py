# SPDX-License-Identifier: AGPL-3.0-or-later
"""
In-memory stand-in for ``HAClient`` used by integration tests.

Mirrors every public method on ``smart_vent.backend.ha_client.HAClient`` so
integration tests don't silently rely on ``MagicMock`` attribute
auto-creation. The real HA client is a WebSocket client that caches
entity states and forwards service calls over the wire; this fake does the
same thing against a local dict, records every service call it receives,
and dispatches to registered subscribers when entity state changes.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

StateCallback = Callable[[str, dict], Coroutine]


@dataclass
class ServiceCall:
    domain: str
    service: str
    data: dict[str, Any]


class FakeHomeAssistant:
    """Concrete HAClient stand-in backed by an in-memory state dict."""

    def __init__(self) -> None:
        self._state: dict[str, dict] = {}
        self._listeners: dict[str, list[StateCallback]] = defaultdict(list)
        self._wildcard_listeners: list[StateCallback] = []
        self._connected = asyncio.Event()
        self._connected.set()
        self.calls: list[ServiceCall] = []
        self.dev_mode: bool = False
        self._dev_logger: Any | None = None
        # HA's configured system temperature unit, mirroring HAClient. Climate
        # reads/writes in the engine normalise against this. Default "F";
        # Celsius integration tests set it to "C" and seed °C climate states.
        self.ha_temp_unit: str = "F"
        # Fan-mode knobs for the fan purge / circulation tests (Issue #779):
        # whether set_fan_mode is reflected into the climate state (a real
        # thermostat that ignores the command leaves it unchanged), and whether
        # the call raises (HA rejecting the service call).
        self.reflect_fan_mode: bool = True
        self.fail_fan_mode: bool = False
        # The same two knobs for a fan switch (switch / fan / input_boolean).
        self.reflect_switch: bool = True
        self.fail_switch: bool = False

    # ------------------------------------------------------------------
    # Test helpers
    # ------------------------------------------------------------------

    def seed_state(
        self,
        entity_id: str,
        state: str,
        attributes: dict | None = None,
        *,
        last_updated: str | None = None,
    ) -> None:
        """Set an entity's state without firing subscribers (setup).

        ``last_updated`` defaults to ``now`` so seeded readings are treated as
        fresh by the sensor-staleness guard (Issue #211). Pass an older ISO
        timestamp to seed a stale reading explicitly.
        """
        self._state[entity_id] = {
            "entity_id": entity_id,
            "state": state,
            "attributes": dict(attributes or {}),
            "last_updated": last_updated or datetime.now(UTC).isoformat(),
        }

    async def set_entity_state(
        self,
        entity_id: str,
        state: str,
        attributes: dict | None = None,
        *,
        last_updated: str | None = None,
    ) -> None:
        """Mutate state and dispatch subscribers (simulates state_changed)."""
        self._state[entity_id] = {
            "entity_id": entity_id,
            "state": state,
            "attributes": dict(attributes or {}),
            "last_updated": last_updated or datetime.now(UTC).isoformat(),
        }
        await self._dispatch(entity_id)

    def reset_calls(self) -> None:
        self.calls.clear()

    def calls_for(self, service: str) -> list[ServiceCall]:
        return [c for c in self.calls if c.service == service]

    # ------------------------------------------------------------------
    # Mirror of HAClient public API
    # ------------------------------------------------------------------

    async def start(self) -> None:
        self._connected.set()

    async def stop(self) -> None:
        self._connected.clear()

    async def wait_connected(self, timeout: float = 30.0) -> None:
        await asyncio.wait_for(self._connected.wait(), timeout=timeout)

    @property
    def is_connected(self) -> bool:
        return self._connected.is_set()

    def set_dev_logger(self, logger: Any | None) -> None:
        self._dev_logger = logger

    def subscribe(self, entity_id: str, callback: StateCallback) -> None:
        self._listeners[entity_id].append(callback)

    def subscribe_all(self, callback: StateCallback) -> None:
        self._wildcard_listeners.append(callback)

    def get_state(self, entity_id: str) -> dict | None:
        return self._state.get(entity_id)

    def get_state_attr(self, entity_id: str, attribute: str, default: Any = None) -> Any:
        s = self._state.get(entity_id)
        if s is None:
            return default
        return s.get("attributes", {}).get(attribute, default)

    def get_numeric_state(self, entity_id: str, max_age_min: float | None = None) -> float | None:
        s = self._state.get(entity_id)
        if s is None:
            return None
        try:
            value = float(s["state"])
        except (ValueError, KeyError, TypeError):
            return None
        if max_age_min is not None and self._state_age(s) > timedelta(minutes=max_age_min):
            return None
        unit = s.get("attributes", {}).get("unit_of_measurement", "")
        if unit == "°C":
            value = value * 9 / 5 + 32
        return value

    def get_state_age_seconds(self, entity_id: str) -> float | None:
        s = self._state.get(entity_id)
        if s is None:
            return None
        return self._state_age(s).total_seconds()

    @staticmethod
    def _state_age(state: dict) -> timedelta:
        raw = state.get("last_updated") or state.get("last_changed")
        if not raw:
            return timedelta.max
        try:
            ts = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return timedelta.max
        return datetime.now(UTC) - ts

    async def fetch_states(self) -> list[dict]:
        return list(self._state.values())

    async def get_temperature_unit(self) -> str:
        """Return the simulated HA system temperature unit (default 'F')."""
        return self.ha_temp_unit

    async def call_service(
        self, domain: str, service: str, service_data: dict | None = None
    ) -> dict:
        self.calls.append(
            ServiceCall(domain=domain, service=service, data=dict(service_data or {}))
        )
        return {}

    async def set_thermostat_temperature(
        self,
        entity_id: str,
        temperature: float,
        hvac_mode: str | None = None,
    ) -> None:
        data: dict = {"entity_id": entity_id, "temperature": temperature}
        if hvac_mode is not None:
            data["hvac_mode"] = hvac_mode
        if self.dev_mode:
            await self._dev_log(
                f"Would set thermostat → {temperature:.1f}°F",
                {
                    "entity_id": entity_id,
                    "temperature": temperature,
                    "hvac_mode": hvac_mode,
                    "action": "set_thermostat",
                },
            )
            return
        self.calls.append(ServiceCall(domain="climate", service="set_temperature", data=data))
        # Silently reflect the write into state so subsequent reads see the
        # new setpoint. We do NOT call set_entity_state here — real HA
        # surfaces state_changed on a different event loop tick, and
        # dispatching subscribers synchronously inside the engine's own
        # write path would re-enter the engine lock. Tests that want to
        # simulate a downstream state_changed should use set_entity_state.
        cur = self._state.get(entity_id, {"entity_id": entity_id, "attributes": {}})
        attrs = dict(cur.get("attributes") or {})
        attrs["temperature"] = temperature
        self._state[entity_id] = {
            "entity_id": entity_id,
            "state": cur.get("state", "cool"),
            "attributes": attrs,
        }

    async def set_thermostat_hvac_mode(self, entity_id: str, mode: str) -> None:
        if self.dev_mode:
            await self._dev_log(
                f"Would set thermostat {entity_id} hvac_mode → {mode}",
                {"entity_id": entity_id, "hvac_mode": mode, "action": "set_hvac_mode"},
            )
            return
        self.calls.append(
            ServiceCall(
                domain="climate",
                service="set_hvac_mode",
                data={"entity_id": entity_id, "hvac_mode": mode},
            )
        )
        cur = self._state.get(entity_id, {"attributes": {}})
        self._state[entity_id] = {
            "entity_id": entity_id,
            "state": mode,
            "attributes": dict(cur.get("attributes") or {}),
        }

    async def set_thermostat_fan_mode(self, entity_id: str, fan_mode: str) -> None:
        if self.dev_mode:
            await self._dev_log(
                f"Would set thermostat {entity_id} fan mode → {fan_mode}",
                {"entity_id": entity_id, "fan_mode": fan_mode, "action": "set_fan_mode"},
            )
            return
        if self.fail_fan_mode:
            raise RuntimeError("simulated set_fan_mode failure")
        self.calls.append(
            ServiceCall(
                domain="climate",
                service="set_fan_mode",
                data={"entity_id": entity_id, "fan_mode": fan_mode},
            )
        )
        if not self.reflect_fan_mode:
            return
        # Reflect silently, like set_thermostat_temperature (no dispatch).
        cur = self._state.get(entity_id, {"state": "heat", "attributes": {}})
        attrs = dict(cur.get("attributes") or {})
        attrs["fan_mode"] = fan_mode
        self._state[entity_id] = {
            "entity_id": entity_id,
            "state": cur.get("state", "heat"),
            "attributes": attrs,
            "last_updated": datetime.now(UTC).isoformat(),
        }

    async def set_switch(self, entity_id: str, on: bool) -> None:
        service = "turn_on" if on else "turn_off"
        if self.dev_mode:
            await self._dev_log(
                f"Would turn {'on' if on else 'off'} {entity_id}",
                {"entity_id": entity_id, "action": service},
            )
            return
        if self.fail_switch:
            raise RuntimeError(f"simulated {service} failure")
        self.calls.append(
            ServiceCall(
                domain=entity_id.split(".", 1)[0],
                service=service,
                data={"entity_id": entity_id},
            )
        )
        if not self.reflect_switch:
            return
        cur = self._state.get(entity_id, {"attributes": {}})
        self._state[entity_id] = {
            "entity_id": entity_id,
            "state": "on" if on else "off",
            "attributes": dict(cur.get("attributes") or {}),
            "last_updated": datetime.now(UTC).isoformat(),
        }

    async def set_thermostat_temperature_range(
        self, entity_id: str, low: float, high: float
    ) -> None:
        if self.dev_mode:
            await self._dev_log(
                f"Would set thermostat {entity_id} range → {low:.1f}–{high:.1f}°F",
                {
                    "entity_id": entity_id,
                    "target_temp_low": low,
                    "target_temp_high": high,
                    "action": "set_temperature_range",
                },
            )
            return
        self.calls.append(
            ServiceCall(
                domain="climate",
                service="set_temperature",
                data={
                    "entity_id": entity_id,
                    "hvac_mode": "heat_cool",
                    "target_temp_low": low,
                    "target_temp_high": high,
                },
            )
        )
        cur = self._state.get(entity_id, {"attributes": {}})
        attrs = dict(cur.get("attributes") or {})
        attrs["target_temp_low"] = low
        attrs["target_temp_high"] = high
        self._state[entity_id] = {
            "entity_id": entity_id,
            "state": "heat_cool",
            "attributes": attrs,
        }

    async def open_cover(self, entity_id: str) -> None:
        if self.dev_mode:
            await self._dev_log(
                f"Would open vent {entity_id}",
                {"entity_id": entity_id, "action": "open_vent"},
            )
            return
        self.calls.append(
            ServiceCall(domain="cover", service="open_cover", data={"entity_id": entity_id})
        )
        cur = self._state.get(entity_id, {"attributes": {}})
        self._state[entity_id] = {
            "entity_id": entity_id,
            "state": "open",
            "attributes": dict(cur.get("attributes") or {}),
        }

    async def close_cover(self, entity_id: str) -> None:
        if self.dev_mode:
            await self._dev_log(
                f"Would close vent {entity_id}",
                {"entity_id": entity_id, "action": "close_vent"},
            )
            return
        self.calls.append(
            ServiceCall(domain="cover", service="close_cover", data={"entity_id": entity_id})
        )
        cur = self._state.get(entity_id, {"attributes": {}})
        self._state[entity_id] = {
            "entity_id": entity_id,
            "state": "closed",
            "attributes": dict(cur.get("attributes") or {}),
        }

    async def set_cover_position(self, entity_id: str, position: int) -> None:
        if self.dev_mode:
            await self._dev_log(
                f"Would set vent {entity_id} position → {position}",
                {
                    "entity_id": entity_id,
                    "action": "set_position",
                    "position": position,
                },
            )
            return
        self.calls.append(
            ServiceCall(
                domain="cover",
                service="set_cover_position",
                data={"entity_id": entity_id, "position": position},
            )
        )
        cur = self._state.get(entity_id, {"attributes": {}})
        attrs = dict(cur.get("attributes") or {})
        attrs["current_position"] = position
        self._state[entity_id] = {
            "entity_id": entity_id,
            "state": "closed" if position == 0 else "open",
            "attributes": attrs,
        }

    async def set_cover_tilt_position(self, entity_id: str, tilt_position: int) -> None:
        if self.dev_mode:
            await self._dev_log(
                f"Would set vent {entity_id} tilt → {tilt_position}",
                {
                    "entity_id": entity_id,
                    "action": "set_tilt_position",
                    "tilt_position": tilt_position,
                },
            )
            return
        self.calls.append(
            ServiceCall(
                domain="cover",
                service="set_cover_tilt_position",
                data={"entity_id": entity_id, "tilt_position": tilt_position},
            )
        )
        cur = self._state.get(entity_id, {"attributes": {}})
        attrs = dict(cur.get("attributes") or {})
        attrs["current_tilt_position"] = tilt_position
        self._state[entity_id] = {
            "entity_id": entity_id,
            "state": "closed" if tilt_position == 0 else "open",
            "attributes": attrs,
        }

    async def toggle_cover(self, entity_id: str) -> None:
        if self.dev_mode:
            await self._dev_log(
                f"Would toggle vent {entity_id}",
                {"entity_id": entity_id, "action": "toggle"},
            )
            return
        self.calls.append(
            ServiceCall(domain="cover", service="toggle", data={"entity_id": entity_id})
        )
        cur = self._state.get(entity_id, {"state": "closed", "attributes": {}})
        new_state = "open" if cur.get("state") == "closed" else "closed"
        self._state[entity_id] = {
            "entity_id": entity_id,
            "state": new_state,
            "attributes": dict(cur.get("attributes") or {}),
        }

    async def get_entities_by_domain(self, domain: str) -> list[dict]:
        await self._connected.wait()
        return [s for eid, s in self._state.items() if eid.startswith(f"{domain}.")]

    def all_states(self) -> list[dict]:
        # Sync and non-waiting, mirroring HAClient.all_states (#608).
        return list(self._state.values())

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    async def _dev_log(self, message: str, details: dict) -> None:
        if self._dev_logger:
            await self._dev_logger.log("info", "dev", message, details)

    async def _dispatch(self, entity_id: str) -> None:
        """Fire registered callbacks for an entity. Awaits each callback
        directly so integration tests get deterministic ordering without
        needing to drain ``asyncio.create_task`` futures."""
        new_state = self._state.get(entity_id) or {}
        for cb in list(self._listeners.get(entity_id, [])):
            await cb(entity_id, new_state)
        for cb in list(self._wildcard_listeners):
            await cb(entity_id, new_state)


@dataclass
class SeededEntities:
    """Ergonomic bundle of common entity IDs, seeded into a FakeHomeAssistant.

    Tests that want a typical single-thermostat setup can do::

        seeded = SeededEntities.default(fake_ha)

    and get back a dataclass with ``thermostat``, ``sensor``, ``vent``,
    ``presence`` entity IDs already populated in ``fake_ha`` state.
    """

    thermostat: str
    sensor: str
    vent: str
    presence: str

    @classmethod
    def default(
        cls,
        ha: FakeHomeAssistant,
        *,
        ambient_temp: float = 72.0,
        setpoint: float = 72.0,
        room_temp: float = 72.0,
        vent_state: str = "open",
        hvac_action: str = "idle",
    ) -> SeededEntities:
        thermo = "climate.test_thermostat"
        sensor = "sensor.test_room_temp"
        vent = "cover.test_room_vent"
        presence = "binary_sensor.test_room_presence"
        ha.seed_state(
            thermo,
            "cool",
            {
                "current_temperature": ambient_temp,
                "temperature": setpoint,
                "hvac_action": hvac_action,
            },
        )
        ha.seed_state(sensor, str(room_temp), {"unit_of_measurement": "°F"})
        ha.seed_state(vent, vent_state, {})
        ha.seed_state(presence, "off", {})
        return cls(thermostat=thermo, sensor=sensor, vent=vent, presence=presence)

    __test__ = False  # not a test class — avoid pytest collection
