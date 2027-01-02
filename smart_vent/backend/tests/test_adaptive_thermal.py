# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shared adaptive-vent data shapes (Issue #808)."""

from __future__ import annotations

from datetime import UTC, datetime

from backend.adaptive import constants
from backend.adaptive.thermal import (
    ZERO,
    CycleType,
    Fitted,
    RoomThermalModel,
    SamplePhase,
    ThermalSample,
)


class TestCycleType:
    def test_from_hvac_mode(self) -> None:
        assert CycleType.from_hvac_mode("heat") is CycleType.HEAT
        assert CycleType.from_hvac_mode("cool") is CycleType.COOL
        assert CycleType.from_hvac_mode("heat_cool") is None
        assert CycleType.from_hvac_mode("off") is None

    def test_sign_points_toward_target(self) -> None:
        assert CycleType.HEAT.sign == 1
        assert CycleType.COOL.sign == -1


class TestFitted:
    def test_median_without_a_fit(self) -> None:
        assert Fitted(median=0.2).value(10.0) == 0.2

    def test_median_when_the_outside_gap_is_unknown(self) -> None:
        assert Fitted(median=0.2, slope=0.01, intercept=0.1).value(None) == 0.2

    def test_linear_fit_when_accepted(self) -> None:
        assert Fitted(median=0.2, slope=0.01, intercept=0.1).value(-20.0) == 0.1 - 0.2

    def test_a_half_fit_falls_back_to_the_median(self) -> None:
        assert Fitted(median=0.3, slope=0.01, intercept=None).value(5.0) == 0.3

    def test_dict_round_trip(self) -> None:
        f = Fitted(median=0.2, slope=0.01, intercept=0.1, points=12)
        assert Fitted.from_dict(f.to_dict()) == f
        bare = Fitted.from_dict({"median": 1})
        assert bare == Fitted(median=1.0, slope=None, intercept=None, points=0)


class TestRoomThermalModel:
    def _model(self) -> RoomThermalModel:
        return RoomThermalModel(
            room_id="r1",
            cycle_type=CycleType.COOL,
            delay_min=6.0,
            open_rate={
                0: Fitted(median=0.21),
                1: Fitted(median=0.18),
                2: Fitted(median=0.14, slope=-0.002, intercept=0.15, points=20),
            },
            carry_over=Fitted(median=0.6),
            leak=Fitted(median=0.06, slope=-0.001, intercept=0.04, points=9),
            idle_drift=Fitted(median=-1.1, slope=0.041, intercept=0.0, points=40),
            idle_longest_quiet_min=95.5,
            cycles_used=14,
            days_used=9.5,
            ready=True,
        )

    def test_json_round_trip_keeps_everything_but_fitted_at(self) -> None:
        m = self._model()
        at = datetime(2027, 1, 2, tzinfo=UTC)
        back = RoomThermalModel.from_json("r1", CycleType.COOL, m.to_json(), at)
        assert back == RoomThermalModel(**{**m.__dict__, "fitted_at": at})

    def test_from_json_fills_missing_parts_with_zero(self) -> None:
        back = RoomThermalModel.from_json("r1", CycleType.HEAT, "{}")
        assert back == RoomThermalModel.learning("r1", CycleType.HEAT)
        assert back.open_rate == {0: ZERO, 1: ZERO, 2: ZERO}
        assert back.ready is False
        assert back.idle_longest_quiet_min is None

    def test_open_rate_buckets_clamp_to_zero_and_two_or_more(self) -> None:
        m = self._model()
        assert m.open_rate_for(0, None) == 0.21
        assert m.open_rate_for(1, None) == 0.18
        assert m.open_rate_for(5, None) == 0.14
        assert m.open_rate_for(-1, None) == 0.21
        # The 2+ bucket has an accepted fit, so the outside gap matters there.
        assert m.open_rate_for(3, 10.0) == 0.15 - 0.02

    def test_learning_placeholder(self) -> None:
        m = RoomThermalModel.learning("r9", CycleType.COOL)
        assert (m.room_id, m.cycle_type, m.ready, m.cycles_used) == ("r9", CycleType.COOL, False, 0)


def test_sample_corrected_temp_adds_the_offset() -> None:
    s = ThermalSample(
        room_id="r1",
        thermostat_entity_id="climate.t",
        ts=datetime(2027, 1, 2, tzinfo=UTC),
        raw_temp=68.0,
        temp_offset=-1.5,
        outside_temp=None,
        vent_open=False,
        hvac_mode="heat",
        phase=SamplePhase.IDLE,
    )
    assert s.corrected_temp == 66.5
    assert s.cycle_id is None


def test_constants_match_the_design() -> None:
    # Issue #808 states these numbers to the user; changing one is a design change.
    assert constants.EARLY_CLOSE_CAP_F == 3.0
    assert constants.END_CHECK_SHORT_F == 0.5
    assert (constants.LEARN_MIN_DAYS, constants.LEARN_MIN_CYCLES) == (7, 10)
    assert constants.LIVE_RATE_CLAMP == (0.5, 2.0)
    assert constants.OTHER_VENT_BUCKETS == (0, 1, 2)
