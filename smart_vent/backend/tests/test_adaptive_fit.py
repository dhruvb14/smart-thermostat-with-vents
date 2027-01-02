# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure fitting helpers for the adaptive vent learner (Issue #808)."""

from __future__ import annotations

import pytest

from backend.adaptive.constants import FIT_MIN_POINTS, FIT_MIN_SPREAD_F
from backend.adaptive.fit import fit_linear, ols


class TestOls:
    def test_exact_line(self):
        slope, intercept, r2 = ols([0.0, 1.0, 2.0, 3.0], [1.0, 3.0, 5.0, 7.0])
        assert slope == pytest.approx(2.0)
        assert intercept == pytest.approx(1.0)
        assert r2 == pytest.approx(1.0)

    def test_fewer_than_two_points(self):
        assert ols([], []) is None
        assert ols([1.0], [2.0]) is None

    def test_no_spread_in_x(self):
        assert ols([4.0, 4.0, 4.0], [1.0, 2.0, 3.0]) is None

    def test_flat_y_is_an_exact_fit(self):
        assert ols([0.0, 1.0, 2.0], [5.0, 5.0, 5.0]) == (0.0, 5.0, 1.0)

    def test_r2_of_a_noisy_line(self):
        _, _, r2 = ols([0.0, 1.0, 2.0, 3.0], [0.0, 2.0, 1.0, 3.0])
        assert r2 == pytest.approx(0.64)


class TestFitLinear:
    def test_no_points(self):
        f = fit_linear([], [])
        assert (f.median, f.slope, f.intercept, f.points) == (0.0, None, None, 0)

    def test_length_mismatch_is_an_error(self):
        with pytest.raises(ValueError):
            fit_linear([1.0], [])

    def test_accepts_a_good_line(self):
        xs = [-20.0, -15.0, -10.0, -5.0, 0.0, 5.0]
        ys = [0.1 + 0.01 * x for x in xs]
        f = fit_linear(xs, ys)
        assert f.slope == pytest.approx(0.01)
        assert f.intercept == pytest.approx(0.1)
        assert f.points == 6
        assert f.median == pytest.approx((ys[2] + ys[3]) / 2)
        assert f.value(-30.0) == pytest.approx(-0.2)

    def test_too_few_points_uses_the_median(self):
        xs = [float(i * 10) for i in range(FIT_MIN_POINTS - 1)]
        ys = [float(i) for i in range(FIT_MIN_POINTS - 1)]
        f = fit_linear(xs, ys)
        assert f.slope is None and f.intercept is None
        assert f.median == pytest.approx(1.5)
        assert f.points == FIT_MIN_POINTS - 1

    def test_missing_x_counts_for_the_median_only(self):
        # Six points, but two have no outside reading: only four are usable.
        xs = [None, None, 0.0, 10.0, 20.0, 30.0]
        ys = [9.0, 9.0, 0.0, 1.0, 2.0, 3.0]
        f = fit_linear(xs, ys)
        assert f.slope is None
        assert f.points == 6
        assert f.median == pytest.approx(2.5)
        assert f.value(15.0) == pytest.approx(2.5)

    def test_all_x_missing_uses_the_median(self):
        f = fit_linear([None] * 6, [1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
        assert f.slope is None
        assert f.median == pytest.approx(3.5)

    def test_narrow_spread_uses_the_median(self):
        xs = [0.0, 1.0, 2.0, 3.0, FIT_MIN_SPREAD_F - 0.01]
        f = fit_linear(xs, [x * 2 for x in xs])
        assert f.slope is None
        assert f.median == pytest.approx(4.0)

    def test_zero_variance_in_x_uses_the_median(self):
        f = fit_linear([7.0] * 6, [1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
        assert f.slope is None
        assert f.median == pytest.approx(3.5)

    def test_spread_of_exactly_the_minimum_is_enough(self):
        xs = [0.0, 1.0, 2.0, 3.0, FIT_MIN_SPREAD_F]
        f = fit_linear(xs, [x * 2 for x in xs])
        assert f.slope == pytest.approx(2.0)

    def test_poor_r2_uses_the_median(self):
        xs = [0.0, 10.0, 20.0, 30.0, 40.0, 50.0]
        ys = [1.0, -1.0, 1.0, -1.0, 1.0, -1.0]
        f = fit_linear(xs, ys)
        assert f.slope is None
        assert f.median == 0.0
        assert f.points == 6
