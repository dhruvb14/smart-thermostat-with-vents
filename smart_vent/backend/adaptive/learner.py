# SPDX-License-Identifier: AGPL-3.0-or-later
"""The adaptive vent learner (Issue #808).

``fit_room`` is pure: it takes what finished cycles and background samples say
about one room and returns a ``RoomThermalModel`` for one cycle type.
``refit_room`` / ``refit_all`` load that data from SQLite and store the models;
``run_refit`` is the scheduler job (nightly, and once after startup).

Where the data comes from:

- **Cycles** (``cycle_logs`` + ``room_cycle_states``): only finished cycles
  that ended normally (``ended_reason = 'completed'``) and in which the room
  had role ``active``. Timed-out, aborted and system-off cycles are left out,
  as are overflow rows and the ``demo-`` seed cycles.
- **In-cycle temperatures** (``cycle_temp_samples.room_temp``): the engine
  writes ``_get_avg_temp(room)`` there, which is the RAW sensor average with no
  ``temp_offset`` (the offset is added only where the engine compares to
  target, and ``vent_leaks`` adds it back the same way). These rows carry no
  offset of their own, so the loader adds the room's CURRENT offset.
- **Background samples** (``room_thermal_samples``): raw temperature and the
  offset in force at the time, so ``ThermalSample.corrected_temp`` is right
  even after an offset change. They supply the temperatures after a cycle
  ends (carry-over keeps going after the cycle, and the post-cycle fan purge),
  the outside temperature during a cycle, and the idle-drift data.
- **Busy windows** (``cycle_logs`` and purge ``fan_runs`` of the room's
  thermostats): a cycle or a post-cycle fan purge plus the
  ``DENSE_SAMPLE_TAIL_MIN`` after it. Idle drift is learned from every
  background sample OUTSIDE these windows, fan circulation included
  (Issue #838): with circulation on, the blower runs every few idle minutes
  and its tail would otherwise leave no sample to learn from.
- **Vent events** (``cycle_vent_events``): when this room's vent opened and
  closed (closed windows come from ``vent_leaks.closed_windows``, the #806
  detection) and how many OTHER vents were open over time.
- **Fan runs** (``fan_runs`` with ``kind = 'purge'``): the post-cycle blower
  windows, when a closed vent still leaks.

Every amount is a magnitude TOWARD target (see ``thermal``'s sign
conventions); idle drift is signed °F per hour. All temperatures are °F.
"""

from __future__ import annotations

import bisect
import logging
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import aiosqlite

from .. import db
from ..vent_leaks import closed_windows
from .constants import (
    CARRY_OVER_WINDOW_MIN,
    DENSE_SAMPLE_TAIL_MIN,
    LEARN_MIN_CYCLES,
    LEARN_MIN_DAYS,
    OTHER_VENT_BUCKETS,
)
from .fit import fit_linear, ols
from .thermal import CycleType, Fitted, RoomThermalModel, SamplePhase, ThermalSample

log = logging.getLogger(__name__)

# The room has "started moving" once it is this far toward target from where
# it was when its vent opened, and stays at least that far for the next
# DELAY_SUSTAIN_SAMPLES samples (so one noisy reading does not count).
DELAY_MOVE_F = 0.2
DELAY_SUSTAIN_SAMPLES = 2

# A slope (open rate, leak, idle drift) needs at least this many samples.
MIN_SLOPE_SAMPLES = 3

# Linear interpolation between two samples is trusted only across a gap this
# short (background sampling is every minute around cycles, 5 otherwise).
MAX_INTERP_GAP_MIN = 6.0

# Idle drift: consecutive QUIET samples (see ``_quiet``) at most this far apart
# form one run; each run is cut into windows of IDLE_WINDOW_MIN, and a window
# gives a point when it spans at least IDLE_MIN_SPAN_MIN.
IDLE_MAX_GAP_MIN = 12.0
IDLE_WINDOW_MIN = 60.0
IDLE_MIN_SPAN_MIN = 20.0

# Why idle drift is still the default (Issue #838), as the adaptive API names it:
# no quiet sample at all, or no quiet run spanning IDLE_MIN_SPAN_MIN.
IDLE_REASON_NO_QUIET = "no_quiet_samples"
IDLE_REASON_TOO_SHORT = "quiet_too_short"

# Vent-event actions that mean "this room's vent opened on a call".
_OPEN_ON_CALL = ("opened_at_start", "opened_at_repair")

_MODE_TO_TYPE = {"heating": CycleType.HEAT, "cooling": CycleType.COOL}

# Phases a quiet sample can have: no cycle is open on the thermostat. A
# ``fan_only`` or ``post`` sample is quiet only outside every busy window, so
# only fan circulation and its tail qualify (Issue #838).
_QUIET_PHASES = (SamplePhase.IDLE, SamplePhase.FAN_ONLY, SamplePhase.POST)


@dataclass(frozen=True)
class BusyWindow:
    """A stretch when a thermostat's room drift is not idle drift.

    A cycle or a post-cycle fan purge, from its start to ``DENSE_SAMPLE_TAIL_MIN``
    after its end (carry-over and the purge's leak, not the room's own drift).
    """

    thermostat_entity_id: str
    start: datetime
    end: datetime


@dataclass(frozen=True)
class IdleDriftResult:
    """Idle-drift observations, and why there may be none."""

    xs: list[float | None]
    ys: list[float]
    # Minutes spanned by the longest run of quiet samples, or None when there
    # is no quiet sample at all. Shown on the Rooms page while idle drift is
    # still the default.
    longest_quiet_min: float | None


def cycle_type_of(mode: str) -> CycleType | None:
    """``cycle_logs.mode`` (``heating`` / ``cooling``) as a CycleType, else None."""
    return _MODE_TO_TYPE.get(mode)


@dataclass(frozen=True)
class LearnCycle:
    """What one finished cycle tells the learner about one room."""

    cycle_id: str
    started_at: datetime
    ended_at: datetime
    mode: str  # cycle_logs.mode: "heating" | "cooling"
    # This room's vent events in time order: (timestamp, action).
    vent_events: tuple[tuple[datetime, str], ...]
    # This room's in-cycle temperatures, CORRECTED (raw + temp_offset), in
    # time order: (timestamp, °F).
    samples: tuple[tuple[datetime, float], ...]
    # Step function of the number of OTHER rooms' vents open: from each
    # timestamp on, that many (0 before the first entry).
    others_open: tuple[tuple[datetime, int], ...] = ()
    outside_at_start: float | None = None
    outside_at_end: float | None = None
    # Post-cycle fan purges of this cycle: (started_at, ended_at).
    fan_runs: tuple[tuple[datetime, datetime], ...] = ()

    @property
    def cycle_type(self) -> CycleType | None:
        return cycle_type_of(self.mode)

    @property
    def opened_at(self) -> datetime | None:
        """When the room's vent opened on its call, or None (not calling)."""
        for ts, action in self.vent_events:
            if action in _OPEN_ON_CALL:
                return ts
        return None

    @property
    def calling(self) -> bool:
        return self.opened_at is not None

    def close_window(self) -> tuple[datetime, datetime | None] | None:
        """The first closed-on-target window after the vent opened on its call:
        (closed_at, reopened_at or None when it stayed closed to the end)."""
        opened = self.opened_at
        if opened is None:
            return None
        for start, end in closed_windows(list(self.vent_events), self.ended_at):
            if start >= opened:
                return start, (end if end < self.ended_at else None)
        return None

    @property
    def learnable(self) -> bool:
        """The room was calling and its vent closed on reaching target."""
        return self.close_window() is not None

    def others_at(self, ts: datetime) -> int:
        count = 0
        for at, n in self.others_open:
            if at > ts:
                break
            count = n
        return count


# ---------------------------------------------------------------------------
# Small pure helpers
# ---------------------------------------------------------------------------


def _minutes(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / 60.0


def _bucket(others: int) -> int:
    return min(max(others, 0), max(OTHER_VENT_BUCKETS))


def _slope_per_min(points: Sequence[tuple[datetime, float]]) -> float | None:
    """°F per minute through the points (least squares), or None."""
    if len(points) < MIN_SLOPE_SAMPLES:
        return None
    t0 = points[0][0]
    line = ols([_minutes(t0, t) for t, _ in points], [v for _, v in points])
    return None if line is None else line[0]


def _interp(series: Sequence[tuple[datetime, float]], ts: datetime) -> float | None:
    """The temperature at *ts*, interpolated between the samples around it."""
    times = [t for t, _ in series]
    i = bisect.bisect_left(times, ts)
    if i < len(series) and times[i] == ts:
        return series[i][1]
    if i == 0 or i == len(series):
        return None
    (ta, va), (tb, vb) = series[i - 1], series[i]
    span = _minutes(ta, tb)
    if span > MAX_INTERP_GAP_MIN:
        return None
    return va + (vb - va) * _minutes(ta, ts) / span


def _between(
    series: Sequence[tuple[datetime, float]], start: datetime, end: datetime
) -> list[tuple[datetime, float]]:
    return [(t, v) for t, v in series if start <= t <= end]


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


class _Background:
    """A room's background samples, indexed by time."""

    def __init__(self, samples: Sequence[ThermalSample]) -> None:
        self.samples = sorted(samples, key=lambda s: s.ts)
        self.times = [s.ts for s in self.samples]

    def window(self, start: datetime, end: datetime) -> list[ThermalSample]:
        lo = bisect.bisect_left(self.times, start)
        hi = bisect.bisect_right(self.times, end)
        return self.samples[lo:hi]

    def outside(self, start: datetime, end: datetime) -> float | None:
        vals = [s.outside_temp for s in self.window(start, end) if s.outside_temp is not None]
        return _mean(vals) if vals else None


def _outside_for(
    cycle: LearnCycle, bg: _Background, start: datetime, end: datetime
) -> float | None:
    """Outside temperature over a stretch: background readings in it, else the
    cycle's start/end readings, else None (the fit then uses the median)."""
    seen = bg.outside(start, end)
    if seen is not None:
        return seen
    ends = [v for v in (cycle.outside_at_start, cycle.outside_at_end) if v is not None]
    return _mean(ends) if ends else None


def _gap(outside: float | None, room: float) -> float | None:
    return None if outside is None else outside - room


# ---------------------------------------------------------------------------
# Per-cycle extraction
# ---------------------------------------------------------------------------


@dataclass
class _Points:
    """Observations gathered over every cycle, before fitting."""

    delays: list[float]
    open_rate: dict[int, tuple[list[float | None], list[float]]]
    carry_over: tuple[list[float | None], list[float]]
    leak: tuple[list[float | None], list[float]]

    @classmethod
    def empty(cls) -> _Points:
        return cls([], {b: ([], []) for b in OTHER_VENT_BUCKETS}, ([], []), ([], []))


def _add(target: tuple[list[float | None], list[float]], x: float | None, y: float) -> None:
    target[0].append(x)
    target[1].append(y)


def _full_series(cycle: LearnCycle, bg: _Background) -> list[tuple[datetime, float]]:
    """In-cycle samples, continued by background samples after the cycle."""
    tail_from = cycle.samples[-1][0] if cycle.samples else cycle.ended_at
    # Far enough past the end for a carry-over window that starts at the end.
    until = cycle.ended_at + timedelta(minutes=CARRY_OVER_WINDOW_MIN + MAX_INTERP_GAP_MIN)
    after = [(s.ts, s.corrected_temp) for s in bg.window(tail_from, until) if s.ts > tail_from]
    return list(cycle.samples) + after


def _stretch_segments(
    cycle: LearnCycle, start: datetime, end: datetime
) -> list[tuple[datetime, datetime, int]]:
    """Split [start, end] wherever the other-open-vents bucket changes.

    Each piece is (seg_start, seg_end, bucket); adjacent pieces with the same
    bucket are merged. Splitting (rather than taking a dominant bucket) keeps
    every rate measured at a single airflow split.
    """
    cuts = [at for at, _ in cycle.others_open if start < at < end]
    bounds = [start, *cuts, end]
    segs: list[tuple[datetime, datetime, int]] = []
    for a, b in zip(bounds, bounds[1:], strict=False):
        bucket = _bucket(cycle.others_at(a))
        if segs and segs[-1][2] == bucket:
            segs[-1] = (segs[-1][0], b, bucket)
        else:
            segs.append((a, b, bucket))
    return segs


def _extract(cycle: LearnCycle, sign: int, bg: _Background, pts: _Points) -> None:
    """Add what one learnable cycle says to *pts*."""
    window = cycle.close_window()
    opened = cycle.opened_at
    assert window is not None and opened is not None  # caller passes learnable cycles
    closed_at, reopened_at = window

    def toward(delta: float) -> float:
        return sign * delta

    # Delay and open rate (vent open, from opening to closing).
    before = [(t, v) for t, v in cycle.samples if t <= opened]
    during = [(t, v) for t, v in cycle.samples if opened <= t <= closed_at]
    if during:
        base = before[-1][1] if before else during[0][1]
        cross: int | None = None
        for i, (_, v) in enumerate(during):
            ahead = during[i + 1 : i + 1 + DELAY_SUSTAIN_SAMPLES]
            if (
                toward(v - base) >= DELAY_MOVE_F
                and len(ahead) == DELAY_SUSTAIN_SAMPLES
                and all(toward(w - base) >= DELAY_MOVE_F for _, w in ahead)
            ):
                cross = i
                break
        if cross is not None:
            t_cross, v_cross = during[cross]
            moving = during[cross:]
            delay = _minutes(opened, t_cross)
            overall = _slope_per_min(moving)
            if overall is not None and toward(overall) > 0:
                # Back off the time it took to travel DELAY_MOVE_F at that rate.
                delay = max(0.0, delay - toward(v_cross - base) / toward(overall))
            pts.delays.append(delay)
            for a, b, bucket in _stretch_segments(cycle, t_cross, closed_at):
                seg = _between(moving, a, b)
                rate = _slope_per_min(seg)
                if rate is None:
                    continue
                room = _mean([v for _, v in seg])
                _add(pts.open_rate[bucket], _gap(_outside_for(cycle, bg, a, b), room), toward(rate))

    # Carry-over: the move in the CARRY_OVER_WINDOW_MIN after the close. Left
    # out when the vent reopened inside the window (the move is not carry-over).
    series = _full_series(cycle, bg)
    window_end = closed_at + timedelta(minutes=CARRY_OVER_WINDOW_MIN)
    if reopened_at is None or reopened_at >= window_end:
        at_close = _interp(series, closed_at)
        at_end = _interp(series, window_end)
        if at_close is not None and at_end is not None:
            outside = _outside_for(cycle, bg, closed_at, window_end)
            _add(pts.carry_over, _gap(outside, at_close), toward(at_end - at_close))

    # Leak: after the carry-over window, vent closed, blower running. First the
    # rest of the cycle, then each post-cycle fan purge (vent closed samples).
    leak_end = reopened_at or cycle.ended_at
    if leak_end > window_end:
        _leak_point(cycle, bg, pts, _between(series, window_end, leak_end), toward)
    if reopened_at is None:
        for fan_start, fan_end in cycle.fan_runs:
            start = max(fan_start, window_end)
            closed = [
                (s.ts, s.corrected_temp) for s in bg.window(start, fan_end) if not s.vent_open
            ]
            _leak_point(cycle, bg, pts, closed, toward)


def _leak_point(
    cycle: LearnCycle,
    bg: _Background,
    pts: _Points,
    stretch: list[tuple[datetime, float]],
    toward: Callable[[float], float],
) -> None:
    rate = _slope_per_min(stretch)
    if rate is None:
        return
    outside = _outside_for(cycle, bg, stretch[0][0], stretch[-1][0])
    _add(pts.leak, _gap(outside, _mean([v for _, v in stretch])), toward(rate))


class _Busy:
    """Busy windows by thermostat, for a fast "is this sample busy" check."""

    def __init__(self, windows: Sequence[BusyWindow]) -> None:
        by_tid: dict[str, list[tuple[datetime, datetime]]] = {}
        for w in windows:
            by_tid.setdefault(w.thermostat_entity_id, []).append((w.start, w.end))
        self._starts: dict[str, list[datetime]] = {}
        # Running maximum of the window ends, so one bisect answers whether
        # any window starting at or before a time is still open at it.
        self._max_ends: dict[str, list[datetime]] = {}
        for tid, spans in by_tid.items():
            spans.sort()
            self._starts[tid] = [a for a, _ in spans]
            ends: list[datetime] = []
            for _, b in spans:
                ends.append(b if not ends else max(ends[-1], b))
            self._max_ends[tid] = ends

    def covers(self, s: ThermalSample) -> bool:
        starts = self._starts.get(s.thermostat_entity_id)
        if not starts:
            return False
        i = bisect.bisect_right(starts, s.ts)
        return i > 0 and self._max_ends[s.thermostat_entity_id][i - 1] >= s.ts


def _quiet(s: ThermalSample, busy: _Busy) -> bool:
    """No cycle, no fan purge, and not in the tail of either (Issue #838)."""
    return s.phase in _QUIET_PHASES and not busy.covers(s)


def _idle_points(bg: _Background, busy: _Busy) -> IdleDriftResult:
    """Signed °F/h from quiet background samples, against the outside gap."""
    xs: list[float | None] = []
    ys: list[float] = []
    runs: list[list[ThermalSample]] = []
    prev_quiet: ThermalSample | None = None
    for s in bg.samples:
        if not _quiet(s, busy):
            prev_quiet = None
            continue
        if prev_quiet is not None and _minutes(prev_quiet.ts, s.ts) <= IDLE_MAX_GAP_MIN:
            runs[-1].append(s)
        else:
            runs.append([s])
        prev_quiet = s
    for run in runs:
        chunk: list[ThermalSample] = []
        for s in run:
            if chunk and _minutes(chunk[0].ts, s.ts) > IDLE_WINDOW_MIN:
                _idle_chunk(chunk, xs, ys)
                chunk = []
            chunk.append(s)
        _idle_chunk(chunk, xs, ys)
    longest = max((_minutes(r[0].ts, r[-1].ts) for r in runs), default=None)
    return IdleDriftResult(xs, ys, longest)


def _idle_chunk(chunk: list[ThermalSample], xs: list[float | None], ys: list[float]) -> None:
    if len(chunk) < MIN_SLOPE_SAMPLES or _minutes(chunk[0].ts, chunk[-1].ts) < IDLE_MIN_SPAN_MIN:
        return
    rate = _slope_per_min([(s.ts, s.corrected_temp) for s in chunk])
    assert rate is not None  # ≥3 samples spanning ≥20 min: the times differ
    outs = [s.outside_temp for s in chunk if s.outside_temp is not None]
    room = _mean([s.corrected_temp for s in chunk])
    xs.append(_gap(_mean(outs), room) if outs else None)
    ys.append(rate * 60.0)


# ---------------------------------------------------------------------------
# The pure entry point
# ---------------------------------------------------------------------------


def fit_room(
    room_id: str,
    cycle_type: CycleType,
    cycles: list[LearnCycle],
    samples: list[ThermalSample],
    now: datetime,
    busy: Sequence[BusyWindow] = (),
) -> RoomThermalModel:
    """Learn one room's model for one cycle type.

    *busy* are the cycles and fan purges (with their tails) of the room's
    thermostats; idle drift is learned from the samples outside them.

    Only learnable cycles of *cycle_type* count (the room was calling and its
    vent closed on reaching target). The model is ``ready`` once the first of
    them is at least ``LEARN_MIN_DAYS`` old and there are at least
    ``LEARN_MIN_CYCLES``; every cycle is used, with no rolling window.
    """
    learnable = sorted(
        (c for c in cycles if c.cycle_type is cycle_type and c.learnable),
        key=lambda c: c.started_at,
    )
    bg = _Background(samples)
    pts = _Points.empty()
    for c in learnable:
        _extract(c, cycle_type.sign, bg, pts)
    idle = _idle_points(bg, _Busy(busy))

    days = _minutes(learnable[0].started_at, now) / 1440.0 if learnable else 0.0
    days = max(days, 0.0)
    count = len(learnable)
    open_rate: dict[int, Fitted] = {b: fit_linear(*pts.open_rate[b]) for b in OTHER_VENT_BUCKETS}
    return RoomThermalModel(
        room_id=room_id,
        cycle_type=cycle_type,
        delay_min=float(statistics.median(pts.delays)) if pts.delays else 0.0,
        open_rate=open_rate,
        carry_over=fit_linear(*pts.carry_over),
        leak=fit_linear(*pts.leak),
        idle_drift=fit_linear(idle.xs, idle.ys),
        idle_longest_quiet_min=(
            None if idle.longest_quiet_min is None else round(idle.longest_quiet_min, 1)
        ),
        cycles_used=count,
        days_used=round(days, 2),
        ready=days >= LEARN_MIN_DAYS and count >= LEARN_MIN_CYCLES,
        fitted_at=now,
    )


# ---------------------------------------------------------------------------
# Loading from SQLite and storing the models
# ---------------------------------------------------------------------------


def _ts(s: str) -> datetime:
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


# The room's learnable-candidate cycles; every child query below restricts to
# this same set through the subquery.
_ROOM_CYCLES = (
    "SELECT rcs.cycle_id FROM room_cycle_states rcs JOIN cycle_logs cl ON cl.id = rcs.cycle_id "
    "WHERE rcs.room_id = ? AND rcs.role = 'active' AND cl.ended_at IS NOT NULL "
    "AND cl.ended_reason = 'completed' AND cl.id NOT LIKE 'demo-%'"
)


async def load_cycles(
    conn: aiosqlite.Connection, room_id: str, temp_offset: float
) -> list[LearnCycle]:
    """The room's finished, normally ended cycles as ``LearnCycle`` rows."""
    async with conn.execute(
        "SELECT id, started_at, ended_at, mode, outside_temp_at_start, outside_temp_at_end "
        f"FROM cycle_logs WHERE id IN ({_ROOM_CYCLES}) ORDER BY started_at ASC",
        (room_id,),
    ) as cur:
        cycle_rows = await cur.fetchall()

    own: dict[str, list[tuple[datetime, str]]] = {}
    others: dict[str, list[tuple[datetime, int]]] = {}
    open_state: dict[str, dict[str, bool]] = {}
    async with conn.execute(
        "SELECT cycle_id, timestamp, entity_id, room_id, action FROM cycle_vent_events "
        f"WHERE cycle_id IN ({_ROOM_CYCLES}) ORDER BY timestamp ASC, id ASC",
        (room_id,),
    ) as cur:
        for r in await cur.fetchall():
            ts = _ts(r["timestamp"])
            if r["room_id"] == room_id:
                own.setdefault(r["cycle_id"], []).append((ts, r["action"]))
                continue
            # Another room's vent: "closed…" actions shut it, anything else
            # (opened…, reopened…, force_reopened…) opens it.
            state = open_state.setdefault(r["cycle_id"], {})
            state[r["entity_id"]] = not r["action"].startswith("closed")
            others.setdefault(r["cycle_id"], []).append((ts, sum(state.values())))

    temps: dict[str, list[tuple[datetime, float]]] = {}
    async with conn.execute(
        "SELECT cycle_id, timestamp, room_temp FROM cycle_temp_samples "
        f"WHERE room_id = ? AND room_temp IS NOT NULL AND cycle_id IN ({_ROOM_CYCLES}) "
        "ORDER BY timestamp ASC, id ASC",
        (room_id, room_id),
    ) as cur:
        for r in await cur.fetchall():
            temps.setdefault(r["cycle_id"], []).append(
                (_ts(r["timestamp"]), r["room_temp"] + temp_offset)
            )

    fans: dict[str, list[tuple[datetime, datetime]]] = {}
    async with conn.execute(
        "SELECT cycle_id, started_at, ended_at FROM fan_runs "
        f"WHERE kind = 'purge' AND ended_at IS NOT NULL AND cycle_id IN ({_ROOM_CYCLES}) "
        "ORDER BY started_at ASC",
        (room_id,),
    ) as cur:
        for r in await cur.fetchall():
            fans.setdefault(r["cycle_id"], []).append((_ts(r["started_at"]), _ts(r["ended_at"])))

    return [
        LearnCycle(
            cycle_id=r["id"],
            started_at=_ts(r["started_at"]),
            ended_at=_ts(r["ended_at"]),
            mode=r["mode"],
            vent_events=tuple(own.get(r["id"], [])),
            samples=tuple(temps.get(r["id"], [])),
            others_open=tuple(others.get(r["id"], [])),
            outside_at_start=r["outside_temp_at_start"],
            outside_at_end=r["outside_temp_at_end"],
            fan_runs=tuple(fans.get(r["id"], [])),
        )
        for r in cycle_rows
    ]


async def load_busy_windows(
    conn: aiosqlite.Connection, thermostat_ids: Sequence[str], now: datetime
) -> list[BusyWindow]:
    """Cycles and fan purges of these thermostats, each with its tail.

    A cycle or purge still open runs to *now* (a purge that never recorded an
    end stops at its planned end, so a crash cannot mark the rest of history
    busy). Demo seed cycles are left out. Circulation runs are NOT busy: their
    samples are what idle drift learns from when circulation is on (#838).
    """
    if not thermostat_ids:
        return []
    tail = timedelta(minutes=DENSE_SAMPLE_TAIL_MIN)
    marks = ",".join("?" * len(thermostat_ids))
    windows: list[BusyWindow] = []
    async with conn.execute(
        "SELECT thermostat_entity_id, started_at, ended_at FROM cycle_logs "
        f"WHERE thermostat_entity_id IN ({marks}) AND id NOT LIKE 'demo-%'",
        tuple(thermostat_ids),
    ) as cur:
        for r in await cur.fetchall():
            end = _ts(r["ended_at"]) if r["ended_at"] else now
            windows.append(BusyWindow(r["thermostat_entity_id"], _ts(r["started_at"]), end + tail))
    async with conn.execute(
        "SELECT thermostat_entity_id, started_at, ended_at, planned_end_at FROM fan_runs "
        f"WHERE thermostat_entity_id IN ({marks}) AND kind = 'purge'",
        tuple(thermostat_ids),
    ) as cur:
        for r in await cur.fetchall():
            end = _ts(r["ended_at"] or r["planned_end_at"])
            windows.append(BusyWindow(r["thermostat_entity_id"], _ts(r["started_at"]), end + tail))
    return windows


async def refit_room(
    conn: aiosqlite.Connection, room_id: str, now: datetime
) -> dict[CycleType, RoomThermalModel]:
    """Refit and store both cycle types for one room.

    A room with no data still gets a ``learning`` model with zero counts, so
    the UI can show its progress. An unknown room returns ``{}``.
    """
    room = await db.get_room(conn, room_id)
    if room is None:
        return {}
    cycles = await load_cycles(conn, room_id, room.temp_offset)
    samples = await db.get_room_thermal_samples(conn, room_id)
    # Every thermostat the samples were taken under: a room moved to another
    # thermostat keeps its older samples.
    tids = sorted({s.thermostat_entity_id for s in samples} | {room.thermostat_entity_id})
    busy = await load_busy_windows(conn, tids, now)
    models: dict[CycleType, RoomThermalModel] = {}
    for cycle_type in CycleType:
        model = fit_room(room_id, cycle_type, cycles, samples, now, busy)
        await db.upsert_room_thermal_model(conn, model)
        models[cycle_type] = model
    return models


async def refit_all(conn: aiosqlite.Connection, now: datetime) -> int:
    """Refit every room; returns how many rooms were refit.

    One room failing (a corrupt row, say) is logged and skipped so the others
    still learn.
    """
    done = 0
    for room in await db.get_all_rooms(conn):
        try:
            await refit_room(conn, room.id, now)
        except Exception:
            log.exception("Failed to refit the adaptive model for room_id=%s", room.id)
            continue
        done += 1
    return done


async def run_refit(get_conn: Callable[[], aiosqlite.Connection | None]) -> int:
    """Scheduler job: refit every room on the scheduler's current connection.

    Takes a getter rather than a connection because ``Scheduler.reload_db``
    replaces the connection. Never raises: a failed night is logged and the
    next run tries again.
    """
    conn = get_conn()
    if conn is None:
        return 0
    try:
        n = await refit_all(conn, datetime.now(UTC))
    except Exception:
        log.exception("Adaptive vent refit failed")
        return 0
    log.info("Adaptive vent refit: %d rooms", n)
    return n
