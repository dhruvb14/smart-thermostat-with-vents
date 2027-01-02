# SPDX-License-Identifier: AGPL-3.0-or-later
"""State tables for the adaptive-vent predictor (Issue #808).

Every decision is checked in BOTH directions. ``_temp(d, ct)`` builds the
corrected temperature that sits ``d`` °F short of ``TARGET`` for cycle type
``ct`` (below target when heating, above when cooling), so one table row
holds for heat and cool alike. Boundary values are exact binary fractions
(0.5, 0.25, 0.125 …) so "exactly at the threshold" really is exact.
"""

from __future__ import annotations

from typing import Any

import pytest

from backend.adaptive import constants, predictor
from backend.adaptive.thermal import ZERO, CycleType, Fitted, RoomThermalModel

TARGET = 68.0
BOTH = pytest.mark.parametrize("ct", [CycleType.HEAT, CycleType.COOL], ids=["heat", "cool"])


def _temp(distance: float, ct: CycleType) -> float:
    """Corrected temp ``distance`` °F short of TARGET (negative = past it)."""
    return TARGET - ct.sign * distance


def _model(
    ct: CycleType = CycleType.HEAT,
    *,
    open_rate: float | Fitted = 0.25,
    carry: float | Fitted = 0.0,
    leak: float | Fitted = 0.0,
    idle: float | Fitted = 0.0,
    delay: float = 0.0,
) -> RoomThermalModel:
    def f(v: float | Fitted) -> Fitted:
        return v if isinstance(v, Fitted) else Fitted(median=v)

    rate = f(open_rate)
    return RoomThermalModel(
        room_id="back-bedroom",
        cycle_type=ct,
        delay_min=delay,
        open_rate={0: rate, 1: Fitted(median=0.125), 2: Fitted(median=0.0625)},
        carry_over=f(carry),
        leak=f(leak),
        idle_drift=f(idle),
    )


def test_constants_the_tables_assume() -> None:
    # The boundary rows below are written against these values.
    assert constants.EARLY_CLOSE_CAP_F == 3.0
    assert constants.END_CHECK_SHORT_F == 0.5
    assert constants.LIVE_RATE_MIN_MINUTES == 4.0
    assert constants.LIVE_RATE_CLAMP == (0.5, 2.0)
    assert constants.LIVE_RATE_UNLEARNED_FLOOR == 0.02
    assert constants.BRING_BACK_MIN_FRACTION == 0.5
    assert constants.CARRY_OVER_WINDOW_MIN == 7.0


class TestDistanceToTarget:
    @pytest.mark.parametrize(
        ("ct", "temp", "expected"),
        [
            (CycleType.HEAT, 66.0, 2.0),  # short
            (CycleType.HEAT, 68.0, 0.0),  # at
            (CycleType.HEAT, 69.5, -1.5),  # past (overheated)
            (CycleType.COOL, 70.0, 2.0),  # short
            (CycleType.COOL, 68.0, 0.0),  # at
            (CycleType.COOL, 66.5, -1.5),  # past (overcooled)
        ],
    )
    def test_table(self, ct: CycleType, temp: float, expected: float) -> None:
        assert predictor.distance_to_target(temp, TARGET, ct) == expected


class TestLiveRate:
    @pytest.mark.parametrize(
        ("observed", "minutes_open", "expected"),
        [
            (None, 0.0, 0.25),  # nothing observed yet
            (None, 10.0, 0.25),  # observed unknown even after 4 min
            (0.4, 3.75, 0.25),  # just before 4 min: learned rate
            (0.4, 4.0, 0.4),  # exactly 4 min: observed, inside the clamp
            (0.3, 12.0, 0.3),  # inside the clamp
            (0.125, 4.0, 0.125),  # exactly the lower clamp (0.5x)
            (0.0625, 4.0, 0.125),  # below: clamped up
            (-0.5, 4.0, 0.125),  # moving away: clamped up to 0.5x
            (0.5, 4.0, 0.5),  # exactly the upper clamp (2x)
            (1.0, 4.0, 0.5),  # above: clamped down
        ],
    )
    def test_positive_model_rate(
        self, observed: float | None, minutes_open: float, expected: float
    ) -> None:
        model = _model(open_rate=0.25)
        got = predictor.live_rate(
            model,
            other_open_vents=0,
            outside_gap=None,
            observed_rate=observed,
            minutes_open=minutes_open,
        )
        assert got == expected

    @pytest.mark.parametrize(
        ("model_rate", "observed", "minutes_open", "expected"),
        [
            # Issue #836: no positive learned rate means "not learned yet",
            # never a rate of 0 and never an unclamped near-zero observation.
            (0.0, None, 10.0, None),  # nothing observed: unknown
            (0.0, 0.2, 3.9, None),  # observed, but open under 4 min: unknown
            (0.0, 0.2, 4.0, 0.2),  # 4 min of samples: the observed rate as is
            (0.0, 0.019, 10.0, None),  # below the floor: unknown, not "hours"
            (0.0, 0.02, 10.0, 0.02),  # exactly the floor counts
            (0.0, -0.2, 10.0, None),  # moving away: unknown
            (-0.1, 0.3, 10.0, 0.3),  # a negative learned rate is the same
            (-0.1, None, 0.0, None),
        ],
    )
    def test_non_positive_model_rate_is_not_learned_yet(
        self,
        model_rate: float,
        observed: float | None,
        minutes_open: float,
        expected: float | None,
    ) -> None:
        # Backed by real points, as on the upstairs room that showed a learned 0.
        model = _model(open_rate=Fitted(median=model_rate, points=3))
        got = predictor.live_rate(
            model,
            other_open_vents=0,
            outside_gap=None,
            observed_rate=observed,
            minutes_open=minutes_open,
        )
        assert got == expected

    def test_no_model_is_not_learned_yet(self) -> None:
        kwargs: dict[str, Any] = {"other_open_vents": 0, "outside_gap": None}
        assert predictor.live_rate(None, **kwargs, observed_rate=None, minutes_open=10.0) is None
        assert predictor.live_rate(None, **kwargs, observed_rate=0.25, minutes_open=4.0) == 0.25

    def test_a_fit_that_goes_non_positive_at_this_gap_is_not_learned_yet(self) -> None:
        # Median 0.1, but the outside-gap line reaches 0 at gap -10: judged on
        # the rate at the gap now, not on the median.
        rate = Fitted(median=0.1, slope=0.01, intercept=0.1, points=20)
        model = _model(open_rate=rate)
        kwargs: dict[str, Any] = {
            "other_open_vents": 0,
            "observed_rate": 0.01,
            "minutes_open": 10.0,
        }
        assert predictor.live_rate(model, outside_gap=-10.0, **kwargs) is None
        # At gap 0 the learned 0.1 clamps the same observation up to 0.05.
        assert predictor.live_rate(model, outside_gap=0.0, **kwargs) == pytest.approx(0.05)

    @pytest.mark.parametrize(
        ("others", "expected"),
        [(-1, 0.25), (0, 0.25), (1, 0.125), (2, 0.0625), (5, 0.0625)],
    )
    def test_uses_the_bucket_for_other_open_vents(self, others: int, expected: float) -> None:
        got = predictor.live_rate(
            _model(open_rate=0.25),
            other_open_vents=others,
            outside_gap=None,
            observed_rate=None,
            minutes_open=0.0,
        )
        assert got == expected

    def test_clamp_follows_the_outside_gap_fit(self) -> None:
        # Fit 0.125 + 0.0125 * gap → 0.25 at gap 10; the clamp is 0.125–0.5.
        rate = Fitted(median=9.0, slope=0.0125, intercept=0.125, points=20)
        model = _model(open_rate=rate)
        assert (
            predictor.live_rate(
                model, other_open_vents=0, outside_gap=10.0, observed_rate=None, minutes_open=0.0
            )
            == 0.25
        )
        assert (
            predictor.live_rate(
                model, other_open_vents=0, outside_gap=10.0, observed_rate=9.0, minutes_open=5.0
            )
            == 0.5
        )
        # No outside reading → the median is the model rate.
        assert (
            predictor.live_rate(
                model, other_open_vents=0, outside_gap=None, observed_rate=None, minutes_open=0.0
            )
            == 9.0
        )


class TestMinutesToTarget:
    @pytest.mark.parametrize(
        ("distance", "rate", "expected"),
        [
            (2.0, 0.25, 8.0),
            (0.5, 0.125, 4.0),
            (0.0, 0.25, 0.0),  # at target
            (-1.0, 0.25, 0.0),  # past target
            (0.0, 0.0, 0.0),  # at target, rate irrelevant
            (-1.0, -0.5, 0.0),
            (2.0, 0.0, None),  # never arrives
            (2.0, -0.1, None),  # moving away
        ],
    )
    def test_table(self, distance: float, rate: float, expected: float | None) -> None:
        assert predictor.minutes_to_target(distance, rate) == expected


class TestEarlyCloseMargin:
    @pytest.mark.parametrize(
        ("carry", "leak", "others", "fan", "expected"),
        [
            (0.0, 0.0, 10.0, 5.0, 0.0),  # a room that seals well: closes at target
            (0.5, 0.0, 10.0, 5.0, 0.5),  # carry-over only
            (0.5, 0.125, 8.0, 0.0, 1.5),  # carry + leak x others
            (0.5, 0.125, 8.0, 4.0, 2.0),  # + post-cycle fan minutes
            (0.5, 0.125, None, 4.0, 1.0),  # unknown others → 0, fan still counts
            (0.5, 0.125, None, 0.0, 0.5),
            (1.0, 0.125, 16.0, 0.0, 3.0),  # exactly the cap
            (1.0, 0.125, 24.0, 0.0, 3.0),  # above the cap → capped
            (5.0, 0.0, 0.0, 0.0, 3.0),  # carry alone above the cap
            (-0.5, 0.125, 8.0, 0.0, 1.0),  # negative carry → 0
            (0.5, -0.125, 8.0, 4.0, 0.5),  # negative leak → 0
            (-0.5, -0.125, 8.0, 4.0, 0.0),  # both negative → 0, never negative
            (0.0, 0.125, 0.0, -8.0, 0.0),  # nonsense negative minutes → floored at 0
        ],
    )
    def test_table(
        self, carry: float, leak: float, others: float | None, fan: float, expected: float
    ) -> None:
        got = predictor.early_close_margin(
            _model(carry=carry, leak=leak),
            others_remaining_min=others,
            post_cycle_fan_min=fan,
            outside_gap=None,
        )
        assert got == expected

    def test_uses_the_outside_gap_fit_and_median_without_it(self) -> None:
        carry = Fitted(median=0.25, slope=0.0, intercept=1.0, points=20)
        leak = Fitted(median=0.0, slope=-0.00625, intercept=0.0, points=20)
        model = _model(carry=carry, leak=leak)
        # gap -20 (colder outside): leak 0.125/min x 8 min = 1.0, carry 1.0.
        assert (
            predictor.early_close_margin(
                model, others_remaining_min=8.0, post_cycle_fan_min=0.0, outside_gap=-20.0
            )
            == 2.0
        )
        # No outside reading: medians (0.25 carry, no leak), design step 6.
        assert (
            predictor.early_close_margin(
                model, others_remaining_min=8.0, post_cycle_fan_min=0.0, outside_gap=None
            )
            == 0.25
        )

    def test_the_result_is_always_within_zero_and_the_cap(self) -> None:
        for carry in (-2.0, 0.0, 1.0, 10.0):
            for leak in (-1.0, 0.0, 0.1, 1.0):
                for others in (None, 0.0, 5.0, 60.0):
                    m = predictor.early_close_margin(
                        _model(carry=carry, leak=leak),
                        others_remaining_min=others,
                        post_cycle_fan_min=3.0,
                        outside_gap=None,
                    )
                    assert 0.0 <= m <= constants.EARLY_CLOSE_CAP_F


class TestShouldCloseEarly:
    @BOTH
    @pytest.mark.parametrize(
        ("distance", "margin", "expected"),
        [
            (2.5, 2.0, False),  # still further than the margin
            (2.0, 2.0, True),  # exactly the margin
            (1.5, 2.0, True),
            (3.0, 3.0, True),  # exactly the cap
            (3.0625, 3.0, False),  # just beyond the cap
            (0.0, 0.0, True),  # no margin: closes at target, as today
            (0.0625, 0.0, False),
            (-0.5, 0.0, True),  # past target
        ],
    )
    def test_table(self, ct: CycleType, distance: float, margin: float, expected: bool) -> None:
        got = predictor.should_close_early(
            corrected_temp=_temp(distance, ct), target=TARGET, cycle_type=ct, margin=margin
        )
        assert got is expected

    def test_scenario_one_cooling_closes_well_above_target(self) -> None:
        # Cooling, target 68: a 2.375°F margin closes at 70.375 but not at 70.5.
        ct = CycleType.COOL
        assert (
            predictor.should_close_early(
                corrected_temp=70.375, target=68.0, cycle_type=ct, margin=2.375
            )
            is True
        )
        assert (
            predictor.should_close_early(
                corrected_temp=70.5, target=68.0, cycle_type=ct, margin=2.375
            )
            is False
        )
        # The same temperature in a heating cycle is already past target.
        assert predictor.should_close_early(
            corrected_temp=70.5, target=68.0, cycle_type=CycleType.HEAT, margin=0.0
        )


class TestExpectedFinish:
    @BOTH
    @pytest.mark.parametrize(
        ("carry", "leak", "since_close", "blower_left", "toward"),
        [
            (0.0, 0.0, 0.0, 10.0, 0.0),
            (0.875, 0.0, 0.0, 0.0, 0.875),  # full carry-over at close
            (0.875, 0.0, 3.5, 0.0, 0.4375),  # half-way through the window
            (0.875, 0.0, 7.0, 0.0, 0.0),  # exactly the window end
            (0.875, 0.0, 20.0, 0.0, 0.0),  # after the window
            (0.875, 0.0, -1.0, 0.0, 0.875),  # a clock step back never adds more
            (0.0, 0.125, 0.0, 8.0, 1.0),  # leak over the blower minutes
            (0.875, 0.125, 3.5, 8.0, 1.4375),
            (0.875, 0.125, 3.5, -4.0, 0.4375),  # negative blower minutes → 0
            (-0.875, 0.125, 0.0, 8.0, 1.0),  # negative carry → 0
            (0.875, -0.125, 0.0, 8.0, 0.875),  # negative leak → 0
        ],
    )
    def test_table(
        self,
        ct: CycleType,
        carry: float,
        leak: float,
        since_close: float,
        blower_left: float,
        toward: float,
    ) -> None:
        start = _temp(2.0, ct)
        got = predictor.expected_finish(
            _model(ct, carry=carry, leak=leak),
            corrected_temp=start,
            cycle_type=ct,
            minutes_since_close=since_close,
            blower_min_left=blower_left,
            outside_gap=None,
        )
        assert got == start + ct.sign * toward

    def test_uses_the_outside_gap(self) -> None:
        leak = Fitted(median=0.0, slope=0.0125, intercept=0.0, points=20)
        model = _model(CycleType.HEAT, leak=leak)
        kw: dict[str, Any] = {
            "corrected_temp": 66.0,
            "cycle_type": CycleType.HEAT,
            "minutes_since_close": 10.0,
            "blower_min_left": 8.0,
        }
        assert predictor.expected_finish(model, outside_gap=10.0, **kw) == 67.0
        assert predictor.expected_finish(model, outside_gap=None, **kw) == 66.0


class TestEndCheckShort:
    @BOTH
    @pytest.mark.parametrize(
        ("distance", "carry", "leak", "since_close", "blower_left", "expected"),
        [
            (0.5, 0.0, 0.0, 10.0, 0.0, False),  # exactly 0.5 short: noise, keep closed
            (0.5625, 0.0, 0.0, 10.0, 0.0, True),  # just more than 0.5 short: reopen
            (1.5, 0.0, 0.0, 10.0, 0.0, True),  # scenario 4: 69.5 cooling to 68
            (1.5, 0.875, 0.0, 0.0, 0.0, True),  # carry leaves it 0.625 short
            (1.375, 0.875, 0.0, 0.0, 0.0, False),  # carry leaves it exactly 0.5 short
            (1.5, 0.875, 0.125, 0.0, 1.0, False),  # + leak lands it 0.5 short
            (1.5, 0.875, 0.0, 3.5, 0.0, True),  # carry half spent: 1.0625 short
            (2.0, 0.875, 0.125, 0.0, 8.0, False),  # expected past target: never reopen
            (0.0, 0.0, 0.0, 10.0, 0.0, False),  # at target
            (-1.0, 0.0, 0.0, 10.0, 0.0, False),  # already past target
            (1.0, -0.875, -0.125, 0.0, 8.0, True),  # negative learned values ignored
        ],
    )
    def test_table(
        self,
        ct: CycleType,
        distance: float,
        carry: float,
        leak: float,
        since_close: float,
        blower_left: float,
        expected: bool,
    ) -> None:
        got = predictor.end_check_short(
            _model(ct, carry=carry, leak=leak),
            corrected_temp=_temp(distance, ct),
            target=TARGET,
            cycle_type=ct,
            minutes_since_close=since_close,
            blower_min_left=blower_left,
            outside_gap=None,
        )
        assert got is expected


class TestPredictReachesTargetAlone:
    @pytest.mark.parametrize(
        ("ct", "distance", "idle", "leak", "run_min", "blower_min", "expected"),
        [
            # Scenario 2: winter, cooling, 0.5 above target, drifting down.
            (CycleType.COOL, 0.5, -1.0, 0.0, 30.0, 0.0, True),  # exactly covers it
            (CycleType.COOL, 0.5, -1.0, 0.0, 29.0, 0.0, False),  # a minute short
            (CycleType.COOL, 0.5, -0.5, 0.0, 30.0, 0.0, False),  # too slow alone
            (CycleType.COOL, 0.5, -0.5, 0.0125, 30.0, 20.0, True),  # leak makes up the rest
            # Scenario 3: summer, cooling, drifting UP (away): rides along.
            (CycleType.COOL, 0.5, 1.0, 0.0, 30.0, 0.0, False),
            (CycleType.COOL, 0.5, 1.0, 0.05, 30.0, 20.0, True),  # 1.0 leak - 0.5 drift
            # Heating mirror images.
            (CycleType.HEAT, 0.5, 1.0, 0.0, 30.0, 0.0, True),
            (CycleType.HEAT, 0.5, 1.0, 0.0, 29.0, 0.0, False),
            (CycleType.HEAT, 0.5, -1.0, 0.0, 30.0, 0.0, False),  # cooling off: away
            (CycleType.HEAT, 0.5, -0.5, 0.05, 30.0, 20.0, True),
            # At or past target: nothing to cover.
            (CycleType.HEAT, 0.0, -5.0, 0.0, 30.0, 0.0, True),
            (CycleType.COOL, -0.5, 5.0, 0.0, 30.0, 0.0, True),
            # Zero and negative learned values.
            (CycleType.HEAT, 0.25, 0.0, 0.0, 30.0, 30.0, False),
            (CycleType.COOL, 0.25, 0.0, -0.1, 30.0, 30.0, False),  # negative leak → 0
            (CycleType.COOL, 0.25, -1.0, -0.1, 30.0, 30.0, True),  # drift alone covers it
            # Negative minutes are treated as 0.
            (CycleType.HEAT, 0.25, 1.0, 0.0125, -30.0, -20.0, False),
        ],
    )
    def test_table(
        self,
        ct: CycleType,
        distance: float,
        idle: float,
        leak: float,
        run_min: float,
        blower_min: float,
        expected: bool,
    ) -> None:
        got = predictor.predict_reaches_target_alone(
            _model(ct, idle=idle, leak=leak),
            corrected_temp=_temp(distance, ct),
            target=TARGET,
            cycle_type=ct,
            run_min=run_min,
            blower_min=blower_min,
            outside_gap=None,
        )
        assert got is expected

    def test_idle_drift_follows_the_gap_and_falls_back_to_the_median(self) -> None:
        # -0.05 °F/h per °F of gap: at a -20 gap the room drifts down 1 °F/h.
        idle = Fitted(median=0.5, slope=0.05, intercept=0.0, points=30)
        model = _model(CycleType.COOL, idle=idle)
        kw: dict[str, Any] = {
            "corrected_temp": 68.5,
            "target": 68.0,
            "cycle_type": CycleType.COOL,
            "run_min": 30.0,
            "blower_min": 0.0,
        }
        assert predictor.predict_reaches_target_alone(model, outside_gap=-20.0, **kw) is True
        # No outside reading: the median (+0.5 °F/h, warming) never gets there.
        assert predictor.predict_reaches_target_alone(model, outside_gap=None, **kw) is False


class TestShouldBringBack:
    @pytest.mark.parametrize(
        ("delay", "predicted", "observed", "since_start", "expected"),
        [
            (6.0, 0.25, -0.5, 5.75, False),  # before the delay: never
            (6.0, 0.25, -0.5, 6.0, True),  # exactly the delay: judged
            (6.0, 0.25, 0.125, 6.0, False),  # exactly half as fast: stays out
            (6.0, 0.25, 0.0625, 6.0, True),  # less than half
            (6.0, 0.25, 0.25, 30.0, False),  # as predicted
            (6.0, 0.25, 0.0, 30.0, True),  # not moving
            (6.0, 0.25, -0.1, 30.0, True),  # moving away
            (0.0, 0.25, 0.0, 0.0, True),  # zero delay: judged from the start
            (6.0, 0.0, 0.0, 10.0, True),  # no predicted motion and none observed
            (6.0, 0.0, -0.1, 10.0, True),
            (6.0, -0.25, -0.1, 10.0, True),
            (6.0, 0.0, 0.05, 10.0, False),  # no prediction but moving toward target
            (6.0, -0.25, 0.05, 10.0, False),
            (6.0, 0.0, -0.1, 5.0, False),  # still before the delay
        ],
    )
    def test_table(
        self, delay: float, predicted: float, observed: float, since_start: float, expected: bool
    ) -> None:
        got = predictor.should_bring_back(
            _model(delay=delay),
            predicted_rate=predicted,
            observed_rate=observed,
            minutes_since_start=since_start,
        )
        assert got is expected


class TestOthersRemaining:
    @pytest.mark.parametrize(
        ("rooms", "expected"),
        [
            ([], 0.0),  # nobody else: no blower time from others
            ([(2.0, 0.25)], 8.0),
            ([(2.0, 0.25), (0.5, 0.125), (1.0, 0.5)], 8.0),  # the slowest
            ([(0.5, 0.125), (3.0, 0.25)], 12.0),
            ([(0.0, 0.25), (-1.0, 0.25)], 0.0),  # all at or past target
            ([(2.0, 0.25), (1.0, None)], None),  # unknown rate → unknown
            ([(1.0, None), (2.0, 0.25)], None),
            ([(2.0, 0.25), (1.0, 0.0)], None),  # never arrives → unknown
            ([(2.0, 0.25), (1.0, -0.1)], None),
            ([(0.0, None), (2.0, 0.25)], 8.0),  # at target needs 0 min, rate irrelevant
            ([(-1.0, None)], 0.0),
        ],
    )
    def test_table(self, rooms: list[tuple[float, float | None]], expected: float | None) -> None:
        assert predictor.others_remaining(rooms) == expected


def test_scenario_one_end_to_end() -> None:
    """Cooling back bedroom, target 68: the other room needs 9 more minutes.

    Carry 0.625 + leak 0.1875 x 9 = 2.3125°F (the design's ~2.4°F, in exact
    binary fractions so the boundary is exact), so the vent closes at
    70.3125°F, inside the 3°F cap. Right after closing the room is expected to
    finish exactly on target, so the end-of-cycle check does not reopen it.
    """
    ct = CycleType.COOL
    model = _model(ct, carry=0.625, leak=0.1875)
    others = predictor.others_remaining([(2.25, 0.25)])
    assert others == 9.0
    margin = predictor.early_close_margin(
        model, others_remaining_min=others, post_cycle_fan_min=0.0, outside_gap=None
    )
    assert margin == 2.3125
    assert predictor.should_close_early(
        corrected_temp=70.3125, target=68.0, cycle_type=ct, margin=margin
    )
    assert not predictor.should_close_early(
        corrected_temp=70.375, target=68.0, cycle_type=ct, margin=margin
    )
    finish = predictor.expected_finish(
        model,
        corrected_temp=70.3125,
        cycle_type=ct,
        minutes_since_close=0.0,
        blower_min_left=9.0,
        outside_gap=None,
    )
    assert finish == 68.0
    closed: dict[str, Any] = {
        "corrected_temp": 70.3125,
        "target": 68.0,
        "cycle_type": ct,
        "outside_gap": None,
    }
    assert not predictor.end_check_short(
        model, minutes_since_close=0.0, blower_min_left=9.0, **closed
    )
    # Scenario 4: the other room finished early, no blower time left and the
    # carry-over spent, so the room would sit 2.3125°F short: reopen.
    assert predictor.end_check_short(model, minutes_since_close=7.0, blower_min_left=0.0, **closed)


def test_a_learning_placeholder_model_predicts_nothing() -> None:
    """A fresh model (all zeros) closes at target and never sits a room out."""
    model = RoomThermalModel.learning("office", CycleType.HEAT)
    assert model.carry_over is ZERO
    assert (
        predictor.early_close_margin(
            model, others_remaining_min=30.0, post_cycle_fan_min=5.0, outside_gap=None
        )
        == 0.0
    )
    assert (
        predictor.live_rate(
            model, other_open_vents=0, outside_gap=None, observed_rate=None, minutes_open=0.0
        )
        is None
    )
    assert not predictor.predict_reaches_target_alone(
        model,
        corrected_temp=67.5,
        target=68.0,
        cycle_type=CycleType.HEAT,
        run_min=60.0,
        blower_min=60.0,
        outside_gap=None,
    )
