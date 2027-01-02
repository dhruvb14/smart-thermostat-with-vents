# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixed numbers for adaptive vent control (Issue #808).

Every temperature here is a °F DELTA (an amount or a rate, never an absolute
temperature), so display code converts them with ``from_f_delta`` /
``toDisplayDelta``, never the absolute helpers.
"""

from __future__ import annotations

# Hard cap on how far before target a vent may close. Shown to the user as
# "3°F (1.7°C)" in the switch's help text; not configurable.
EARLY_CLOSE_CAP_F = 3.0

# End-of-cycle check: reopen a room that closed early if its expected finish is
# short of target by more than this. Only sensor noise is tolerated, because
# the calling room must always reach target.
END_CHECK_SHORT_F = 0.5

# Learning period per room and cycle type: at least this many days since the
# first learnable cycle AND at least this many learnable cycles. After that,
# every data point is used.
LEARN_MIN_DAYS = 7
LEARN_MIN_CYCLES = 10

# Live correction of the open rate: use the learned rate until the vent has been
# open this long, then the observed rate clamped to this multiple of the model.
LIVE_RATE_MIN_MINUTES = 4.0
LIVE_RATE_CLAMP = (0.5, 2.0)
# A room with no usable learned open rate (no data, or a learned rate of 0 or
# less, Issue #836) has nothing to clamp its observed rate against, so an
# observed rate below this floor (°F/min) counts as unknown rather than as a
# room that needs hours. 0.02°F/min is 0.2°F over the 10-minute live window,
# two sensor steps; the slowest real open rate measured upstairs was ~0.04.
LIVE_RATE_UNLEARNED_FLOOR = 0.02

# A room left out of a cycle is brought back (once per cycle) when, past its
# delay, it moves toward target at less than this fraction of the predicted
# rate, or moves away from it.
BRING_BACK_MIN_FRACTION = 0.5

# Background sampling (the recorder).
DENSE_SAMPLE_INTERVAL_MIN = 1  # while a cycle or fan run is open
DENSE_SAMPLE_TAIL_MIN = 20  # keep sampling densely this long after it ends
SPARSE_SAMPLE_INTERVAL_MIN = 5  # otherwise

# How long after a vent closes the room keeps moving from air already in the
# duct ("carry-over"); the leak slope is measured after this window.
CARRY_OVER_WINDOW_MIN = 7.0

# A regression is used only with at least this many points and this R²;
# otherwise the fit falls back to the median.
FIT_MIN_POINTS = 5
FIT_MIN_R2 = 0.2
# ...and only when the outside gaps span at least this many °F: a narrower
# spread cannot pin down a slope, however many points there are.
FIT_MIN_SPREAD_F = 5.0

# Open rate is learned separately for 0, 1 and 2-or-more OTHER open vents.
OTHER_VENT_BUCKETS = (0, 1, 2)

# Rooms page warns when the temperature offset is larger than this, because a
# big offset usually means it is being used for drift instead of sensor error.
OFFSET_WARN_F = 2.0
