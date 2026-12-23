# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure helpers of the fan purge / circulation controller (Issue #779)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, time

import pytest

from backend.engine.fan_controller import (
    _RoomView,
    current_fan_mode,
    current_humidity,
    fan_configured,
    fan_modes,
    in_quiet_hours,
    judge_room,
    parse_hhmm,
    resolve_on_mode,
    restore_mode_for,
    thermostat_available,
)
from backend.models import FanRun, Room, ThermostatConfig


def _tc(**kw) -> ThermostatConfig:
    return ThermostatConfig(thermostat_entity_id="climate.t", **kw)


def _state(state: str = "heat", **attrs) -> dict:
    return {"state": state, "attributes": attrs}


def _run(**kw) -> FanRun:
    base = FanRun(
        id="r",
        thermostat_entity_id="climate.t",
        kind="purge",
        started_at=datetime(2026, 12, 23, tzinfo=UTC),
        planned_end_at=datetime(2026, 12, 23, 0, 5, tzinfo=UTC),
        fan_mode_on="on",
    )
    return replace(base, **kw)


class TestFanConfigured:
    def test_off_by_default(self) -> None:
        assert fan_configured(_tc()) is False

    @pytest.mark.parametrize(
        "field", ["fan_purge_heat_min", "fan_purge_cool_min", "fan_circulation_min"]
    )
    def test_any_minutes_field_switches_it_on(self, field: str) -> None:
        assert fan_configured(_tc(**{field: 1})) is True


class TestReadingTheClimateEntity:
    def test_fan_modes(self) -> None:
        assert fan_modes(None) == []
        assert fan_modes({"state": "heat"}) == []
        assert fan_modes({"state": "heat", "attributes": None}) == []
        assert fan_modes(_state(fan_modes="on")) == []
        assert fan_modes(_state(fan_modes=["on", 1, None, "auto"])) == ["on", "auto"]

    def test_current_fan_mode(self) -> None:
        assert current_fan_mode(None) is None
        assert current_fan_mode(_state()) is None
        assert current_fan_mode(_state(fan_mode=1)) is None
        assert current_fan_mode(_state(fan_mode="auto")) == "auto"

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [(None, None), (True, None), ("41.5", 41.5), (42, 42.0), ("humid", None), ([1], None)],
    )
    def test_current_humidity(self, raw, expected) -> None:
        assert current_humidity(_state(current_humidity=raw)) == expected

    def test_current_humidity_without_a_state(self) -> None:
        assert current_humidity(None) is None

    @pytest.mark.parametrize(
        ("state", "available"),
        [
            (None, False),
            ({"attributes": {}}, False),
            (_state("unavailable"), False),
            (_state("unknown"), False),
            (_state("off"), True),
            (_state("cool"), True),
        ],
    )
    def test_thermostat_available(self, state, available) -> None:
        assert thermostat_available(state) is available


class TestResolveOnMode:
    def test_auto_detects_on_in_any_case(self) -> None:
        assert resolve_on_mode(_tc(), _state(fan_modes=["Auto", "On"])) == "On"

    def test_no_on_mode_means_none(self) -> None:
        assert resolve_on_mode(_tc(), _state(fan_modes=["auto", "low"])) is None
        assert resolve_on_mode(_tc(), None) is None

    def test_an_explicit_mode_must_be_reported(self) -> None:
        state = _state(fan_modes=["auto", "low", "high"])
        assert resolve_on_mode(_tc(fan_on_mode="high"), state) == "high"
        assert resolve_on_mode(_tc(fan_on_mode="turbo"), state) is None


class TestRestoreModeFor:
    def test_the_mode_found_before_the_run_wins(self) -> None:
        assert restore_mode_for(_run(fan_mode_before="circulate"), None) == "circulate"

    def test_a_before_mode_equal_to_the_on_mode_is_ignored(self) -> None:
        run = _run(fan_mode_before="on")
        assert restore_mode_for(run, _state(fan_modes=["on", "Auto"])) == "Auto"

    def test_falls_back_to_auto_then_any_other_mode(self) -> None:
        assert restore_mode_for(_run(), _state(fan_modes=["on", "low", "auto"])) == "auto"
        assert restore_mode_for(_run(), _state(fan_modes=["on", "low", "high"])) == "low"

    def test_nothing_known_means_none(self) -> None:
        assert restore_mode_for(_run(), _state(fan_modes=["on"])) is None
        assert restore_mode_for(_run(), None) is None


class TestQuietHours:
    def test_parse_hhmm(self) -> None:
        assert parse_hhmm(None) is None
        assert parse_hhmm("") is None
        assert parse_hhmm("late") is None
        assert parse_hhmm("07:30") == time(7, 30)
        assert parse_hhmm("07:30:45") == time(7, 30)

    @pytest.mark.parametrize(
        ("start", "end"),
        [(None, "07:00"), ("22:00", None), ("nope", "07:00"), ("08:00", "08:00")],
    )
    def test_a_missing_malformed_or_empty_window_is_never_quiet(self, start, end) -> None:
        assert in_quiet_hours(start, end, datetime(2026, 12, 23, 8, 0)) is False

    @pytest.mark.parametrize(
        ("hhmm", "quiet"),
        [("12:59", False), ("13:00", True), ("14:30", True), ("15:00", False)],
    )
    def test_a_daytime_window_is_start_inclusive_end_exclusive(self, hhmm, quiet) -> None:
        h, m = map(int, hhmm.split(":"))
        assert in_quiet_hours("13:00", "15:00", datetime(2026, 12, 23, h, m)) is quiet

    @pytest.mark.parametrize(
        ("hhmm", "quiet"),
        [("21:59", False), ("22:00", True), ("23:45", True), ("03:00", True), ("07:00", False)],
    )
    def test_an_overnight_window_wraps_midnight(self, hhmm, quiet) -> None:
        h, m = map(int, hhmm.split(":"))
        assert in_quiet_hours("22:00", "07:00", datetime(2026, 12, 23, h, m)) is quiet

    def test_an_aware_local_time_is_read_as_wall_clock(self) -> None:
        assert in_quiet_hours("22:00", "07:00", datetime(2026, 12, 23, 23, 0, tzinfo=UTC))


def _view(temp: float | None, push: int, *, target: float | None = None, band: float = 0.5):
    room = Room(id="r1", name="Office", thermostat_entity_id="climate.t")
    return _RoomView(room=room, vents=[], temp=temp, target=target, band=band, push=push)


class TestJudgeRoom:
    def test_no_reading_or_no_push_is_never_at_a_limit(self) -> None:
        for view in (_view(None, 1, target=70), _view(75, 0, target=70)):
            view.soft = view.hard = True
            judge_room(view, _tc())
            assert (view.soft, view.hard, view.past_by) == (False, False, 0.0)

    @pytest.mark.parametrize(
        ("temp", "soft", "hard", "why"),
        [
            (69.9, False, False, ""),
            (70.0, True, False, "at its target 70.0°F"),
            (70.4, True, False, "at its target 70.0°F"),
            (70.5, True, True, "at its comfort-band edge 70.5°F"),
        ],
    )
    def test_a_warming_push_on_a_room_with_a_target(self, temp, soft, hard, why) -> None:
        view = _view(temp, 1, target=70.0)
        judge_room(view, _tc())
        assert (view.soft, view.hard, view.why) == (soft, hard, why)
        assert view.past_by == pytest.approx(temp - 70.0)

    @pytest.mark.parametrize(
        ("temp", "soft", "hard"),
        [(72.1, False, False), (72.0, True, False), (71.6, True, False), (71.5, True, True)],
    )
    def test_a_cooling_push_on_a_room_with_a_target(self, temp, soft, hard) -> None:
        view = _view(temp, -1, target=72.0)
        judge_room(view, _tc())
        assert (view.soft, view.hard) == (soft, hard)
        assert view.past_by == pytest.approx(72.0 - temp)

    @pytest.mark.parametrize(
        ("temp", "push", "hard", "why"),
        [
            (84.4, 1, False, ""),
            (84.5, 1, True, "at the safety envelope 84.5°F"),
            (60.6, -1, False, ""),
            (60.5, -1, True, "at the safety envelope 60.5°F"),
        ],
    )
    def test_a_room_with_no_target_is_judged_against_the_envelope(
        self, temp, push, hard, why
    ) -> None:
        view = _view(temp, push)
        judge_room(view, _tc(min_setpoint=60.0, max_setpoint=85.0))
        assert (view.soft, view.hard, view.why) == (hard, hard, why)
