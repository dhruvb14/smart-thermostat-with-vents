# SPDX-License-Identifier: AGPL-3.0-or-later
"""The "is this a temperature sensor?" rule (Issue #782)."""

from __future__ import annotations

import pytest

from backend.sensor_kind import NotTemperature, not_temperature


def _state(**attrs: object) -> dict:
    return {"entity_id": "sensor.x", "state": "1", "attributes": attrs}


class TestNotTemperature:
    @pytest.mark.parametrize(
        "attrs",
        [
            {"device_class": "temperature", "unit_of_measurement": "°F"},
            {"device_class": "temperature", "unit_of_measurement": "°C"},
            {"unit_of_measurement": "°F"},  # a template sensor with no class
            {"device_class": "temperature"},  # no unit
            {},  # unitless template sensor: allowed, per the issue
            {"device_class": "", "unit_of_measurement": ""},  # empty = unset
            {"device_class": None, "unit_of_measurement": None},
        ],
    )
    def test_temperature_sensors_pass(self, attrs: dict) -> None:
        assert not_temperature(_state(**attrs)) is None

    @pytest.mark.parametrize(
        ("attrs", "expected"),
        [
            # The issue's repro: a multi-sensor's humidity sibling.
            (
                {"device_class": "humidity", "unit_of_measurement": "%"},
                NotTemperature("humidity", "%"),
            ),
            (
                {"device_class": "battery", "unit_of_measurement": "%"},
                NotTemperature("battery", "%"),
            ),
            ({"unit_of_measurement": "W"}, NotTemperature(None, "W")),
            ({"unit_of_measurement": "lx"}, NotTemperature(None, "lx")),
            # Kelvin is refused, not converted (see sensor_kind's docstring).
            (
                {"device_class": "temperature", "unit_of_measurement": "K"},
                NotTemperature("temperature", "K"),
            ),
            # A class alone is enough, even with no unit.
            ({"device_class": "illuminance"}, NotTemperature("illuminance", None)),
        ],
    )
    def test_other_sensors_are_flagged(self, attrs: dict, expected: NotTemperature) -> None:
        assert not_temperature(_state(**attrs)) == expected

    @pytest.mark.parametrize(
        "state",
        [None, "72", {"state": "72"}, {"state": "72", "attributes": None}, {"attributes": "x"}],
    )
    def test_unknown_or_malformed_state_is_not_judged(self, state: object) -> None:
        assert not_temperature(state) is None

    def test_non_string_attributes_count_as_unset(self) -> None:
        assert not_temperature(_state(device_class=3, unit_of_measurement=["%"])) is None


class TestDescribe:
    @pytest.mark.parametrize(
        ("wrong", "text"),
        [
            (NotTemperature("humidity", "%"), "measures humidity in %"),
            (
                NotTemperature("volatile_organic_compounds", None),
                "measures volatile organic compounds",
            ),
            (NotTemperature(None, "W"), "reports in W, not °F or °C"),
            (NotTemperature("temperature", "K"), "reports in K, not °F or °C"),
        ],
    )
    def test_describe(self, wrong: NotTemperature, text: str) -> None:
        assert wrong.describe() == text
