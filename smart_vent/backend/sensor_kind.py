# SPDX-License-Identifier: AGPL-3.0-or-later
"""Is a Home Assistant sensor a temperature sensor? (Issue #782)

A room's temperature-sensor list used to accept any ``sensor.*`` entity, and
the engine averaged every numeric reading on it as °F: a humidity sensor at
44 % pulled a 72 °F room down to 58 °F. One rule, defined here, decides which
entities may feed a room's temperature, and three places apply it:

* the write boundary (``POST /api/rooms/{id}/sensors``) refuses them;
* the Rooms page picker (``GET /api/ha/entities?temperature_sensor=true``)
  does not offer them;
* the engine skips them at read time, for a row added before the guard or a
  sensor whose unit changes later, and ``/api/sensor-health`` reports them.

The rule: an entity is **not** a temperature sensor when its ``device_class``
is set to something other than ``temperature``, or its
``unit_of_measurement`` is set to something other than ``°F`` / ``°C``. An
entity with neither set stays allowed, since some template sensors carry no
unit. Kelvin is refused rather than converted: Home Assistant already converts
``device_class: temperature`` sensors to the system unit, so a ``K`` reading
only comes from a sensor HA does not treat as a temperature, and the °F
contract keeps conversion in one place (``units.py``) instead of adding an
ingest-only third unit.

An entity Plenum cannot see (not in the state cache, or a state without a
usable attributes dict) is not judged: it is not refused and not skipped, so
an add while HA is still connecting keeps working, and the staleness guard
(#211) is what covers a sensor with no reading.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

TEMPERATURE_DEVICE_CLASS = "temperature"
TEMPERATURE_UNITS = frozenset({"°F", "°C"})


@dataclass(frozen=True)
class NotTemperature:
    """What a non-temperature sensor measures, as HA describes it."""

    device_class: str | None
    unit: str | None

    def describe(self) -> str:
        """A phrase that completes "it …", e.g. ``measures humidity in %``."""
        if self.device_class is not None and self.device_class != TEMPERATURE_DEVICE_CLASS:
            what = self.device_class.replace("_", " ")
            return f"measures {what} in {self.unit}" if self.unit else f"measures {what}"
        return f"reports in {self.unit}, not °F or °C"


def _attr(attrs: dict, key: str) -> str | None:
    value = attrs.get(key)
    return value if isinstance(value, str) and value else None


def not_temperature(state: Any) -> NotTemperature | None:
    """Return why *state* is not a temperature sensor, or ``None`` if it may be one.

    *state* is a Home Assistant state object (``{"state": …, "attributes":
    {…}}``) as the HA client caches it. Anything else is not judged.
    """
    if not isinstance(state, dict):
        return None
    attrs = state.get("attributes")
    if not isinstance(attrs, dict):
        return None
    device_class = _attr(attrs, "device_class")
    unit = _attr(attrs, "unit_of_measurement")
    wrong_class = device_class is not None and device_class != TEMPERATURE_DEVICE_CLASS
    wrong_unit = unit is not None and unit not in TEMPERATURE_UNITS
    if not (wrong_class or wrong_unit):
        return None
    return NotTemperature(device_class=device_class, unit=unit)
