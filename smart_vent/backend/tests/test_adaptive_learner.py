# SPDX-License-Identifier: AGPL-3.0-or-later
"""The adaptive vent learner (Issue #808).

Most tests build cycles and samples from a tiny physics model with known
parameters (delay, open rate per number of other open vents, carry-over, leak,
idle drift) and check the learner recovers them, for heating and cooling.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import aiosqlite
import pytest
import pytest_asyncio

from backend import db
from backend.adaptive import learner
from backend.adaptive.learner import LearnCycle, cycle_type_of, fit_room
from backend.adaptive.thermal import CycleType, SamplePhase, ThermalSample
from backend.models import Room

THERMO = "climate.upstairs"
ROOM = "room-back-bedroom"
OFFSET = 0.5
T0 = datetime(2026, 11, 1, 6, 0, tzinfo=UTC)


def _m(minutes: float, base: datetime = T0) -> datetime:
    return base + timedelta(minutes=minutes)


# ---------------------------------------------------------------------------
# A tiny physics model of one room
# ---------------------------------------------------------------------------


@dataclass
class Physics:
    delay: int = 6  # minutes
    rate: dict[int, float] = field(default_factory=lambda: {0: 0.22, 1: 0.18, 2: 0.14})
    carry_over: float = 0.6  # °F over the 7-minute window
    leak: float = 0.05  # °F/min with the vent closed, blower running
    idle_k: float = 0.04  # °F/h per °F of outside gap


@dataclass
class Sim:
    """Cycles (as LearnCycle, corrected temps) plus background samples."""

    cycles: list[LearnCycle] = field(default_factory=list)
    samples: list[ThermalSample] = field(default_factory=list)
    # For the DB round trip: other rooms' vent events per cycle.
    other_events: dict[str, list[tuple[datetime, str, str]]] = field(default_factory=dict)


def _bg(ts, temp, outside, vent_open, phase, mode, cycle_id=None) -> ThermalSample:
    return ThermalSample(
        room_id=ROOM,
        thermostat_entity_id=THERMO,
        ts=ts,
        raw_temp=temp - OFFSET,
        temp_offset=OFFSET,
        outside_temp=outside,
        vent_open=vent_open,
        hvac_mode=mode,
        phase=phase,
        cycle_id=cycle_id,
    )


def simulate_cycle(
    sim: Sim,
    i: int,
    ct: CycleType,
    start: datetime,
    outside: float | None,
    p: Physics,
    *,
    end_after_close: int = 15,
    two_others: bool = False,
    idle_hours: float = 4.0,
) -> None:
    """One cycle for the room, then a fan purge, a post tail and an idle stretch."""
    s = ct.sign
    temp = 66.0 if ct is CycleType.HEAT else 72.0
    mode = "heat" if ct is CycleType.HEAT else "cool"
    cid = f"c{ct.value}{i}"
    d = p.delay
    close_m = d + 20
    end_m = close_m + end_after_close
    fan_end_m = end_m + 6
    # Other rooms' vents: (minute, entity, action).
    other = (
        [(0, "cover.a", "opened_at_start"), (0, "cover.b", "opened_at_start")]
        + [
            (d + 5, "cover.a", "closed_reached_target"),
            (d + 12, "cover.b", "closed_reached_target"),
        ]
        if two_others
        else [(0, "cover.a", "opened_at_start"), (d + 8, "cover.a", "closed_reached_target")]
    )

    def others_open(m: int) -> int:
        state: dict[str, bool] = {}
        for at, ent, act in other:
            if at <= m:
                state[ent] = not act.startswith("closed")
        return sum(state.values())

    temps: dict[int, float] = {}
    last = fan_end_m + 20 + int(idle_hours * 60)
    for m in range(last + 1):
        temps[m] = temp
        if m < d:
            rate = 0.0
        elif m < close_m:
            rate = s * p.rate[min(others_open(m), 2)]
        elif m < close_m + 7:
            rate = s * p.carry_over / 7
        elif m < fan_end_m:
            rate = s * p.leak
        else:
            out = outside if outside is not None else 50.0
            rate = p.idle_k * (out - temp) / 60.0
        temp += rate

    in_cycle = tuple((_m(m, start), temps[m]) for m in range(end_m + 1))
    own = ((_m(0, start), "opened_at_start"), (_m(close_m, start), "closed_reached_target"))
    counts: list[tuple[datetime, int]] = []
    for at, _, _ in other:
        counts.append((_m(at, start), others_open(at)))
    sim.cycles.append(
        LearnCycle(
            cycle_id=cid,
            started_at=start,
            ended_at=_m(end_m, start),
            mode="heating" if ct is CycleType.HEAT else "cooling",
            vent_events=own,
            samples=in_cycle,
            others_open=tuple(counts),
            outside_at_start=outside,
            outside_at_end=outside,
            fan_runs=((_m(end_m, start), _m(fan_end_m, start)),),
        )
    )
    sim.other_events[cid] = [(_m(at, start), ent, act) for at, ent, act in other]
    for m in range(fan_end_m + 21):
        if m <= end_m:
            phase = SamplePhase.CALLING if m < close_m else SamplePhase.SERVED
        elif m <= fan_end_m:
            phase = SamplePhase.FAN_ONLY
        else:
            phase = SamplePhase.POST
        sim.samples.append(_bg(_m(m, start), temps[m], outside, m < close_m, phase, mode, cid))
    for m in range(fan_end_m + 25, last + 1, 5):
        sim.samples.append(_bg(_m(m, start), temps[m], outside, False, SamplePhase.IDLE, mode))


def build(ct: CycleType, n: int = 12, p: Physics | None = None, **kw) -> Sim:
    p = p or Physics()
    sim = Sim()
    for i in range(n):
        outside = (30.0 + 2 * i) if ct is CycleType.HEAT else (80.0 + 2 * i)
        simulate_cycle(
            sim,
            i,
            ct,
            _m(i * 1440),
            outside,
            p,
            end_after_close=4 if i % 3 == 0 else 15,
            two_others=i % 2 == 0,
            **kw,
        )
    return sim


NOW = _m(12 * 1440)


# ---------------------------------------------------------------------------
# Recovery of known parameters
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ct", [CycleType.HEAT, CycleType.COOL])
def test_recovers_the_physics(ct):
    p = Physics()
    sim = build(ct, p=p)
    m = fit_room(ROOM, ct, sim.cycles, sim.samples, NOW)
    assert m.room_id == ROOM and m.cycle_type is ct
    assert m.delay_min == pytest.approx(p.delay, abs=0.5)
    for bucket, true_rate in p.rate.items():
        assert m.open_rate[bucket].points > 0
        assert m.open_rate_for(bucket, -20.0) == pytest.approx(true_rate, rel=0.05)
    assert m.carry_over.value(-20.0) == pytest.approx(p.carry_over, rel=0.05)
    assert m.leak.value(-20.0) == pytest.approx(p.leak, rel=0.05)
    # Idle drift is signed °F/h = k × gap: the regression slope is k.
    assert m.idle_drift.slope == pytest.approx(p.idle_k, rel=0.1)
    assert m.idle_drift.intercept == pytest.approx(0.0, abs=0.1)
    assert m.cycles_used == 12
    assert m.days_used == pytest.approx(12.0)
    assert m.ready is True
    assert m.fitted_at == NOW


def test_cooling_data_does_not_count_for_heating():
    sim = build(CycleType.COOL)
    m = fit_room(ROOM, CycleType.HEAT, sim.cycles, sim.samples, NOW)
    assert m.cycles_used == 0
    assert m.ready is False
    assert m.delay_min == 0.0
    assert m.open_rate[0].points == 0
    # Idle drift does not depend on the cycle type, so it is still learned.
    assert m.idle_drift.slope == pytest.approx(0.04, rel=0.1)


def test_missing_outside_temps_fall_back_to_the_median():
    p = Physics()
    sim = Sim()
    for i in range(12):
        simulate_cycle(sim, i, CycleType.HEAT, _m(i * 1440), None, p)
    m = fit_room(ROOM, CycleType.HEAT, sim.cycles, sim.samples, NOW)
    for f in (m.open_rate[0], m.open_rate[1], m.carry_over, m.leak, m.idle_drift):
        assert f.slope is None and f.intercept is None
    assert m.open_rate_for(0, None) == pytest.approx(0.22, rel=0.05)
    assert m.carry_over.median == pytest.approx(0.6, rel=0.05)
    assert m.leak.median == pytest.approx(0.05, rel=0.05)


def test_cycle_outside_readings_stand_in_when_background_has_none():
    sim = build(CycleType.HEAT)
    blank = [replace(s, outside_temp=None) for s in sim.samples]
    m = fit_room(ROOM, CycleType.HEAT, sim.cycles, blank, NOW)
    # Cycle rates still get a gap from cycle_logs' outside start/end readings.
    assert m.leak.points > 0
    assert m.open_rate_for(0, -20.0) == pytest.approx(0.22, rel=0.05)
    # Idle drift has no cycle to fall back on: median only.
    assert m.idle_drift.slope is None


def test_noisy_rates_fall_back_to_the_median():
    # Leak alternates between two values regardless of the outside gap: R² is
    # poor, so the median is used.
    sim = Sim()
    for i in range(12):
        leak = 0.02 if i % 2 else 0.08
        simulate_cycle(sim, i, CycleType.HEAT, _m(i * 1440), 30.0 + 2 * i, Physics(leak=leak))
    m = fit_room(ROOM, CycleType.HEAT, sim.cycles, sim.samples, NOW)
    assert m.leak.slope is None
    assert m.leak.median == pytest.approx(0.05, abs=0.031)


def test_gap_dependent_rate_is_regressed():
    # Leak grows with the outside gap: the fit picks up the slope.
    sim = Sim()
    for i in range(12):
        outside = 30.0 + 2 * i
        leak = 0.1 + 0.002 * (outside - 70.0)
        simulate_cycle(sim, i, CycleType.HEAT, _m(i * 1440), outside, Physics(leak=leak))
    m = fit_room(ROOM, CycleType.HEAT, sim.cycles, sim.samples, NOW)
    assert m.leak.slope is not None
    assert m.leak.value(-30.0) == pytest.approx(0.1 + 0.002 * (-30.0 - 3.0), abs=0.01)


def test_room_with_no_data_is_a_learning_model_with_zero_counts():
    m = fit_room(ROOM, CycleType.COOL, [], [], NOW)
    assert m.ready is False
    assert (m.cycles_used, m.days_used, m.delay_min) == (0, 0.0, 0.0)
    assert m.carry_over.points == 0 and m.idle_drift.points == 0
    assert m.fitted_at == NOW


# ---------------------------------------------------------------------------
# Readiness
# ---------------------------------------------------------------------------


def _bare_cycle(i: int, start: datetime, mode: str = "heating") -> LearnCycle:
    return LearnCycle(
        cycle_id=f"r{i}",
        started_at=start,
        ended_at=_m(30, start),
        mode=mode,
        vent_events=((start, "opened_at_start"), (_m(20, start), "closed_reached_target")),
        samples=(),
    )


def _readiness(days: float, count: int) -> tuple[bool, int, float]:
    first = NOW - timedelta(days=days)
    cycles = [_bare_cycle(i, first + timedelta(hours=i)) for i in range(count)]
    m = fit_room(ROOM, CycleType.HEAT, cycles, [], NOW)
    return m.ready, m.cycles_used, m.days_used


def test_day_six_with_thirty_cycles_is_not_ready():
    assert _readiness(6, 30) == (False, 30, 6.0)


def test_day_ten_with_nine_cycles_is_not_ready():
    assert _readiness(10, 9) == (False, 9, 10.0)


def test_day_seven_with_ten_cycles_is_ready():
    assert _readiness(7, 10) == (True, 10, 7.0)


def test_just_under_seven_days_is_not_ready():
    ready, _, _ = _readiness(7 - 1 / 1440, 10)
    assert ready is False


def test_a_first_cycle_after_now_counts_zero_days():
    cycles = [_bare_cycle(0, NOW + timedelta(hours=1))]
    m = fit_room(ROOM, CycleType.HEAT, cycles, [], NOW)
    assert m.days_used == 0.0


def test_only_learnable_cycles_count():
    start = NOW - timedelta(days=8)
    not_calling = replace(_bare_cycle(0, start), vent_events=((start, "closed_reached_target"),))
    never_closed = replace(_bare_cycle(1, start), vent_events=((start, "opened_at_start"),))
    # A close that precedes the open does not count as closing on target.
    close_first = replace(
        _bare_cycle(2, start),
        vent_events=((start, "closed_reached_target"), (_m(5, start), "opened_at_start")),
    )
    other_mode = _bare_cycle(3, start, mode="fan")
    good = _bare_cycle(4, start)
    m = fit_room(
        ROOM, CycleType.HEAT, [not_calling, never_closed, close_first, other_mode, good], [], NOW
    )
    assert m.cycles_used == 1
    assert not_calling.calling is False and not_calling.learnable is False
    assert never_closed.learnable is False
    assert close_first.learnable is False
    assert other_mode.cycle_type is None


def test_cycle_type_of():
    assert cycle_type_of("heating") is CycleType.HEAT
    assert cycle_type_of("cooling") is CycleType.COOL
    assert cycle_type_of("fan_only") is None


# ---------------------------------------------------------------------------
# Extraction edge cases
# ---------------------------------------------------------------------------


def _cycle(samples, events=None, **kw) -> LearnCycle:
    base: dict[str, Any] = {
        "cycle_id": "e1",
        "started_at": T0,
        "ended_at": _m(40),
        "mode": "heating",
        "vent_events": events or ((T0, "opened_at_start"), (_m(20), "closed_reached_target")),
        "samples": tuple(samples),
        "outside_at_start": 30.0,
        "outside_at_end": None,
    }
    base.update(kw)
    return LearnCycle(**base)


def _ramp(start_m, end_m, t0, rate, delay=0):
    return [(_m(m), t0 + rate * max(0, m - start_m - delay)) for m in range(start_m, end_m + 1)]


def _fit(cycles, samples=()):
    return fit_room(ROOM, CycleType.HEAT, cycles, list(samples), NOW)


def test_no_in_cycle_samples_learns_nothing_from_the_cycle():
    m = _fit([_cycle([])])
    assert m.cycles_used == 1
    assert m.open_rate[0].points == 0 and m.carry_over.points == 0 and m.leak.points == 0


def test_room_that_never_moves_has_no_delay_or_rate():
    m = _fit([_cycle([(_m(i), 66.0) for i in range(41)])])
    assert m.delay_min == 0.0
    assert m.open_rate[0].points == 0
    # Carry-over (zero move) and leak (flat) are still measured.
    assert m.carry_over.median == 0.0 and m.carry_over.points == 1
    assert m.leak.median == pytest.approx(0.0) and m.leak.points == 1


def test_a_single_noisy_reading_is_not_the_start_of_the_move():
    flat = [(_m(i), 66.0) for i in range(21)]
    flat[3] = (_m(3), 66.5)  # one spike, then back
    m = _fit([_cycle(flat)])
    assert m.open_rate[0].points == 0


def test_move_right_before_close_is_not_sustained():
    samples = [(_m(i), 66.0) for i in range(19)] + [(_m(19), 66.3), (_m(20), 66.6)]
    m = _fit([_cycle(samples)])
    assert m.open_rate[0].points == 0


def test_move_that_stalls_keeps_the_raw_delay():
    samples = [(_m(i), 66.0) for i in range(5)] + [(_m(i), 66.3) for i in range(5, 21)]
    m = _fit([_cycle(samples)])
    assert m.delay_min == pytest.approx(5.0)
    assert m.open_rate[0].median == pytest.approx(0.0)


def test_sample_before_the_vent_opens_is_the_baseline():
    # The vent opened at minute 2 (a repair); minute 0 is the baseline.
    events = ((_m(2), "opened_at_repair"), (_m(20), "closed_reached_target"))
    samples = [(_m(0), 66.0), (_m(1), 66.0)] + _ramp(2, 40, 66.0, 0.2, delay=3)
    m = _fit([_cycle(samples, events)])
    assert m.delay_min == pytest.approx(3.0, abs=0.01)
    assert m.open_rate[0].median == pytest.approx(0.2)


def test_short_bucket_segments_are_skipped():
    # Another vent closes one minute into the move: that 2-sample stretch
    # (bucket 1) gives no rate; the rest (bucket 0) does.
    samples = _ramp(0, 40, 66.0, 0.2, delay=2)
    c = _cycle(samples, others_open=((T0, 1), (_m(4), 0)))
    m = _fit([c])
    assert m.open_rate[1].points == 0
    assert m.open_rate[0].median == pytest.approx(0.2)


def test_reopen_inside_the_carry_over_window_skips_carry_over_and_fan_leak():
    events = (
        (T0, "opened_at_start"),
        (_m(20), "closed_reached_target"),
        (_m(24), "reopened_drift"),
    )
    samples = _ramp(0, 40, 66.0, 0.2)
    fan = ((_m(40), _m(50)),)
    bg = [_bg(_m(m), 80.0 + m, 30.0, False, SamplePhase.FAN_ONLY, "heat") for m in range(40, 51)]
    m = _fit([_cycle(samples, events, fan_runs=fan)], bg)
    assert m.carry_over.points == 0
    assert m.leak.points == 0


def test_reopen_after_the_window_ends_the_leak_stretch_there():
    events = (
        (T0, "opened_at_start"),
        (_m(20), "closed_reached_target"),
        (_m(33), "reopened_min_runtime_hold"),
    )
    samples = _ramp(0, 20, 66.0, 0.2) + [(_m(m), 70.0 + 0.6 * (m - 20) / 7) for m in range(21, 28)]
    samples += [(_m(m), 70.6 + 0.05 * (m - 27)) for m in range(28, 34)]
    samples += [(_m(m), 90.0) for m in range(34, 41)]  # vent open again: ignored
    m = _fit([_cycle(samples, events)])
    assert m.carry_over.median == pytest.approx(0.6)
    assert m.leak.median == pytest.approx(0.05)
    assert m.leak.points == 1


def test_carry_over_needs_a_reading_at_both_ends():
    # The cycle ended at the close and no background samples follow.
    samples = _ramp(0, 20, 66.0, 0.2)
    m = _fit([_cycle(samples, ended_at=_m(20))])
    assert m.carry_over.points == 0
    assert m.leak.points == 0


def test_carry_over_interpolates_across_short_gaps_only():
    samples = _ramp(0, 20, 66.0, 0.2)
    c = _cycle(samples, ended_at=_m(20))
    near = [
        _bg(_m(m), 70.0 + 0.1 * (m - 20), 30.0, False, SamplePhase.POST, "heat") for m in (24, 29)
    ]
    m = _fit([c], near)
    # 70 at 20, 70.4 at 24, 70.9 at 29 → 70.7 at 27 (interpolated).
    assert m.carry_over.median == pytest.approx(0.7)
    far = [_bg(_m(m), 71.0, 30.0, False, SamplePhase.POST, "heat") for m in (21, 40)]
    m = _fit([c], far)
    assert m.carry_over.points == 0


def test_leak_needs_three_samples():
    samples = _ramp(0, 20, 66.0, 0.2) + [(_m(m), 70.0) for m in range(21, 29)]
    m = _fit([_cycle(samples, ended_at=_m(28))])
    assert m.carry_over.points == 1
    assert m.leak.points == 0


def test_fan_leak_uses_closed_vent_samples_only():
    samples = _ramp(0, 20, 66.0, 0.2) + [(_m(m), 70.0) for m in range(21, 30)]
    fan = ((_m(30), _m(40)),)
    bg = [
        _bg(_m(m), 70.0 + 0.04 * (m - 30), 30.0, m < 35, SamplePhase.FAN_ONLY, "heat")
        for m in range(30, 41)
    ]
    m = _fit([_cycle(samples, ended_at=_m(30), fan_runs=fan)], bg)
    # The end of the cycle (flat, 0) and the purge's closed-vent half (0.04).
    assert m.leak.points == 2
    assert m.leak.median == pytest.approx(0.02)


def test_duplicate_timestamps_give_no_slope():
    dup = [(_m(30), 70.0)] * 3
    m = _fit([_cycle(_ramp(0, 20, 66.0, 0.2) + dup, ended_at=_m(30))])
    assert m.leak.points == 0


def test_others_at_steps():
    c = _cycle([], others_open=((_m(0), 2), (_m(5), 1), (_m(9), 0)))
    assert [c.others_at(_m(x)) for x in (-1, 0, 4, 5, 8, 9, 20)] == [0, 2, 2, 1, 1, 0, 0]


def test_buckets_of_three_or_more_others_merge_into_two():
    samples = _ramp(0, 40, 66.0, 0.2, delay=1)
    c = _cycle(samples, others_open=((T0, 3), (_m(8), 2), (_m(14), 0)))
    m = _fit([c])
    assert m.open_rate[2].points == 1
    assert m.open_rate[0].points == 1


def test_idle_drift_runs_and_windows():
    def idle(m, temp, outside=40.0, phase=SamplePhase.IDLE):
        return _bg(_m(m), temp, outside, False, phase, "heat")

    # Run 1: 0..120 min every 5 min, warming 1°F/h → two 60-min windows.
    run1 = [idle(m, 66.0 + m / 60) for m in range(0, 121, 5)]
    # A sample in a busy window (a cycle's tail) breaks the run; a 30-min gap
    # breaks the next one.
    brk = [idle(125, 0.0, phase=SamplePhase.POST)]
    busy = [learner.BusyWindow(THERMO, _m(122), _m(127))]
    short = [idle(m, 66.0) for m in (130, 135)]  # too few samples
    narrow = [idle(m, 66.0) for m in (200, 205, 210)]  # spans only 10 min
    no_outside = [idle(m, 66.0 - m / 600, outside=None) for m in range(300, 341, 5)]
    m = fit_room(ROOM, CycleType.HEAT, [], run1 + brk + short + narrow + no_outside, NOW, busy)
    # Two windows of run 1 and the no-outside run; short and narrow add nothing.
    assert m.idle_drift.points == 3
    assert m.idle_drift.median == pytest.approx(1.0, abs=0.01)
    # The longest quiet run is run 1 (0..120 min).
    assert m.idle_longest_quiet_min == 120.0


def _circulation_day(busy_minutes: tuple[int, int] | None = None) -> list[ThermalSample]:
    """Beta's upstairs pattern (Issue #838): 10 idle min, then a 5-min
    circulation run and its 20-min tail, over and over, sampled every minute,
    while the room cools 0.6°F/h. No sample is IDLE."""
    samples = []
    for minute in range(0, 181):
        phase = SamplePhase.FAN_ONLY if minute % 15 < 5 else SamplePhase.POST
        samples.append(_bg(_m(minute), 70.0 - 0.01 * minute, 40.0, True, phase, "heat"))
    return samples


def test_idle_drift_is_learned_during_fan_circulation():
    samples = _circulation_day()
    assert not any(s.phase is SamplePhase.IDLE for s in samples)
    m = fit_room(ROOM, CycleType.HEAT, [], samples, NOW)
    # 0..180 every minute: windows 0-60, 61-121, 122-180 all span >= 20 min.
    assert m.idle_drift.points == 3
    assert m.idle_drift.median == pytest.approx(-0.6, abs=0.001)
    assert m.idle_longest_quiet_min == 180.0


def test_idle_drift_skips_cycles_purges_and_their_tails():
    samples = _circulation_day()
    # A cycle (or purge) plus its tail over minutes 50..130 leaves two quiet
    # runs: 0..49 (one point) and 131..180 (one point).
    busy = [learner.BusyWindow(THERMO, _m(50), _m(130))]
    m = fit_room(ROOM, CycleType.HEAT, [], samples, NOW, busy)
    assert m.idle_drift.points == 2
    assert m.idle_longest_quiet_min == 49.0
    # Another thermostat's busy window does not touch this room's samples.
    other = [learner.BusyWindow("climate.downstairs", _m(0), _m(180))]
    assert fit_room(ROOM, CycleType.HEAT, [], samples, NOW, other).idle_drift.points == 3


def test_a_window_nested_in_a_longer_one_does_not_reopen_it():
    samples = _circulation_day()
    # A long purge 10..170 with a short cycle 20..30 inside it: 31..169 stays
    # busy, so the quiet runs are 0..9 and 171..180, both too short.
    busy = [
        learner.BusyWindow(THERMO, _m(10), _m(170)),
        learner.BusyWindow(THERMO, _m(20), _m(30)),
    ]
    m = fit_room(ROOM, CycleType.HEAT, [], samples, NOW, busy)
    assert m.idle_drift.points == 0
    assert m.idle_longest_quiet_min == 9.0


def test_no_quiet_sample_leaves_no_longest_stretch():
    calling = [_bg(_m(m), 70.0, 40.0, True, SamplePhase.CALLING, "heat") for m in range(30)]
    m = fit_room(ROOM, CycleType.HEAT, [], calling, NOW)
    assert m.idle_drift.points == 0
    assert m.idle_longest_quiet_min is None


# ---------------------------------------------------------------------------
# Loading from SQLite, storing, the job
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def conn() -> AsyncIterator[aiosqlite.Connection]:
    c = await aiosqlite.connect(":memory:")
    c.row_factory = aiosqlite.Row
    await db.init_db(c)
    try:
        yield c
    finally:
        await c.close()


def _naive(ts: datetime) -> str:
    return ts.astimezone(UTC).replace(tzinfo=None).isoformat()


async def _store(conn: aiosqlite.Connection, sim: Sim, reason: str = "completed") -> None:
    for c in sim.cycles:
        await conn.execute(
            "INSERT INTO cycle_logs(id, thermostat_entity_id, started_at, ended_at, mode, "
            "ended_reason, outside_temp_at_start, outside_temp_at_end) VALUES(?,?,?,?,?,?,?,?)",
            (
                c.cycle_id,
                THERMO,
                _naive(c.started_at),
                _naive(c.ended_at),
                c.mode,
                reason,
                c.outside_at_start,
                c.outside_at_end,
            ),
        )
        await conn.execute(
            "INSERT INTO room_cycle_states(cycle_id, room_id, target_temp, role) VALUES(?,?,?,?)",
            (c.cycle_id, ROOM, 70.0, "active"),
        )
        for ts, action in c.vent_events:
            await conn.execute(
                "INSERT INTO cycle_vent_events(cycle_id, timestamp, entity_id, room_id, action) "
                "VALUES(?,?,?,?,?)",
                (c.cycle_id, _naive(ts), "cover.back_bedroom", ROOM, action),
            )
        for ts, ent, action in sim.other_events.get(c.cycle_id, []):
            await conn.execute(
                "INSERT INTO cycle_vent_events(cycle_id, timestamp, entity_id, room_id, action) "
                "VALUES(?,?,?,?,?)",
                (c.cycle_id, _naive(ts), ent, "room-main-bedroom", action),
            )
        for ts, temp in c.samples:
            await conn.execute(
                "INSERT INTO cycle_temp_samples(cycle_id, room_id, timestamp, room_temp) "
                "VALUES(?,?,?,?)",
                (c.cycle_id, ROOM, _naive(ts), temp - OFFSET),
            )
        for k, (fs, fe) in enumerate(c.fan_runs):
            await conn.execute(
                "INSERT INTO fan_runs(id, thermostat_entity_id, kind, cycle_id, started_at, "
                "planned_end_at, ended_at, fan_mode_on) VALUES(?,?,?,?,?,?,?,?)",
                (
                    f"{c.cycle_id}-f{k}",
                    THERMO,
                    "purge",
                    c.cycle_id,
                    _naive(fs),
                    _naive(fe),
                    _naive(fe),
                    "on",
                ),
            )
    await conn.commit()
    await db.insert_room_thermal_samples(conn, sim.samples)


async def _room(conn, room_id=ROOM, name="Back bedroom", offset=OFFSET) -> Room:
    room = Room(id=room_id, name=name, thermostat_entity_id=THERMO, temp_offset=offset)
    await db.upsert_room(conn, room)
    return room


async def test_refit_room_from_the_database_matches_the_pure_fit(conn):
    await _room(conn)
    sim = build(CycleType.COOL)
    await _store(conn, sim)
    models = await learner.refit_room(conn, ROOM, NOW)
    assert set(models) == {CycleType.HEAT, CycleType.COOL}
    pure = fit_room(ROOM, CycleType.COOL, sim.cycles, sim.samples, NOW)
    got = models[CycleType.COOL]
    assert got.ready is True and got.cycles_used == 12
    assert got.delay_min == pytest.approx(pure.delay_min)
    for b in (0, 1, 2):
        assert got.open_rate[b].median == pytest.approx(pure.open_rate[b].median)
        assert got.open_rate[b].points == pure.open_rate[b].points
    assert got.carry_over.median == pytest.approx(pure.carry_over.median)
    assert got.leak.median == pytest.approx(pure.leak.median)
    assert got.leak.points == pure.leak.points
    assert models[CycleType.HEAT].cycles_used == 0
    stored = await db.get_room_thermal_models(conn, ROOM)
    assert stored[CycleType.COOL].ready is True
    assert stored[CycleType.COOL].open_rate[0].median == pytest.approx(pure.open_rate[0].median)
    assert stored[CycleType.HEAT].ready is False


async def test_busy_windows_come_from_cycles_and_purges_with_their_tails(conn):
    rows = [
        # (id, thermostat, started, ended)
        ("c-done", THERMO, _m(0), _m(30)),
        ("c-open", THERMO, _m(300), None),
        ("demo-c1", THERMO, _m(100), _m(130)),
        ("c-other", "climate.downstairs", _m(0), _m(10)),
        ("c-elsewhere", "climate.garage", _m(0), _m(10)),
    ]
    for cid, tid, start, end in rows:
        await conn.execute(
            "INSERT INTO cycle_logs(id, thermostat_entity_id, started_at, ended_at, mode) "
            "VALUES(?,?,?,?,?)",
            (cid, tid, _naive(start), None if end is None else _naive(end), "heating"),
        )
    fans = [
        # (id, kind, started, planned end, ended)
        ("f-purge", "purge", _m(30), _m(35), _m(34)),
        ("f-crashed", "purge", _m(200), _m(205), None),
        ("f-circ", "circulation", _m(60), _m(65), _m(65)),
    ]
    for fid, kind, start, planned, end in fans:
        await conn.execute(
            "INSERT INTO fan_runs(id, thermostat_entity_id, kind, started_at, planned_end_at, "
            "ended_at, fan_mode_on) VALUES(?,?,?,?,?,?,?)",
            (
                fid,
                THERMO,
                kind,
                _naive(start),
                _naive(planned),
                None if end is None else _naive(end),
                "on",
            ),
        )
    await conn.commit()
    now = _m(320)
    got = await learner.load_busy_windows(conn, [THERMO, "climate.downstairs"], now)
    W = learner.BusyWindow
    assert sorted(got, key=lambda w: (w.thermostat_entity_id, w.start)) == [
        W("climate.downstairs", _m(0), _m(30)),
        W(THERMO, _m(0), _m(50)),  # cycle end + 20-min tail
        W(THERMO, _m(30), _m(54)),  # purge end + tail
        W(THERMO, _m(200), _m(225)),  # no end recorded: planned end + tail
        W(THERMO, _m(300), _m(340)),  # still open: now + tail
    ]
    assert await learner.load_busy_windows(conn, [], now) == []


async def test_refit_uses_busy_windows_of_every_thermostat_the_room_was_sampled_on(conn):
    # The room's samples are on THERMO (circulation only), the room itself now
    # sits on another thermostat. A cycle on THERMO over the middle of the
    # samples must still be left out of idle drift.
    room = Room(
        id=ROOM, name="Back bedroom", thermostat_entity_id="climate.new", temp_offset=OFFSET
    )
    await db.upsert_room(conn, room)
    await db.insert_room_thermal_samples(conn, _circulation_day())
    await conn.execute(
        "INSERT INTO cycle_logs(id, thermostat_entity_id, started_at, ended_at, mode) "
        "VALUES(?,?,?,?,?)",
        ("c1", THERMO, _naive(_m(50)), _naive(_m(110)), "heating"),
    )
    await conn.commit()
    models = await learner.refit_room(conn, ROOM, NOW)
    heat = models[CycleType.HEAT]
    assert heat.idle_drift.points == 2
    assert heat.idle_longest_quiet_min == 49.0
    stored = await db.get_room_thermal_models(conn, ROOM)
    assert stored[CycleType.COOL].idle_longest_quiet_min == 49.0


async def test_loader_adds_the_current_offset_to_in_cycle_temps(conn):
    await _room(conn, offset=2.0)
    sim = build(CycleType.HEAT, n=1)
    await _store(conn, sim)
    (c,) = await learner.load_cycles(conn, ROOM, 2.0)
    # Stored raw = corrected − 0.5; the loader adds the room's 2.0 offset.
    assert c.samples[0][1] == pytest.approx(sim.cycles[0].samples[0][1] + 1.5)
    want = sim.cycles[0]
    for minute in range(0, 60):
        assert c.others_at(_m(minute)) == want.others_at(_m(minute))
    assert c.fan_runs == sim.cycles[0].fan_runs
    assert c.vent_events == sim.cycles[0].vent_events
    assert c.started_at.tzinfo is UTC


async def test_loader_skips_cycles_that_did_not_complete(conn):
    await _room(conn)
    sim = build(CycleType.HEAT, n=2)
    timed_out = Sim(cycles=[sim.cycles[0]], other_events=sim.other_events)
    aborted = Sim(cycles=[replace(sim.cycles[1], cycle_id="x1")])
    demo = Sim(cycles=[replace(sim.cycles[1], cycle_id="demo-1")])
    await _store(conn, timed_out, reason="timeout")
    await _store(conn, aborted, reason="aborted: system disabled")
    await _store(conn, demo)
    await conn.execute(
        "INSERT INTO cycle_logs(id, thermostat_entity_id, started_at, mode) VALUES(?,?,?,?)",
        ("open1", THERMO, _naive(T0), "heating"),
    )
    await conn.execute(
        "INSERT INTO room_cycle_states(cycle_id, room_id, target_temp, role) VALUES(?,?,?,?)",
        ("open1", ROOM, 70.0, "active"),
    )
    good = Sim(cycles=[replace(sim.cycles[1], cycle_id="ok1")])
    await _store(conn, good)
    overflow = Sim(cycles=[replace(sim.cycles[1], cycle_id="ov1")])
    await _store(conn, overflow)
    await conn.execute("UPDATE room_cycle_states SET role='overflow' WHERE cycle_id='ov1'")
    await conn.commit()
    cycles = await learner.load_cycles(conn, ROOM, OFFSET)
    assert [c.cycle_id for c in cycles] == ["ok1"]


async def test_refit_unknown_room_returns_nothing(conn):
    assert await learner.refit_room(conn, "nope", NOW) == {}


async def test_refit_room_with_no_data_writes_learning_models(conn):
    await _room(conn)
    models = await learner.refit_room(conn, ROOM, NOW)
    assert all(m.ready is False and m.cycles_used == 0 for m in models.values())
    stored = await db.get_room_thermal_models(conn, ROOM)
    assert set(stored) == {CycleType.HEAT, CycleType.COOL}
    assert stored[CycleType.HEAT].cycles_used == 0


async def test_refit_all_skips_a_failing_room(conn, monkeypatch, caplog):
    await _room(conn)
    await _room(conn, room_id="room-office", name="Office")
    real = learner.refit_room

    async def flaky(c, room_id, now):
        if room_id == "room-office":
            raise RuntimeError("boom")
        return await real(c, room_id, now)

    monkeypatch.setattr(learner, "refit_room", flaky)
    with caplog.at_level(logging.ERROR, logger="backend.adaptive.learner"):
        assert await learner.refit_all(conn, NOW) == 1
    assert "room_id=room-office" in caplog.text
    assert set(await db.get_room_thermal_models(conn, ROOM)) == {CycleType.HEAT, CycleType.COOL}
    assert await db.get_room_thermal_models(conn, "room-office") == {}


async def test_run_refit_without_a_connection_does_nothing():
    assert await learner.run_refit(lambda: None) == 0


async def test_run_refit_refits_every_room(conn, caplog):
    await _room(conn)
    with caplog.at_level(logging.INFO, logger="backend.adaptive.learner"):
        assert await learner.run_refit(lambda: conn) == 1
    assert "Adaptive vent refit: 1 rooms" in caplog.text
    stored = await db.get_room_thermal_models(conn, ROOM)
    assert stored[CycleType.HEAT].fitted_at is not None


async def test_run_refit_logs_and_swallows_a_failure(conn, monkeypatch, caplog):
    async def broken(c, now):
        raise RuntimeError("db gone")

    monkeypatch.setattr(learner, "refit_all", broken)
    with caplog.at_level(logging.ERROR, logger="backend.adaptive.learner"):
        assert await learner.run_refit(lambda: conn) == 0
    assert "Adaptive vent refit failed" in caplog.text


async def test_scheduler_registers_the_nightly_refit(tmp_path):
    from unittest.mock import MagicMock

    from backend.scheduler import Scheduler

    ha = MagicMock()
    ha.get_state.return_value = None
    ha.get_numeric_state.return_value = None
    ha.dev_mode = False
    sched = Scheduler(ha=ha, db_path=str(tmp_path / "test.db"))
    before = datetime.now(UTC)
    await sched.start()
    try:
        job = sched._apscheduler.get_job("adaptive_refit")
        assert job is not None
        assert job.func is learner.run_refit
        fields = {f.name: str(f) for f in job.trigger.fields}
        assert (fields["hour"], fields["minute"]) == ("3", "30")
        # Once shortly after startup, then nightly.
        first = job.next_run_time
        assert before + timedelta(minutes=1) < first < before + timedelta(minutes=3)
        # The job reads the scheduler's current connection at run time.
        (get_conn,) = job.args
        assert get_conn() is sched._db_conn
        assert job.max_instances == 1 and job.coalesce is True
    finally:
        await sched.stop()
