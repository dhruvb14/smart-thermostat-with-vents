# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure leak counting for the leaky-vent warning (Issue #806)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend import vent_leaks
from backend.vent_leaks import LeakCycle, closed_windows, past_target, summarize

T0 = datetime(2026, 12, 25, 3, 36, tzinfo=UTC)


def _m(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def _cycle(
    temps: list[float],
    *,
    mode: str = "heating",
    target: float = 67.2,
    events: list[tuple[float, str]] | None = None,
    cid: str = "c",
) -> LeakCycle:
    """A 30-minute cycle, vent closed at 3 s, then one sample a minute from minute 1."""
    if events is None:
        events = [(0, "opened_at_start"), (0.05, "closed_reached_target")]
    return LeakCycle(
        cycle_id=cid,
        mode=mode,
        ended_at=_m(30),
        target_temp=target,
        vent_events=[(_m(t), a) for t, a in events],
        samples=[(_m(i + 1), t) for i, t in enumerate(temps)],
    )


class TestClosedWindows:
    def test_close_then_end_of_cycle(self) -> None:
        w = closed_windows([(_m(0), "opened_at_start"), (_m(2), "closed_reached_target")], _m(30))
        assert w == [(_m(2), _m(30))]

    def test_reopen_ends_the_window_and_a_second_close_starts_another(self) -> None:
        w = closed_windows(
            [
                (_m(0), "opened_at_start"),
                (_m(2), "closed_reached_target"),
                (_m(10), "reopened_min_runtime_hold"),
                (_m(20), "closed_reached_target"),
            ],
            _m(30),
        )
        assert w == [(_m(2), _m(10)), (_m(20), _m(30))]

    def test_two_vents_log_two_events_but_one_window(self) -> None:
        w = closed_windows(
            [
                (_m(2), "closed_reached_target"),
                (_m(2), "closed_reached_target"),
                (_m(9), "reopened_drift"),
                (_m(9), "reopened_drift"),
            ],
            _m(30),
        )
        assert w == [(_m(2), _m(9))]

    def test_vent_never_closed_has_no_window(self) -> None:
        assert closed_windows([(_m(0), "opened_at_start")], _m(30)) == []
        assert closed_windows([], _m(30)) == []


class TestPastTarget:
    def test_heating_counts_above_target(self) -> None:
        assert past_target(72.0, 67.0, "heating") == 5.0
        assert past_target(66.0, 67.0, "heating") == -1.0

    def test_cooling_counts_below_target(self) -> None:
        assert past_target(70.0, 73.0, "cooling") == 3.0
        assert past_target(74.0, 73.0, "cooling") == -1.0


class TestSummarize:
    def test_issue_example_counts_one_leak_event(self) -> None:
        # Room A: 67.5 °F → 72 °F with its vent closed, target 67.2, deadband 2.
        temps = [67.5 + m * 0.15 for m in range(1, 31)]
        s = summarize([_cycle(temps)], "heating", 2.0, 0.0)
        assert (s.closed_cycles, s.leak_cycles) == (1, 1)
        assert s.max_past_target == 4.8
        assert s.warning is False  # one event is below LEAK_MIN_EVENTS

    def test_exactly_band_past_target_is_not_a_leak(self) -> None:
        s = summarize([_cycle([69.2, 69.2])], "heating", 2.0, 0.0)
        assert (s.closed_cycles, s.leak_cycles, s.max_past_target) == (1, 0, None)

    def test_samples_while_the_vent_was_open_are_ignored(self) -> None:
        # Vent closes at minute 5; the 75 °F reading at minute 2 was with it open.
        c = _cycle(
            [70.0, 75.0, 68.0, 67.5, 67.4, 67.6],
            events=[(0, "opened_at_start"), (5, "closed_reached_target")],
        )
        s = summarize([c], "heating", 2.0, 0.0)
        assert (s.closed_cycles, s.leak_cycles) == (1, 0)

    def test_cycle_where_vent_stayed_open_is_not_a_closed_cycle(self) -> None:
        c = _cycle([75.0], events=[(0, "opened_at_start")])
        s = summarize([c], "heating", 2.0, 0.0)
        assert (s.closed_cycles, s.leak_cycles) == (0, 0)
        assert s.warning is False

    def test_closed_cycle_without_samples_counts_as_closed_not_leak(self) -> None:
        s = summarize([_cycle([])], "heating", 2.0, 0.0)
        assert (s.closed_cycles, s.leak_cycles) == (1, 0)

    def test_cooling_counts_below_target_and_skips_heating_cycles(self) -> None:
        cycles = [
            _cycle([70.0], mode="cooling", target=73.0, cid="cool"),
            _cycle([90.0], mode="heating", target=67.0, cid="heat"),
        ]
        s = summarize(cycles, "cooling", 2.0, 0.0)
        assert (s.mode, s.closed_cycles, s.leak_cycles, s.max_past_target) == (
            "cooling",
            1,
            1,
            3.0,
        )

    def test_temp_offset_corrects_the_reading_like_the_engine(self) -> None:
        # 69.5 raw is 2.3 past a 67.2 target; an offset of -1 makes it 1.3: no leak.
        assert summarize([_cycle([69.5])], "heating", 2.0, 0.0).leak_cycles == 1
        assert summarize([_cycle([69.5])], "heating", 2.0, -1.0).leak_cycles == 0

    def test_max_past_target_is_the_worst_leak_cycle(self) -> None:
        cycles = [_cycle([70.0], cid="a"), _cycle([71.7], cid="b"), _cycle([68.0], cid="c")]
        s = summarize(cycles, "heating", 2.0, 0.0)
        assert (s.leak_cycles, s.max_past_target) == (2, 4.5)

    def _mix(self, leaks: int, closed: int) -> list[LeakCycle]:
        return [_cycle([72.0], cid=f"l{i}") for i in range(leaks)] + [
            _cycle([67.5], cid=f"q{i}") for i in range(closed - leaks)
        ]

    def test_warns_at_min_events_and_exactly_min_rate(self) -> None:
        assert vent_leaks.LEAK_MIN_EVENTS == 5 and vent_leaks.LEAK_MIN_RATE == 0.25
        s = summarize(self._mix(5, 20), "heating", 2.0, 0.0)
        assert (s.leak_cycles, s.closed_cycles, s.warning) == (5, 20, True)

    def test_no_warning_just_under_the_rate(self) -> None:
        s = summarize(self._mix(5, 21), "heating", 2.0, 0.0)
        assert (s.leak_cycles, s.closed_cycles, s.warning) == (5, 21, False)

    def test_no_warning_under_min_events_even_at_full_rate(self) -> None:
        s = summarize(self._mix(4, 4), "heating", 2.0, 0.0)
        assert (s.leak_cycles, s.closed_cycles, s.warning) == (4, 4, False)
