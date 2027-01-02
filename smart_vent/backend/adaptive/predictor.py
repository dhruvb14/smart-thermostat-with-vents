# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure decisions the cycle engine asks for each tick (Issue #808).

Nothing here does I/O or reads a clock: every input (temperatures, minutes,
rates) is passed in, so each function is a plain table of inputs → answer.

Sign conventions
----------------

- All temperatures are °F. Nothing here converts units.
- ``cycle_type.sign`` is +1 for heat and -1 for cool.
- **Distance to target** is ``sign * (target - corrected_temp)``: positive
  while the room is still short of target, zero at target, negative once it is
  past target. ``corrected_temp`` is the sensor-corrected reading
  (raw + ``temp_offset``), the value the engine already compares to target.
- **Rates and amounts toward target** (open rate, carry-over, leak, an
  observed rate) are magnitudes in the cycle's direction: positive means the
  room moves the way the cycle wants. They come from ``RoomThermalModel``,
  whose fields already follow this convention.
- ``idle_drift`` is the one SIGNED rate (°F per hour, positive = warming),
  because drift with the system off has no cycle direction. It is turned into
  an amount toward target by multiplying by ``sign``.
- ``outside_gap`` is ``outside_temp - corrected_temp`` (°F, signed), or None
  when no plausible outside reading exists. Every ``Fitted`` falls back to its
  median when the gap is None, which is how "no outside reading" ignores
  outside temperature (design step 6).

Where each function is used (the design's "How it uses them"):

1. Close early: ``early_close_margin`` + ``should_close_early``, with
   ``others_remaining`` giving the minutes the other open rooms still need.
2. Correct live: ``live_rate`` and ``minutes_to_target``. A room with no
   positive learned open rate counts as not learned yet (Issue #836).
3. Check before the cycle ends: ``expected_finish`` + ``end_check_short``.
4. Skip or ride along: ``predict_reaches_target_alone``, and
   ``should_bring_back`` for a left-out room that isn't drifting as predicted.

The calling room must always reach target. These functions only decide when a
room's own vent closes, reopens or joins; none of them can end, shorten or
slow a cycle.
"""

from __future__ import annotations

from .constants import (
    BRING_BACK_MIN_FRACTION,
    CARRY_OVER_WINDOW_MIN,
    EARLY_CLOSE_CAP_F,
    END_CHECK_SHORT_F,
    LIVE_RATE_CLAMP,
    LIVE_RATE_MIN_MINUTES,
    LIVE_RATE_UNLEARNED_FLOOR,
)
from .thermal import CycleType, RoomThermalModel


def distance_to_target(corrected_temp: float, target: float, cycle_type: CycleType) -> float:
    """°F still to go toward target; positive = short, <= 0 = at or past it."""
    return cycle_type.sign * (target - corrected_temp)


def live_rate(
    model: RoomThermalModel | None,
    *,
    other_open_vents: int,
    outside_gap: float | None,
    observed_rate: float | None,
    minutes_open: float,
) -> float | None:
    """The open rate (°F/min toward target) to predict with right now (step 2).

    With a positive learned rate for this many other open vents: that rate
    until the vent has been open ``LIVE_RATE_MIN_MINUTES``, then the rate
    measured in this cycle, clamped to ``LIVE_RATE_CLAMP`` × the learned rate
    so one sensor step can't swing the estimate.

    With no positive learned rate (no model, an empty bucket, or a learned
    rate of 0 or less, Issue #836) the room counts as not learned yet: the
    observed rate once the vent has been open ``LIVE_RATE_MIN_MINUTES`` and
    only if it is at least ``LIVE_RATE_UNLEARNED_FLOOR``, else None (unknown).
    Unknown is the conservative side: other rooms then close later, never
    earlier. A learned 0 is usually a few readings where the sensor did not
    move, and there is nothing to clamp a near-zero observation against, so
    trusting either would make the room look like it needs hours and push
    every other room's early close to the cap.
    """
    model_rate = 0.0 if model is None else model.open_rate_for(other_open_vents, outside_gap)
    if model_rate <= 0:
        if (
            observed_rate is None
            or minutes_open < LIVE_RATE_MIN_MINUTES
            or observed_rate < LIVE_RATE_UNLEARNED_FLOOR
        ):
            return None
        return observed_rate
    if observed_rate is None or minutes_open < LIVE_RATE_MIN_MINUTES:
        return model_rate
    low, high = LIVE_RATE_CLAMP
    return min(max(observed_rate, low * model_rate), high * model_rate)


def minutes_to_target(distance: float, rate: float) -> float | None:
    """Minutes until a room ``distance`` °F short arrives at ``rate`` °F/min.

    Already at or past target → 0.0. A rate of 0 or less never arrives → None.
    """
    if distance <= 0:
        return 0.0
    if rate <= 0:
        return None
    return distance / rate


def early_close_margin(
    model: RoomThermalModel,
    *,
    others_remaining_min: float | None,
    post_cycle_fan_min: float,
    outside_gap: float | None,
) -> float:
    """How far before target (°F) the vent may close (step 1).

    Carry-over plus leak × the blower minutes this room will still see once
    closed: the other open rooms' remaining minutes plus the post-cycle fan
    run. Unknown remaining minutes count as 0, the conservative side (the vent
    closes later, and the end-of-cycle check still protects the target).
    Negative learned values count as 0. Clamped to [0, ``EARLY_CLOSE_CAP_F``].
    """
    carry = max(model.carry_over.value(outside_gap), 0.0)
    leak = max(model.leak.value(outside_gap), 0.0)
    blower_min = (others_remaining_min or 0.0) + post_cycle_fan_min
    margin = carry + leak * blower_min
    return min(max(margin, 0.0), EARLY_CLOSE_CAP_F)


def should_close_early(
    *, corrected_temp: float, target: float, cycle_type: CycleType, margin: float
) -> bool:
    """True once the room is within ``margin`` °F of target (or past it)."""
    return distance_to_target(corrected_temp, target, cycle_type) <= margin


def _remaining_carry_over(
    model: RoomThermalModel, minutes_since_close: float, outside_gap: float | None
) -> float:
    """Carry-over still to come: the full amount at close, linearly to 0."""
    carry = max(model.carry_over.value(outside_gap), 0.0)
    left_fraction = min(max(1.0 - minutes_since_close / CARRY_OVER_WINDOW_MIN, 0.0), 1.0)
    return carry * left_fraction


def expected_finish(
    model: RoomThermalModel,
    *,
    corrected_temp: float,
    cycle_type: CycleType,
    minutes_since_close: float,
    blower_min_left: float,
    outside_gap: float | None,
) -> float:
    """Where a room whose vent is already closed is expected to end up (°F).

    The current corrected temperature, moved toward target by the carry-over
    still to come and by leak over the blower minutes left. Negative learned
    values count as 0, so this never predicts a closed room moving away.
    """
    leak = max(model.leak.value(outside_gap), 0.0)
    toward = _remaining_carry_over(model, minutes_since_close, outside_gap) + leak * max(
        blower_min_left, 0.0
    )
    return corrected_temp + cycle_type.sign * toward


def end_check_short(
    model: RoomThermalModel,
    *,
    corrected_temp: float,
    target: float,
    cycle_type: CycleType,
    minutes_since_close: float,
    blower_min_left: float,
    outside_gap: float | None,
) -> bool:
    """True when an early-closed room should reopen before the cycle ends (step 3).

    Only the SHORT side counts, and only by more than ``END_CHECK_SHORT_F``
    (sensor noise): a room expected to finish past target is left alone.
    """
    finish = expected_finish(
        model,
        corrected_temp=corrected_temp,
        cycle_type=cycle_type,
        minutes_since_close=minutes_since_close,
        blower_min_left=blower_min_left,
        outside_gap=outside_gap,
    )
    return distance_to_target(finish, target, cycle_type) > END_CHECK_SHORT_F


def predict_reaches_target_alone(
    model: RoomThermalModel,
    *,
    corrected_temp: float,
    target: float,
    cycle_type: CycleType,
    run_min: float,
    blower_min: float,
    outside_gap: float | None,
) -> bool:
    """True when a near-target room may sit out another room's cycle (step 4).

    Idle drift over the run (signed, so it can push away from target) plus leak
    over the blower minutes must cover the distance to target. There is no
    in-between answer: False means the room rides along.
    """
    distance = distance_to_target(corrected_temp, target, cycle_type)
    if distance <= 0:
        return True
    drift = cycle_type.sign * model.idle_drift.value(outside_gap) * max(run_min, 0.0) / 60.0
    leak = max(model.leak.value(outside_gap), 0.0) * max(blower_min, 0.0)
    return drift + leak >= distance


def should_bring_back(
    model: RoomThermalModel,
    *,
    predicted_rate: float,
    observed_rate: float,
    minutes_since_start: float,
) -> bool:
    """True when a left-out room's prediction proved wrong (step 4, bring back).

    Judged only once the room's delay has passed. Rates are °F/min toward
    target. With a positive prediction the room comes back when it moves at
    less than ``BRING_BACK_MIN_FRACTION`` of it (moving away included); with no
    positive prediction it comes back unless it is moving toward target.
    """
    if minutes_since_start < model.delay_min:
        return False
    if predicted_rate <= 0:
        return observed_rate <= 0
    return observed_rate < BRING_BACK_MIN_FRACTION * predicted_rate


def others_remaining(rooms: list[tuple[float, float | None]]) -> float | None:
    """Minutes the blower will keep running for the OTHER open, calling rooms.

    Each entry is ``(distance_to_target, rate)``. The cycle runs until the
    slowest finishes, so this is the largest ``minutes_to_target``. No rooms →
    0.0. Any room still short of target whose rate is unknown (None) or never
    arrives (<= 0) → None (unknown). A room at or past target counts 0 minutes.
    """
    longest = 0.0
    for distance, rate in rooms:
        if rate is None and distance > 0:
            return None
        # A room at or past target needs 0 minutes whatever its rate.
        minutes = minutes_to_target(distance, rate or 0.0)
        if minutes is None:
            return None
        longest = max(longest, minutes)
    return longest
