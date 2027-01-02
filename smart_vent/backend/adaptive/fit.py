# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure fitting helpers for the adaptive vent learner (Issue #808).

Every learned value is a function of the outside gap (``outside - room``, °F).
The design's fit method: ordinary least squares of the value on the gap, used
only when there are enough points, the outside readings spread widely enough
to say anything about the slope, and the line explains the data (R²);
otherwise the median of the observations. The median is always filled in, so
a caller that has no outside reading (``Fitted.value(None)``) still gets a
sensible number.

Nothing here knows about rooms, cycles or units: it is plain arithmetic on
floats.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence

from .constants import FIT_MIN_POINTS, FIT_MIN_R2
from .thermal import Fitted

# The design's third fallback condition: "the outside spread is under 5°F". A
# narrower spread of gaps cannot pin down a slope, however many points there
# are. (Kept here rather than in constants.py, which this package does not own.)
FIT_MIN_SPREAD_F = 5.0


def ols(xs: Sequence[float], ys: Sequence[float]) -> tuple[float, float, float] | None:
    """Least-squares line through the points: ``(slope, intercept, r2)``.

    None when there are fewer than two points or every x is the same (no
    line is defined). When every y is the same the line is flat and exact, so
    R² is reported as 1.0 rather than the undefined 0/0.
    """
    n = len(xs)
    if n < 2:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    slope = sxy / sxx
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    if ss_tot == 0:
        return slope, intercept, 1.0
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys, strict=True))
    return slope, intercept, 1.0 - ss_res / ss_tot


def fit_linear(xs: Sequence[float | None], ys: Sequence[float]) -> Fitted:
    """Fit *ys* on the outside gap *xs*, falling back to the median.

    A point whose x is None (no outside reading) is left out of the regression
    but still counts toward the median and ``points``. The line is accepted
    only with at least ``FIT_MIN_POINTS`` usable points, a spread of at least
    ``FIT_MIN_SPREAD_F`` in x, and R² of at least ``FIT_MIN_R2``.
    """
    if len(xs) != len(ys):
        raise ValueError("xs and ys must be the same length")
    n = len(ys)
    median = float(statistics.median(ys)) if n else 0.0
    pairs = [(x, y) for x, y in zip(xs, ys, strict=True) if x is not None]
    if len(pairs) < FIT_MIN_POINTS:
        return Fitted(median=median, points=n)
    px = [x for x, _ in pairs]
    if max(px) - min(px) < FIT_MIN_SPREAD_F:
        return Fitted(median=median, points=n)
    line = ols(px, [y for _, y in pairs])
    # A spread of at least FIT_MIN_SPREAD_F means the xs differ, so a line exists.
    assert line is not None
    slope, intercept, r2 = line
    if r2 < FIT_MIN_R2:
        return Fitted(median=median, points=n)
    return Fitted(median=median, slope=slope, intercept=intercept, points=n)
