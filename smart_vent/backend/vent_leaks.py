# SPDX-License-Identifier: AGPL-3.0-or-later
"""Leaky-vent warning for Room settings (Issue #806).

A cycle runs until its calling room reaches target. A room on the same
thermostat whose vent is already closed still gets air past a leaky vent, so it
overheats in heating and overcools in cooling. Plenum never ends or slows a
cycle to protect that room (the calling room must always reach target); it
tells the user which rooms leak enough to matter instead, so they can fix the
cause.

For each room, separately for heating and cooling, over the last
``LEAK_WINDOW_DAYS`` days of finished cycles:

* a **closed-vent cycle** is one where the room took part (role ``active``) and
  its vent was closed for part of the cycle: from a ``closed_reached_target``
  vent event until the next open/reopen event or the end of the cycle;
* a **leak event** is a closed-vent cycle in which the room's in-cycle
  temperature sample (``cycle_temp_samples``, plus the room's ``temp_offset``,
  the same corrected reading the engine compares) went more than the room's
  deadband **past** target in the cycle's direction while the vent was closed:
  above target in heating, below it in cooling;
* the room **warns** when it has at least ``LEAK_MIN_EVENTS`` leak events **and**
  they are at least ``LEAK_MIN_RATE`` of its closed-vent cycles of that type.

The result is computed on every read, so the warning clears by itself once the
rate falls back under the threshold. Everything here is °F; the frontend
converts for display.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

# Thresholds (Issue #806): constants, not settings. If they ever become
# settings they need UI controls (CLAUDE.md).
LEAK_WINDOW_DAYS = 14
LEAK_MIN_EVENTS = 5
LEAK_MIN_RATE = 0.25

MODES = ("heating", "cooling")

# The vent event that starts a closed window. Every other room vent event
# (opened at start / repair, reopened for drift or the min-runtime hold,
# force-reopened by the max-closed watchdog) means the vent was open again.
_CLOSE_ACTION = "closed_reached_target"


@dataclass(frozen=True)
class LeakCycle:
    """One finished cycle the room took part in, with what the check needs."""

    cycle_id: str
    mode: str
    ended_at: datetime
    target_temp: float
    # (timestamp, action) for this room's vents, in time order.
    vent_events: list[tuple[datetime, str]]
    # (timestamp, room_temp) for this room, in time order.
    samples: list[tuple[datetime, float]]


@dataclass(frozen=True)
class ModeLeakSummary:
    mode: str
    closed_cycles: int
    leak_cycles: int
    # Furthest the room went past target (°F delta) in a leak event, or None.
    max_past_target: float | None
    warning: bool


def closed_windows(
    vent_events: list[tuple[datetime, str]], ended_at: datetime
) -> list[tuple[datetime, datetime]]:
    """Intervals during which the room's vent was closed by the engine.

    A room with several vents logs one event per vent at the same moment, so
    repeated closes (or opens) in a row extend the same state rather than
    starting a new window.
    """
    windows: list[tuple[datetime, datetime]] = []
    closed_since: datetime | None = None
    for ts, action in vent_events:
        if action == _CLOSE_ACTION:
            if closed_since is None:
                closed_since = ts
        elif closed_since is not None:
            windows.append((closed_since, ts))
            closed_since = None
    if closed_since is not None:
        windows.append((closed_since, ended_at))
    return windows


def past_target(temp: float, target: float, mode: str) -> float:
    """How far *temp* is past *target* in the cycle's direction (°F, may be < 0)."""
    return temp - target if mode == "heating" else target - temp


def summarize(
    cycles: list[LeakCycle], mode: str, band: float, temp_offset: float
) -> ModeLeakSummary:
    """Count closed-vent cycles and leak events of one mode for one room."""
    closed = 0
    leaks = 0
    worst: float | None = None
    for c in cycles:
        if c.mode != mode:
            continue
        windows = closed_windows(c.vent_events, c.ended_at)
        if not windows:
            continue
        closed += 1
        peak: float | None = None
        for ts, temp in c.samples:
            if any(start <= ts <= end for start, end in windows):
                past = past_target(temp + temp_offset, c.target_temp, mode)
                if peak is None or past > peak:
                    peak = past
        if peak is not None and peak > band:
            leaks += 1
            worst = peak if worst is None else max(worst, peak)
    warning = leaks >= LEAK_MIN_EVENTS and leaks >= LEAK_MIN_RATE * closed
    return ModeLeakSummary(
        mode=mode,
        closed_cycles=closed,
        leak_cycles=leaks,
        max_past_target=round(worst, 2) if worst is not None else None,
        warning=warning,
    )
