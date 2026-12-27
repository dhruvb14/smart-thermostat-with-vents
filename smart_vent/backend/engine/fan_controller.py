# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fan purge after cycles and idle air circulation (Issue #779).

One ``FanController`` per ``CycleEngine``. It runs after every engine tick and
drives at most one **fan run** at a time — Plenum holding the thermostat's fan
in its "on" mode for a set number of minutes:

* **purge** — right after a heating/cooling cycle ends normally, keep the
  blower moving so the heat or cold left in the furnace, coil and ducts lands
  in the house;
* **circulation** — once the fan has been idle for ``fan_circulation_idle_min``,
  run it for ``fan_circulation_min`` to mix the air between rooms;
* **lockout cooling** (Issue #805) — when the outdoor cooling lockout
  (``cooling_lockout_below_f``) refuses a cooling cycle that rooms are calling
  for, run the blower alone, like a cycle. After ``fan_lockout_cooling_trial_min``
  the rooms that called must have dropped by ``fan_lockout_cooling_min_drop``,
  or the run ends and the thermostat backs off for
  ``fan_lockout_cooling_backoff_min``. A run that is cooling carries on past
  the trial until the rooms reach target or level out: every minute it looks
  back ``fan_lockout_cooling_check_min``, and a drop smaller than the minimum
  over that rolling window ends it.

All three are off by default. With every fan setting at its default and no run
open, ``step`` returns after one config read and the engine behaves exactly
as before the feature existed.

Comfort protection: a fan run moves unconditioned (or residual) air into
every open room, which can push a room past its target or out of its comfort
band — and a room pushed past its band edge on the far side starts an
opposite cycle. Each tick the controller works out the direction the run
pushes every room (the cycle direction for a purge, cooler for a lockout
cooling run, toward the zone's average temperature for circulation) and holds a room's vents closed for the rest of
the run when the room is at its **soft** limit (its target) and the airflow
floor allows it; at its **hard** limit (its comfort-band edge, or the safety
envelope for a room with no trigger) the vents MUST be held, and a run that
cannot hold them — airflow floor, or a room with no smart vents — ends. See
docs/fan-circulation.md for the full permutation table.

The fan mode the thermostat showed before a run is restored when it ends,
unless someone changed the fan mode during the run (a manual override, which
Plenum then leaves alone). A failed restore is retried every tick until the
fan no longer reads the on mode: a fan stuck on is this feature's one way of
costing energy and humidity.
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING

import aiosqlite

from .. import db, tz
from ..models import CycleLog, FanRun, FanRunStatus, Room, RoomVent, ThermostatConfig, new_id
from .room_manager import _effective_deadband, get_active_rooms
from .vent_controller import required_open_vents

if TYPE_CHECKING:  # pragma: no cover - import for type hints only
    from .cycle_engine import CycleEngine

log = logging.getLogger(__name__)

PURGE = "purge"
CIRCULATION = "circulation"
LOCKOUT = "lockout_cooling"

# Lockout cooling (Issue #805): how far back the room-temperature history
# reaches at least (it also covers fan_lockout_cooling_check_min plus a
# margin), and the window the "trend before the run" is measured over. The
# trend uses the oldest sample at least LOCKOUT_TREND_MIN_SEC old and no more
# than LOCKOUT_TREND_MAX_SEC old.
LOCKOUT_HISTORY_SEC = 20 * 60
# A rolling-window sample may be this much younger than the window, for tick
# jitter (a 60 s tick lands a few seconds either side of the minute).
LOCKOUT_WINDOW_SLACK_SEC = 30
# A calling room still above its target that warms this much (°F) above the
# lowest it read during the run ends the run, at any point, with the backoff.
# Per room, so one room warming cannot hide behind another one cooling; and
# above the 0.1-0.2 °F a sensor wobbles, so noise does not trip it.
LOCKOUT_RISE_F = 0.5
LOCKOUT_TREND_MIN_SEC = 5 * 60
LOCKOUT_TREND_MAX_SEC = 15 * 60

# Cycle end reasons a purge may follow: the HVAC ran and stopped the normal
# way. A timeout (something is wrong — do not extend runtime), the
# unavailable / system-disabled / vacation-start aborts, and every forced
# abort (system or dev toggle, database restore, thermostat removed) never
# purge. "aborted: " is the prefix _abort_cycle writes to the cycle log; the
# reason handed to the fan controller is the bare one.
PURGE_END_REASONS = frozenset(
    {
        "completed",
        "no active rooms",
        "no compatible rooms after filtering",
        "vacation mode - envelope restored",
    }
)

# A cycle shorter than this has too little residual heat or cold to recover.
PURGE_MIN_CYCLE_SEC = 120
# A purge must start promptly; a cycle end older than this (a tick that raised
# before the fan step ran, say) no longer has anything to recover.
PURGE_START_WINDOW_SEC = 300
# How long HA may take to show the commanded fan mode before the run is
# abandoned as not confirmed.
CONFIRM_GRACE_SEC = 120
# Circulation pushes each room toward the zone's average temperature; a room
# this close to the average gets no push (sensor noise, not a direction).
MIX_DEAD_ZONE_F = 0.25
# A failed fan restore is retried every tick; after the first failure it is
# logged again only every this many attempts (about an hour at 60 s ticks).
RESTORE_LOG_EVERY = 60

# hvac_action values that mean the blower is NOT moving air.
_QUIET_ACTIONS = frozenset({"", "idle", "off", "unknown", "unavailable", "none"})

# Circulation gates that are routine and never worth an event-log line.
_SILENT_GATES = frozenset(
    {
        "system disabled",
        "cycle running",
        "thermostat unavailable",
        "fan already on",
        "fan restore pending",
    }
)


@dataclass
class FinishedCycle:
    """What the fan controller needs to know about a cycle that just ended."""

    cycle_id: str
    mode: str | None  # 'heating' | 'cooling'
    reason: str
    started_at: datetime
    ended_at: datetime
    hvac_ran: bool  # HA reported hvac_action heating/cooling during the cycle
    # Every zone vent the cycle end just commanded open. HA's cached cover
    # state can lag the command by seconds (longer for cloud-polled vents),
    # so the purge-start airflow-floor math counts these as open.
    reopened_vent_ids: frozenset[str] = frozenset()


@dataclass
class LockoutDemand:
    """A tick on which the outdoor cooling lockout refused a cooling cycle
    (Issue #805): the outdoor reading and the rooms that called for cooling."""

    outside_temp: float
    threshold: float
    # Room id → (room, effective °F, target °F) for every room voting "cool".
    rooms: dict[str, tuple[Room, float, float]]


@dataclass
class _CallingRoom:
    """One room a lockout cooling run is for, with what it looked like at start."""

    room: Room
    target: float
    start_temp: float
    # °F per minute over the minutes before the run; None = no history.
    pre_rate: float | None
    # The lowest reading during the run (°F); starts at start_temp.
    lowest: float = 0.0

    def __post_init__(self) -> None:
        self.lowest = self.start_temp


@dataclass
class _LockoutTrial:
    """In-memory state of the open lockout cooling run (Issue #805)."""

    rooms: dict[str, _CallingRoom]
    outside_temp: float
    threshold: float
    passed: bool = False


@dataclass
class _RoomView:
    """One room as the comfort-protection pass sees it."""

    room: Room
    vents: list[RoomVent]
    temp: float | None  # effective °F (offset applied); None = no reading
    target: float | None = None  # active trigger's target; None = no trigger
    band: float = 0.0
    push: int = 0  # +1 warmer, -1 cooler, 0 none
    soft: bool = False
    hard: bool = False
    past_by: float = 0.0
    why: str = ""
    held_ids: set[str] = field(default_factory=set)


def fan_configured(tc: ThermostatConfig) -> bool:
    """Whether any fan feature is switched on for this thermostat."""
    return (
        tc.fan_purge_heat_min > 0
        or tc.fan_purge_cool_min > 0
        or tc.fan_circulation_min > 0
        or tc.fan_lockout_cooling_enabled
    )


def _label(kind: str) -> str:
    """A run kind as event-log prose: ``lockout_cooling`` reads "cooling"."""
    return "cooling" if kind == LOCKOUT else kind


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _rate(value: float | None) -> str:
    return "unknown" if value is None else f"{value:+.3f}°F/min"


def fan_modes(state: dict | None) -> list[str]:
    """The entity's reported fan modes (strings only)."""
    if not state:
        return []
    raw = (state.get("attributes") or {}).get("fan_modes")
    if not isinstance(raw, list):
        return []
    return [m for m in raw if isinstance(m, str)]


def current_fan_mode(state: dict | None) -> str | None:
    if not state:
        return None
    mode = (state.get("attributes") or {}).get("fan_mode")
    return mode if isinstance(mode, str) else None


def resolve_on_mode(tc: ThermostatConfig, state: dict | None) -> str | None:
    """The fan mode that runs the blower, or None when the entity has none.

    An explicit ``fan_on_mode`` must be one the entity reports. Blank means
    auto-detect ``on`` (case-insensitive), the HomeKit / ecobee / Nest name.
    """
    modes = fan_modes(state)
    if tc.fan_on_mode:
        return tc.fan_on_mode if tc.fan_on_mode in modes else None
    for mode in modes:
        if mode.lower() == "on":
            return mode
    return None


def restore_mode_for(run: FanRun, state: dict | None) -> str | None:
    """The mode to put back when a run ends: what the thermostat showed
    before, else its ``auto`` mode, else any reported mode other than the on
    mode. None when nothing sensible is known."""
    if run.fan_mode_before and run.fan_mode_before != run.fan_mode_on:
        return run.fan_mode_before
    others = [m for m in fan_modes(state) if m != run.fan_mode_on]
    for mode in others:
        if mode.lower() == "auto":
            return mode
    return others[0] if others else None


def current_humidity(state: dict | None) -> float | None:
    if not state:
        return None
    raw = (state.get("attributes") or {}).get("current_humidity")
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def thermostat_available(state: dict | None) -> bool:
    if not state:
        return False
    return state.get("state") not in (None, "unavailable", "unknown")


def switch_state(state: dict | None) -> str | None:
    """A fan switch's ``"on"`` / ``"off"``; None while unavailable or unknown."""
    if not state:
        return None
    value = state.get("state")
    return value if value in ("on", "off") else None


def parse_hhmm(value: str | None) -> time | None:
    if not value:
        return None
    try:
        parsed = time.fromisoformat(value)
    except ValueError:
        return None
    return parsed.replace(second=0, microsecond=0)


def in_quiet_hours(start: str | None, end: str | None, now_local: datetime) -> bool:
    """Whether house-local *now_local* is inside the [start, end) quiet window.

    ``start > end`` is an overnight window (22:00–07:00). A missing, malformed
    or zero-length window is never quiet.
    """
    s, e = parse_hhmm(start), parse_hhmm(end)
    if s is None or e is None or s == e:
        return False
    t = now_local.time().replace(tzinfo=None)
    if s < e:
        return s <= t < e
    return t >= s or t < e


def judge_room(view: _RoomView, tc: ThermostatConfig) -> None:
    """Fill ``soft`` / ``hard`` / ``past_by`` / ``why`` for one room in place.

    Room with an active trigger: soft limit = its target, hard limit = its
    comfort-band edge in the push direction. Room with no trigger: soft = hard
    = the safety envelope inset by the room's deadband (the same bound the
    vacation vent policy uses).
    """
    view.soft = view.hard = False
    view.past_by = 0.0
    if view.temp is None or view.push == 0:
        return
    t = view.temp
    if view.target is not None:
        if view.push > 0:
            soft_at, hard_at = view.target, view.target + view.band
            past = t - soft_at
            view.hard = t >= hard_at
        else:
            soft_at, hard_at = view.target, view.target - view.band
            past = soft_at - t
            view.hard = t <= hard_at
        view.soft = past >= 0
        view.past_by = past
        if view.hard:
            view.why = f"at its comfort-band edge {hard_at:.1f}°F"
        elif view.soft:
            view.why = f"at its target {soft_at:.1f}°F"
        return
    if view.push > 0:
        bound = tc.max_setpoint - view.band
        past = t - bound
    else:
        bound = tc.min_setpoint + view.band
        past = bound - t
    view.hard = view.soft = past >= 0
    view.past_by = past
    if view.hard:
        view.why = f"at the safety envelope {bound:.1f}°F"


class FanController:
    """Purge / circulation state machine for one thermostat (Issue #779)."""

    def __init__(self, engine: CycleEngine) -> None:
        self._engine = engine
        self._run: FanRun | None = None
        # HA has shown the commanded on mode at least once during this run.
        self._confirmed = False
        # The run was reloaded from the DB after a restart: confirmation is
        # re-derived from live state on the first available tick.
        self._loaded = False
        # The run started in developer mode, so its fan command was only
        # logged and the real fan was never touched.
        self._simulated = False
        # When each held vent was closed (in memory; a restart resets it).
        self._held_since: dict[str, datetime] = {}
        # Vents Plenum commanded open at the end of the cycle a purge follows.
        self._assume_open: frozenset[str] = frozenset()
        self._finished: FinishedCycle | None = None
        self._cycle_hvac_ran = False
        self._last_activity_at: datetime | None = None
        self._on_mode_hint = "on"
        # The fan switch the settings name (None = the thermostat's fan mode),
        # so observe() can count it reading on as fan activity.
        self._switch_hint: str | None = None
        # A restore that HA rejected: (mode to restore, the on mode it should
        # replace, the fan switch or None for the thermostat). Retried every
        # tick until it lands or the fan stops reading the on mode.
        self._pending_restore: tuple[str, str, str | None] | None = None
        self._restore_failures = 0
        # Last circulation gate announced in the event log (once per episode).
        self._announced_gate: str | None = None
        # Holds decided by the last comfort-protection pass and not yet
        # applied: vent id → (room id, room name, why).
        self._pending_holds: dict[str, tuple[str, str, str]] = {}
        # Lockout cooling (Issue #805). The lockout the last engine tick hit,
        # consumed by the next step; the open run's trial; when a failed trial
        # lets the next run start; the last skip reason announced in this
        # lockout episode; and the recent room temperatures the "trend before
        # the run" comes from. All in memory: a restart ends an open lockout
        # run and forgets the backoff.
        self._lockout: LockoutDemand | None = None
        self._trial: _LockoutTrial | None = None
        self._backoff_until: datetime | None = None
        self._lockout_announced: str | None = None
        self._temp_history: deque[tuple[datetime, dict[str, float]]] = deque()

    # ------------------------------------------------------------------
    # Small accessors
    # ------------------------------------------------------------------

    @property
    def _tid(self) -> str:
        return self._engine.thermostat_entity_id

    @property
    def run(self) -> FanRun | None:
        return self._run

    @property
    def last_activity_at(self) -> datetime | None:
        return self._last_activity_at

    def held_vent_ids(self) -> set[str]:
        return set(self._run.held_vents) if self._run else set()

    def status(self) -> FanRunStatus | None:
        run = self._run
        if run is None:
            return None
        return FanRunStatus(
            kind=run.kind,
            direction=run.direction,
            started_at=run.started_at,
            planned_end_at=run.planned_end_at,
            fan_mode=run.fan_mode_on,
            held_vents=list(run.held_vents),
            fan_entity_id=run.fan_entity_id,
        )

    def status_dict(self) -> dict | None:
        """``status()`` as JSON-ready primitives (WebSocket payload)."""
        s = self.status()
        if s is None:
            return None
        return {
            "kind": s.kind,
            "direction": s.direction,
            "started_at": s.started_at.isoformat(),
            "planned_end_at": s.planned_end_at.isoformat(),
            "fan_mode": s.fan_mode,
            "held_vents": s.held_vents,
            "fan_entity_id": s.fan_entity_id,
        }

    def _enabled(self) -> bool:
        fn = self._engine._get_enabled
        return fn() if fn else True

    def _vacation(self) -> bool:
        fn = self._engine._get_vacation_mode
        return fn() if fn else False

    def _engine_idle(self) -> bool:
        return self._engine.cycle_state.value == "idle"

    async def _log(self, level: str, message: str, details: dict | None = None) -> None:
        logger = self._engine._logger
        if logger:
            await logger.log(level, "fan", message, {"thermostat": self._tid, **(details or {})})

    # ------------------------------------------------------------------
    # Engine hooks
    # ------------------------------------------------------------------

    def observe(self, now: datetime | None = None) -> None:
        """Record fan activity from the live climate state (cheap, no I/O).

        Called before and after every engine tick. Activity is any running
        cycle, an open run, an ``hvac_action`` other than idle/off (the
        thermostat's own fan programs report ``fan``), or the fan already
        reading its on mode. Also notes whether the current cycle's HVAC ever
        actually ran, which a purge requires.
        """
        now = now or datetime.now(UTC)
        state = self._engine._ha.get_state(self._tid)
        attrs = (state or {}).get("attributes") or {}
        action = str(attrs.get("hvac_action") or "").lower()
        running = not self._engine_idle()
        if running and action in ("heating", "cooling"):
            self._cycle_hvac_ran = True
        on_mode = self._run.fan_mode_on if self._run else self._on_mode_hint
        switch = self._switch_hint
        if (
            running
            or self._run is not None
            or action not in _QUIET_ACTIONS
            or current_fan_mode(state) == on_mode
            or (switch is not None and switch_state(self._engine._ha.get_state(switch)) == "on")
        ):
            self._last_activity_at = now

    def note_cycle_finished(
        self,
        cycle_log: CycleLog | None,
        mode: str | None,
        reason: str,
        ended_at: datetime,
        reopened_vent_ids: frozenset[str] = frozenset(),
    ) -> None:
        """Called by ``_terminate_cycle`` / ``_abort_cycle`` as the cycle ends."""
        self._last_activity_at = ended_at
        if cycle_log is None:
            return
        self._finished = FinishedCycle(
            cycle_id=cycle_log.id,
            mode=mode,
            reason=reason,
            started_at=cycle_log.started_at,
            ended_at=ended_at,
            hvac_ran=self._cycle_hvac_ran,
            reopened_vent_ids=reopened_vent_ids,
        )
        self._cycle_hvac_ran = False

    def note_lockout(self, demand: LockoutDemand) -> None:
        """Called by the engine when the outdoor cooling lockout refuses a
        cooling cycle (Issue #805). The next ``step`` may start a lockout
        cooling run for ``demand.rooms``."""
        self._lockout = demand

    async def on_cycle_start(self, conn: aiosqlite.Connection) -> None:
        """A fresh cycle is about to start: end any run first, so the cycle's
        own vent logic starts from the normal all-open idle state."""
        self._cycle_hvac_ran = False
        self._finished = None
        if self._run is not None:
            await self._end(conn, "cycle starting", restore=True)

    async def force_end(self, conn: aiosqlite.Connection, reason: str) -> None:
        """System/dev toggle, vacation transition, database restore, thermostat
        removed (``CycleEngine.force_abort``): end the run and restore."""
        self._finished = None
        if self._run is not None:
            await self._end(conn, reason, restore=True)

    async def restore(self, conn: aiosqlite.Connection) -> None:
        """Startup: seed the idle clock from history and reload an open run."""
        try:
            cycle_end = await db.get_latest_cycle_end(conn, self._tid)
            fan_end = await db.get_latest_fan_run_end(conn, self._tid)
            open_runs = await db.get_open_fan_runs(conn, self._tid)
        except Exception:
            log.exception("Failed to restore fan-run state for %s", self._tid)
            return
        known = [t for t in (cycle_end, fan_end) if t is not None]
        if known:
            self._last_activity_at = max(known)
        if not open_runs:
            return
        run = open_runs[0]
        now = datetime.now(UTC)
        for stale in open_runs[1:]:
            await db.close_fan_run(conn, stale.id, now, "duplicate open run")
        self._run = run
        self._loaded = True
        self._confirmed = False
        self._simulated = self._engine._ha.dev_mode
        self._held_since = dict.fromkeys(run.held_vents, now)
        self._last_activity_at = now
        log.info("Resumed fan %s run %s for %s", run.kind, run.id, self._tid)

    # ------------------------------------------------------------------
    # Main step
    # ------------------------------------------------------------------

    async def step(self, conn: aiosqlite.Connection) -> None:
        """Run after every engine tick, whichever path the tick returned from."""
        now = datetime.now(UTC)
        self.observe(now)
        finished, self._finished = self._finished, None
        lockout, self._lockout = self._lockout, None
        if self._pending_restore is not None:
            await self._retry_restore()
        tc = await db.get_thermostat_config(conn, self._tid)
        if tc.fan_lockout_cooling_enabled:
            await self._record_temps(conn, now, tc.fan_lockout_cooling_check_min)
        else:
            self._temp_history.clear()
        if lockout is None:
            self._lockout_announced = None
        if self._run is not None:
            await self._supervise(conn, tc, now)
            return
        if not fan_configured(tc):
            self._announced_gate = None
            return
        state = self._engine._ha.get_state(self._tid)
        self._on_mode_hint = resolve_on_mode(tc, state) or "on"
        self._switch_hint = tc.fan_entity_id
        if finished is not None and await self._maybe_start_purge(conn, tc, state, finished, now):
            return
        if lockout is not None and await self._maybe_start_lockout(conn, tc, state, lockout, now):
            return
        await self._maybe_start_circulation(conn, tc, state, now)

    # ------------------------------------------------------------------
    # Starting runs
    # ------------------------------------------------------------------

    def _start_gate(self, tc: ThermostatConfig, state: dict | None) -> str | None:
        """Why a run may not start right now, or None. Shared by both kinds."""
        if not self._enabled():
            return "system disabled"
        if not self._engine_idle():
            return "cycle running"
        if not thermostat_available(state):
            return "thermostat unavailable"
        if (state or {}).get("state") == "off":
            return "thermostat is off"
        if tc.fan_entity_id:
            live = switch_state(self._engine._ha.get_state(tc.fan_entity_id))
            if live is None:
                return f"the fan switch {tc.fan_entity_id} is unavailable"
            if self._pending_restore is not None:
                return "fan restore pending"
            if live == "on":
                return "fan already on"
            return None
        on_mode = resolve_on_mode(tc, state)
        if on_mode is None:
            if tc.fan_on_mode:
                return f"the thermostat does not report fan mode {tc.fan_on_mode!r}"
            return "the thermostat reports no fan mode that runs the fan"
        if self._pending_restore is not None:
            return "fan restore pending"
        if current_fan_mode(state) == on_mode:
            return "fan already on"
        return None

    async def _maybe_start_purge(
        self,
        conn: aiosqlite.Connection,
        tc: ThermostatConfig,
        state: dict | None,
        finished: FinishedCycle,
        now: datetime,
    ) -> bool:
        if finished.reason not in PURGE_END_REASONS or finished.mode not in ("heating", "cooling"):
            return False
        minutes = tc.fan_purge_heat_min if finished.mode == "heating" else tc.fan_purge_cool_min
        if minutes <= 0:
            return False
        dev = self._engine._ha.dev_mode
        skip: str | None = None
        if (now - finished.ended_at).total_seconds() > PURGE_START_WINDOW_SEC:
            skip = "the cycle ended too long ago"
        elif (finished.ended_at - finished.started_at).total_seconds() < PURGE_MIN_CYCLE_SEC:
            skip = f"the cycle ran under {PURGE_MIN_CYCLE_SEC // 60} minutes"
        elif not finished.hvac_ran and not dev:
            skip = "the HVAC never reported heating or cooling during the cycle"
        elif finished.mode == "cooling":
            skip = self._humidity_block(tc, state)
        if skip is None:
            skip = self._start_gate(tc, state)
            if skip in ("system disabled", "cycle running"):
                return False
        direction = finished.mode
        if skip is None:
            self._assume_open = finished.reopened_vent_ids
            skip = await self._plan_holds(conn, tc, PURGE, direction)
        if skip is not None:
            self._assume_open = frozenset()
            await self._log(
                "info",
                f"Fan purge skipped on {self._tid} after the {direction} cycle — {skip}",
                {"kind": PURGE, "reason": skip, "cycle_id": finished.cycle_id},
            )
            return False
        note = None
        if (
            direction == "cooling"
            and tc.fan_purge_max_humidity is not None
            and self._humidity_reading(tc, state) == (None, None)
        ):
            note = (
                f"the thermostat reports no humidity, so the "
                f"{tc.fan_purge_max_humidity}% humidity limit was not applied"
            )
        await self._start(
            conn, tc, state, PURGE, minutes, now, direction, finished.cycle_id, note=note
        )
        return self._run is not None

    def _humidity_reading(
        self, tc: ThermostatConfig, state: dict | None
    ) -> tuple[float | None, str | None]:
        """Indoor humidity for the cooling purge's limit: ``(value, problem)``.

        The picked ``fan_humidity_entity_id`` wins; with none picked it is the
        thermostat's own ``current_humidity``. A picked sensor with no fresh
        reading (``sensor_stale_after_min``, the room sensors' rule) returns a
        ``problem`` that blocks the purge: a skipped purge costs a few minutes
        of fan, a purge in humid air puts the coil's water back in the house.
        ``(None, None)`` means there is nothing to read at all, so the limit
        cannot apply; the purge runs and its start event says so.
        """
        sensor_id = tc.fan_humidity_entity_id
        if sensor_id:
            value = self._engine._ha.get_numeric_state(
                sensor_id, max_age_min=self._engine._stale_after_min
            )
            if value is None:
                return None, f"the humidity sensor {sensor_id} has no fresh reading"
            return value, None
        return current_humidity(state), None

    def _humidity_block(self, tc: ThermostatConfig, state: dict | None) -> str | None:
        limit = tc.fan_purge_max_humidity
        if limit is None:
            return None
        humidity, problem = self._humidity_reading(tc, state)
        if problem is not None:
            return problem
        if humidity is not None and humidity >= limit:
            return f"indoor humidity {humidity:.0f}% is at or above the {limit}% limit"
        return None

    # ------------------------------------------------------------------
    # Lockout cooling (Issue #805)
    # ------------------------------------------------------------------

    async def _record_temps(
        self, conn: aiosqlite.Connection, now: datetime, check_min: int = 0
    ) -> None:
        """Keep recent effective room temperatures: LOCKOUT_HISTORY_SEC, or
        the rolling check window plus two minutes when that is longer."""
        temps: dict[str, float] = {}
        for room in await db.get_rooms_for_thermostat(conn, self._tid):
            avg = self._engine._get_avg_temp(room)
            if avg is not None:
                temps[room.id] = avg + room.temp_offset
        self._temp_history.append((now, temps))
        keep = max(LOCKOUT_HISTORY_SEC, check_min * 60 + 120)
        horizon = now - timedelta(seconds=keep)
        while self._temp_history and self._temp_history[0][0] < horizon:
            self._temp_history.popleft()

    def _pre_rate(self, room_id: str, temp_now: float, now: datetime) -> float | None:
        """°F per minute over the minutes before *now*; None without history."""
        for at, temps in self._temp_history:
            age = (now - at).total_seconds()
            if age > LOCKOUT_TREND_MAX_SEC:
                continue
            if age < LOCKOUT_TREND_MIN_SEC:
                return None
            if room_id in temps:
                return (temp_now - temps[room_id]) / (age / 60)
        return None

    def _lockout_gate(
        self, tc: ThermostatConfig, state: dict | None, demand: LockoutDemand, now: datetime
    ) -> str | None:
        """Why a lockout cooling run may not start now, or None."""
        gate = self._start_gate(tc, state)
        if gate is not None:
            return gate
        if not demand.rooms:
            return "no room with a reading is calling for cooling"
        warmest = max(temp for _room, temp, _target in demand.rooms.values())
        if demand.outside_temp >= warmest:
            # Lockout thresholds sit far below room temperatures, so this is
            # a sanity guard: a fan cannot help if it is not colder outside.
            return "it is not colder outside than the rooms calling for cooling"
        if self._backoff_until is not None and now < self._backoff_until:
            left = int((self._backoff_until - now).total_seconds() // 60) + 1
            return f"backing off for {left} more min after a run that did not cool"
        return None

    async def _maybe_start_lockout(
        self,
        conn: aiosqlite.Connection,
        tc: ThermostatConfig,
        state: dict | None,
        demand: LockoutDemand,
        now: datetime,
    ) -> bool:
        if not tc.fan_lockout_cooling_enabled:
            return False
        gate = self._lockout_gate(tc, state, demand, now)
        if gate is None:
            gate = await self._plan_holds(conn, tc, LOCKOUT, "cooling")
        if gate is not None:
            if gate not in _SILENT_GATES and gate != self._lockout_announced:
                await self._log(
                    "info",
                    f"Fan cooling skipped on {self._tid} while cooling is locked out — {gate}",
                    {"kind": LOCKOUT, "reason": gate},
                )
            self._lockout_announced = gate
            return False
        rooms = {
            room_id: _CallingRoom(
                room=room,
                target=target,
                start_temp=temp,
                pre_rate=self._pre_rate(room_id, temp, now),
            )
            for room_id, (room, temp, target) in demand.rooms.items()
        }
        self._trial = _LockoutTrial(
            rooms=rooms, outside_temp=demand.outside_temp, threshold=demand.threshold
        )
        listed = "; ".join(
            f"{c.room.name} {c.start_temp:.1f}°F (target {c.target:.1f}°F, "
            f"trend {_rate(c.pre_rate)})"
            for c in rooms.values()
        )
        note = (
            f"outdoor {demand.outside_temp:.1f}°F is below the {demand.threshold:.1f}°F "
            f"cooling lockout; {listed}"
        )
        await self._start(
            conn,
            tc,
            state,
            LOCKOUT,
            tc.fan_lockout_cooling_trial_min,
            now,
            "cooling",
            None,
            note=note,
            extra=self._trial_details(now),
        )
        if self._run is None:
            self._trial = None
            return False
        self._lockout_announced = None
        return True

    def _room_now(self, calling: _CallingRoom) -> float | None:
        avg = self._engine._get_avg_temp(calling.room)
        return None if avg is None else avg + calling.room.temp_offset

    def _trial_details(self, now: datetime) -> dict:
        """The lockout run's rooms as event-log details: temperatures, drops
        and rates (°F, °F per minute)."""
        trial = self._trial
        if trial is None:
            return {}
        run = self._run
        elapsed = (now - run.started_at).total_seconds() / 60 if run else 0.0
        rooms = []
        for room_id, c in trial.rooms.items():
            temp = self._room_now(c) if run else c.start_temp
            rate = (temp - c.start_temp) / elapsed if temp is not None and elapsed > 0 else None
            rooms.append(
                {
                    "room_id": room_id,
                    "room_name": c.room.name,
                    "target": c.target,
                    "start_temp": round(c.start_temp, 2),
                    "temp": None if temp is None else round(temp, 2),
                    "rate_before_per_min": None if c.pre_rate is None else round(c.pre_rate, 4),
                    "rate_per_min": None if rate is None else round(rate, 4),
                }
            )
        return {
            "outside_temp": trial.outside_temp,
            "cooling_lockout_below_f": trial.threshold,
            "minutes_run": round(elapsed, 1),
            "rooms": rooms,
        }

    async def _judge_trial(
        self, tc: ThermostatConfig, run: FanRun, trial: _LockoutTrial, now: datetime
    ) -> str | None:
        """At the end of the trial: None if the run goes on, else why it ends.

        The calling rooms, averaged, must have dropped by at least
        ``fan_lockout_cooling_min_drop`` since the run started. The trend from
        before the run is logged for comparison but does not decide.
        """
        elapsed = (now - run.started_at).total_seconds() / 60
        drops: list[float] = []
        rates: list[float] = []
        before: list[float] = []
        for c in trial.rooms.values():
            temp = self._room_now(c)
            if temp is None:
                continue
            drops.append(c.start_temp - temp)
            rates.append((temp - c.start_temp) / elapsed)
            if c.pre_rate is not None:
                before.append(c.pre_rate)
        drop, rate, rate_before = _mean(drops), _mean(rates), _mean(before)
        if drop is None or round(drop, 2) < tc.fan_lockout_cooling_min_drop:
            self._backoff_until = now + timedelta(minutes=tc.fan_lockout_cooling_backoff_min)
            if drop is None:
                return "not cooling: no room it was cooling has a reading"
            return (
                f"not cooling: the rooms dropped {drop:.2f}°F in {elapsed:.0f} min, less "
                f"than {tc.fan_lockout_cooling_min_drop:.2f}°F"
            )
        trial.passed = True
        run.planned_end_at = now + timedelta(minutes=tc.fan_lockout_cooling_check_min)
        await self._log(
            "info",
            f"Fan cooling on {self._tid} is working — the rooms dropped {drop:.2f}°F in "
            f"{elapsed:.0f} min ({_rate(rate)} with the fan on, {_rate(rate_before)} "
            f"before); running on until they reach target or drop less than "
            f"{tc.fan_lockout_cooling_min_drop:.2f}°F in "
            f"{tc.fan_lockout_cooling_check_min} min",
            {"kind": LOCKOUT, **self._trial_details(now)},
        )
        return None

    def _temps_ago(self, minutes: int, now: datetime) -> dict[str, float] | None:
        """The newest recorded room temperatures at least *minutes* old (less
        LOCKOUT_WINDOW_SLACK_SEC); None when the history is not that long."""
        cutoff = now - timedelta(seconds=minutes * 60 - LOCKOUT_WINDOW_SLACK_SEC)
        found = None
        for at, temps in self._temp_history:
            if at > cutoff:
                break
            found = temps
        return found

    def _judge_window(
        self, tc: ThermostatConfig, trial: _LockoutTrial, now: datetime
    ) -> str | None:
        """Every tick after the trial: None to go on, else why the run ends.

        Rolling window: each room still above its target is compared with its
        temperature ``fan_lockout_cooling_check_min`` ago. The run has leveled
        out when they, averaged, dropped less than
        ``fan_lockout_cooling_min_drop`` over that window.
        """
        minutes = tc.fan_lockout_cooling_check_min
        then = self._temps_ago(minutes, now)
        if then is None:
            return None  # history shorter than the window (changed setting)
        drops: list[float] = []
        for room_id, c in trial.rooms.items():
            temp = self._room_now(c)
            before = then.get(room_id)
            if temp is None or before is None or temp <= c.target:
                continue
            drops.append(before - temp)
        drop = _mean(drops)
        if drop is None:
            return "leveled out: no room still cooling has a reading"
        if round(drop, 2) < tc.fan_lockout_cooling_min_drop:
            return (
                f"leveled out: the rooms dropped {drop:.2f}°F in the last {minutes} min, "
                f"less than {tc.fan_lockout_cooling_min_drop:.2f}°F"
            )
        return None

    def _warming(self, trial: _LockoutTrial, temps: list[float | None]) -> str | None:
        """Track each room's lowest reading; name the first room still above
        its target that has risen LOCKOUT_RISE_F above it."""
        for t, c in zip(temps, trial.rooms.values(), strict=True):
            if t is None:
                continue
            c.lowest = min(c.lowest, t)
            if t > c.target and round(t - c.lowest, 2) >= LOCKOUT_RISE_F:
                return (
                    f"warming: {c.room.name} rose {t - c.lowest:.2f}°F from its lowest "
                    f"{c.lowest:.1f}°F"
                )
        return None

    async def _lockout_end_reason(
        self, conn: aiosqlite.Connection, tc: ThermostatConfig, run: FanRun, now: datetime
    ) -> str | None:
        trial = self._trial
        if trial is None:
            # The trial lives in memory, so a restart cannot judge this run.
            return "Plenum restarted during the run"
        # The run stands in for a cycle only while the lockout refuses one.
        # Lifted with rooms still calling, the engine starts the cycle this
        # tick (which ends the run first); lifted with none calling, the run
        # ends here and the rooms wait for the AC like any other time.
        state, outside = await self._engine._cooling_lockout_state(conn, tc)
        if state != "locked_out":
            if outside is None:
                return "the cooling lockout lifted: no outdoor reading"
            return f"the cooling lockout lifted: outdoor {outside:.1f}°F"
        temps = [self._room_now(c) for c in trial.rooms.values()]
        if all(
            t is not None and t <= c.target
            for t, c in zip(temps, trial.rooms.values(), strict=True)
        ):
            return "the rooms reached their targets"
        warming = self._warming(trial, temps)
        if warming is not None:
            self._backoff_until = now + timedelta(minutes=tc.fan_lockout_cooling_backoff_min)
            return warming
        if not trial.passed:
            run.planned_end_at = run.started_at + timedelta(
                minutes=tc.fan_lockout_cooling_trial_min
            )
            if now < run.planned_end_at:
                return None
            return await self._judge_trial(tc, run, trial, now)
        # Past the trial the end moves: at least one more window from now.
        run.planned_end_at = now + timedelta(minutes=tc.fan_lockout_cooling_check_min)
        return self._judge_window(tc, trial, now)

    def _circulation_gate(self, tc: ThermostatConfig, state: dict | None) -> str | None:
        gate = self._start_gate(tc, state)
        if gate is not None:
            return gate
        if self._vacation() and not tc.fan_circulation_in_vacation:
            return "vacation mode"
        if in_quiet_hours(
            tc.fan_circulation_quiet_start, tc.fan_circulation_quiet_end, tz.now_local()
        ):
            return "quiet hours"
        return None

    async def _maybe_start_circulation(
        self,
        conn: aiosqlite.Connection,
        tc: ThermostatConfig,
        state: dict | None,
        now: datetime,
    ) -> None:
        if tc.fan_circulation_min <= 0:
            return
        if self._last_activity_at is None:
            # First look since startup with no history: start the idle clock.
            self._last_activity_at = now
            return
        idle = now - self._last_activity_at
        if idle < timedelta(minutes=tc.fan_circulation_idle_min):
            return
        gate = self._circulation_gate(tc, state)
        if gate is None:
            gate = await self._plan_holds(conn, tc, CIRCULATION, None)
        if gate is not None:
            if gate not in _SILENT_GATES and gate != self._announced_gate:
                await self._log(
                    "info",
                    f"Fan circulation is due on {self._tid} but waiting — {gate}",
                    {"kind": CIRCULATION, "reason": gate},
                )
            self._announced_gate = gate
            return
        idle_min = int(idle.total_seconds() // 60)
        await self._start(
            conn, tc, state, CIRCULATION, tc.fan_circulation_min, now, None, None, idle_min
        )

    async def _start(
        self,
        conn: aiosqlite.Connection,
        tc: ThermostatConfig,
        state: dict | None,
        kind: str,
        minutes: int,
        now: datetime,
        direction: str | None,
        cycle_id: str | None,
        idle_min: int | None = None,
        note: str | None = None,
        extra: dict | None = None,
    ) -> None:
        switch = tc.fan_entity_id
        before: str | None
        if switch:
            on_mode: str | None = "on"
            before = switch_state(self._engine._ha.get_state(switch))
        else:
            on_mode = resolve_on_mode(tc, state)
            before = current_fan_mode(state)
        assert on_mode is not None  # _start_gate guarantees it
        run = FanRun(
            id=new_id(),
            thermostat_entity_id=self._tid,
            kind=kind,
            started_at=now,
            planned_end_at=now + timedelta(minutes=minutes),
            fan_mode_on=on_mode,
            fan_mode_before=before,
            cycle_id=cycle_id,
            direction=direction,
            fan_entity_id=switch,
        )
        # Persist BEFORE commanding: a crash between the two then leaves a
        # record a restart can clean up, never a fan on with no record.
        await db.insert_fan_run(conn, run)
        try:
            await self._command(switch, on_mode)
        except Exception:
            log.exception("Failed to turn on the fan for %s", self._tid)
            await db.close_fan_run(conn, run.id, datetime.now(UTC), "command failed")
            self._assume_open = frozenset()
            self._pending_holds = {}
            refused = (
                f"could not turn on {switch}" if switch else f"rejected the fan mode {on_mode!r}"
            )
            await self._log(
                "error",
                f"Fan {_label(kind)} on {self._tid} could not start — Home Assistant {refused}",
                {
                    "kind": kind,
                    "fan_mode": on_mode,
                    **({"fan_entity_id": switch} if switch else {}),
                },
            )
            return
        self._run = run
        self._confirmed = False
        self._loaded = False
        self._simulated = self._engine._ha.dev_mode
        self._announced_gate = None
        self._last_activity_at = now
        held_rooms = await self._apply_pending_holds(conn)
        if kind == PURGE:
            what = f"after the {direction} cycle"
        elif kind == LOCKOUT:
            what = "in place of a cooling cycle the outdoor lockout refused"
        else:
            what = f"after the fan sat idle {idle_min} min"
        fan = f"{switch} on" if switch else f"fan {on_mode}"
        length = (
            f"{minutes} min, longer while the rooms keep cooling"
            if kind == LOCKOUT
            else f"{minutes} min"
        )
        await self._log(
            "info",
            f"Fan {_label(kind)} started on {self._tid} {what} — {fan} for {length}"
            + (f"; {note}" if note else ""),
            {
                "kind": kind,
                "direction": direction,
                "minutes": minutes,
                "fan_mode": on_mode,
                "fan_mode_before": run.fan_mode_before,
                "cycle_id": cycle_id,
                "held_vents": list(run.held_vents),
                "held_rooms": held_rooms,
                **({"fan_entity_id": switch} if switch else {}),
                **({"note": note} if note else {}),
                **(extra or {}),
            },
        )
        await self._engine._maybe_broadcast()

    # ------------------------------------------------------------------
    # Supervising a run
    # ------------------------------------------------------------------

    def _current_minutes(self, tc: ThermostatConfig, run: FanRun) -> int:
        if run.kind == CIRCULATION:
            return tc.fan_circulation_min
        if run.kind == LOCKOUT:
            return tc.fan_lockout_cooling_trial_min if tc.fan_lockout_cooling_enabled else 0
        return tc.fan_purge_heat_min if run.direction == "heating" else tc.fan_purge_cool_min

    def _end_reason(
        self, tc: ThermostatConfig, run: FanRun, state: dict | None, now: datetime
    ) -> str | None:
        if not self._enabled():
            return "system disabled"
        if not self._engine_idle():
            return "cycle running"
        if (state or {}).get("state") == "off":
            return "thermostat turned off"
        if (tc.fan_entity_id or None) != run.fan_entity_id:
            return "fan switch setting changed"
        if run.fan_entity_id is None and tc.fan_on_mode and tc.fan_on_mode != run.fan_mode_on:
            return "fan mode setting changed"
        minutes = self._current_minutes(tc, run)
        if minutes <= 0:
            return "turned off in settings"
        if run.kind == LOCKOUT:
            # Its timing (trial, then check windows) is _lockout_end_reason's.
            return self._held_too_long(tc, run, now)
        run.planned_end_at = run.started_at + timedelta(minutes=minutes)
        if now >= run.planned_end_at:
            return "completed"
        if run.kind == PURGE and run.direction == "cooling":
            humid = self._humidity_block(tc, state)
            if humid is not None:
                return humid
        if run.kind == CIRCULATION:
            if self._vacation() and not tc.fan_circulation_in_vacation:
                return "vacation mode"
            if in_quiet_hours(
                tc.fan_circulation_quiet_start, tc.fan_circulation_quiet_end, tz.now_local()
            ):
                return "quiet hours"
        return self._held_too_long(tc, run, now)

    def _held_too_long(self, tc: ThermostatConfig, run: FanRun, now: datetime) -> str | None:
        """The closed-vent watchdog (``max_vent_closed_min``) for held vents."""
        if tc.max_vent_closed_min <= 0:
            return None
        limit = timedelta(minutes=tc.max_vent_closed_min)
        for vid in run.held_vents:
            if now - self._held_since.get(vid, now) >= limit:
                return f"vent {vid} reached max_vent_closed_min"
        return None

    async def _supervise(
        self, conn: aiosqlite.Connection, tc: ThermostatConfig, now: datetime
    ) -> None:
        run = self._run
        assert run is not None
        state = self._engine._ha.get_state(self._tid)
        switch = run.fan_entity_id
        live = (
            switch_state(self._engine._ha.get_state(switch)) if switch else current_fan_mode(state)
        )
        if (live is None) if switch else not thermostat_available(state):
            # Nothing can be commanded or confirmed, so the run is kept — but
            # never past its planned end or the closed-vent watchdog: held
            # vents re-open on time, and the fan restore waits for the
            # thermostat (or the fan switch) to come back.
            reason = self._held_too_long(tc, run, now)
            if reason is None and now >= run.planned_end_at:
                where = switch or "the thermostat"
                reason = f"completed while {where} was unavailable"
            if reason is not None:
                await self._end(conn, reason, restore=True, defer_restore=True)
            return
        if not self._engine._ha.dev_mode:
            if self._confirmed:
                if live != run.fan_mode_on:
                    await self._end(conn, "manual override", restore=False)
                    return
            elif live == run.fan_mode_on:
                self._confirmed = True
                self._loaded = False
            elif self._loaded:
                await self._end(conn, "fan not on after restart", restore=False)
                return
            elif (now - run.started_at).total_seconds() >= CONFIRM_GRACE_SEC:
                await self._end(conn, "not confirmed", restore=True)
                return
        reason = self._end_reason(tc, run, state, now)
        if reason is None and run.kind == LOCKOUT:
            reason = await self._lockout_end_reason(conn, tc, run, now)
        if reason is not None:
            await self._end(conn, reason, restore=True)
            return
        infeasible = await self._plan_holds(conn, tc, run.kind, run.direction)
        if infeasible is not None:
            await self._end(conn, f"protection infeasible: {infeasible}", restore=True)
            return
        await self._apply_pending_holds(conn)

    # ------------------------------------------------------------------
    # Comfort protection
    # ------------------------------------------------------------------

    async def _room_views(
        self, conn: aiosqlite.Connection, tc: ThermostatConfig, kind: str, direction: str | None
    ) -> list[_RoomView]:
        rooms = await db.get_rooms_for_thermostat(conn, self._tid)
        triggers = {}
        if not self._vacation():
            # During vacation schedules, presence and holds are paused, so no
            # room has a target — every room is judged against the envelope.
            triggers = {ar.room.id: ar for ar in await get_active_rooms(conn, self._tid)}
        views: list[_RoomView] = []
        for room in rooms:
            avg = self._engine._get_avg_temp(room)
            view = _RoomView(
                room=room,
                vents=await db.get_room_vents(conn, room.id),
                temp=None if avg is None else avg + room.temp_offset,
            )
            ar = triggers.get(room.id)
            if ar is not None:
                view.target = ar.target_temp
                view.band = _effective_deadband(room, tc.deadband, ar.deadband_override)
            else:
                view.band = _effective_deadband(room, tc.deadband)
            views.append(view)
        if kind != CIRCULATION:
            push = 1 if direction == "heating" else -1
            for view in views:
                view.push = push if view.temp is not None else 0
        else:
            temps = [v.temp for v in views if v.temp is not None]
            mean = sum(temps) / len(temps) if temps else 0.0
            for view in views:
                if view.temp is None:
                    continue
                if view.temp < mean - MIX_DEAD_ZONE_F:
                    view.push = 1
                elif view.temp > mean + MIX_DEAD_ZONE_F:
                    view.push = -1
        for view in views:
            judge_room(view, tc)
        return views

    def _counts_open(self, vent: RoomVent) -> bool:
        return vent.entity_id in self._assume_open or self._engine._vent._is_open(vent)

    async def _plan_holds(
        self,
        conn: aiosqlite.Connection,
        tc: ThermostatConfig,
        kind: str,
        direction: str | None,
    ) -> str | None:
        """Decide which rooms' vents to hold closed; None if the run may go on.

        Fills ``self._pending_holds``; ``_apply_pending_holds`` closes them once
        the run is committed. Returns why the run cannot go on when a room at
        its hard limit cannot be held (no smart vents, or the airflow floor).
        Rooms at only their soft limit that cannot be held stay open — they
        are still inside their comfort band.
        """
        self._pending_holds = {}
        views = await self._room_views(conn, tc, kind, direction)
        held = self.held_vent_ids()
        all_vents = [v for view in views for v in view.vents]
        required = required_open_vents(tc, len(all_vents))
        open_now = sum(1 for v in all_vents if v.entity_id not in held and self._counts_open(v))
        candidates = [
            view
            for view in views
            if (view.hard or view.soft)
            and not (view.vents and {v.entity_id for v in view.vents} <= held)
        ]
        # Hard limits first (they must be held), then whoever is furthest past.
        candidates.sort(key=lambda v: (not v.hard, -v.past_by, v.room.id))
        for view in candidates:
            if not view.vents:
                if view.hard:
                    return f"{view.room.name} is {view.why} and has no smart vents to close"
                continue
            to_close = [v for v in view.vents if v.entity_id not in held]
            closing_open = sum(1 for v in to_close if self._counts_open(v))
            if open_now - closing_open < required:
                if view.hard:
                    return (
                        f"{view.room.name} is {view.why} and closing its vents would breach "
                        f"the airflow floor ({required} must stay open)"
                    )
                continue
            open_now -= closing_open
            for vent in to_close:
                self._pending_holds[vent.entity_id] = (view.room.id, view.room.name, view.why)
        return None

    async def _apply_pending_holds(self, conn: aiosqlite.Connection) -> list[str]:
        """Close the vents the last protection pass decided to hold.

        Returns the names of the rooms newly held.
        """
        run = self._run
        pending, self._pending_holds = self._pending_holds, {}
        if run is None:
            return []
        new = {vid: note for vid, note in pending.items() if vid not in run.held_vents}
        if not new:
            return []
        run.held_vents = sorted(set(run.held_vents) | set(new))
        # Persist BEFORE closing, so a crash leaves a record of what to re-open.
        await db.update_fan_run_held_vents(conn, run.id, run.held_vents)
        now = datetime.now(UTC)
        for vid in new:
            self._held_since.setdefault(vid, now)
        vents = [v for v in await self._engine._get_all_zone_vents(conn) if v.entity_id in new]
        await self._engine._vent.force_close_vents(vents)
        by_room: dict[str, tuple[str, str, list[str]]] = {}
        for vid, (room_id, name, why) in sorted(new.items()):
            by_room.setdefault(room_id, (name, why, []))[2].append(vid)
        for room_id, (name, why, ids) in by_room.items():
            await self._log(
                "info",
                f"Holding vents closed in {name} during the fan {_label(run.kind)} "
                f"— the room is {why}",
                {"room_id": room_id, "entity_ids": ids, "kind": run.kind},
            )
        await self._engine._maybe_broadcast()
        return [name for name, _why, _ids in by_room.values()]

    # ------------------------------------------------------------------
    # Ending runs
    # ------------------------------------------------------------------

    async def _end(
        self,
        conn: aiosqlite.Connection,
        reason: str,
        *,
        restore: bool,
        defer_restore: bool = False,
    ) -> None:
        """Close the run, put the fan back and re-open the held vents.

        ``restore=False`` leaves the fan as it is (someone else changed it).
        ``defer_restore`` queues the restore instead of commanding it now, for
        a thermostat that is unavailable: ``_retry_restore`` sends it once the
        thermostat is back and still reads the on mode.
        """
        run = self._run
        if run is None:
            return
        now = datetime.now(UTC)
        lockout_details = self._trial_details(now) if run.kind == LOCKOUT else {}
        self._trial = None
        simulated = self._simulated and not self._engine._ha.dev_mode
        if simulated:
            # Developer mode intercepted this run's command and has since been
            # switched off: a restore now would be the run's only real write.
            restore = False
        self._run = None
        self._confirmed = False
        self._loaded = False
        self._simulated = False
        self._assume_open = frozenset()
        self._pending_holds = {}
        self._last_activity_at = now
        try:
            await db.close_fan_run(conn, run.id, now, reason)
        except Exception:
            log.exception("Failed to close fan run %s for %s", run.id, self._tid)
        restored: str | None = None
        deferred: str | None = None
        if restore and defer_restore:
            deferred = self._restore_target(run)
            if deferred is not None:
                self._pending_restore = (deferred, run.fan_mode_on, run.fan_entity_id)
                self._restore_failures = 0
        elif restore:
            restored = await self._restore_fan(run)
        if run.held_vents:
            held = set(run.held_vents)
            try:
                vents = [
                    v for v in await self._engine._get_all_zone_vents(conn) if v.entity_id in held
                ]
                await self._engine._vent.open_room_vents(vents)
            except Exception:
                log.exception("Failed to re-open vents held by fan run %s", run.id)
        self._held_since = {}
        switch = run.fan_entity_id
        if simulated:
            outcome = "simulated in developer mode, so the fan is left as it is"
        elif not restore:
            outcome = "fan left as it is"
        elif restored is not None:
            outcome = f"{switch} turned {restored}" if switch else f"fan restored to {restored}"
        elif deferred is not None:
            outcome = (
                f"{switch} is turned {deferred} once it is available"
                if switch
                else f"the fan goes back to {deferred} once the thermostat is available"
            )
        elif self._pending_restore is not None:
            target = self._pending_restore[0]
            outcome = (
                f"turning {switch} {target} failed; retrying"
                if switch
                else f"restoring the fan to {target} failed; retrying"
            )
        else:
            outcome = "no fan mode to restore"
        summary = ""
        if lockout_details:
            summary = "; " + "; ".join(
                f"{r['room_name']} {r['start_temp']:.1f}→"
                + ("?" if r["temp"] is None else f"{r['temp']:.1f}")
                + f"°F ({_rate(r['rate_per_min'])}, before {_rate(r['rate_before_per_min'])})"
                for r in lockout_details["rooms"]
            )
        await self._log(
            "info",
            f"Fan {_label(run.kind)} ended on {self._tid} — {reason}; {outcome}{summary}",
            {
                "kind": run.kind,
                "reason": reason,
                "restored_fan_mode": restored,
                "held_vents": list(run.held_vents),
                "started_at": run.started_at.isoformat(),
                **lockout_details,
            },
        )
        await self._engine._maybe_broadcast()

    def _restore_target(self, run: FanRun) -> str | None:
        """What a run's end puts the fan back to. A fan switch goes back off:
        a run only starts while it reads off."""
        if run.fan_entity_id:
            return "off"
        return restore_mode_for(run, self._engine._ha.get_state(self._tid))

    async def _command(self, switch: str | None, mode: str) -> None:
        """Put the fan in ``mode``: the fan switch on or off, else the
        thermostat's fan mode."""
        if switch:
            await self._engine._ha.set_switch(switch, mode == "on")
        else:
            await self._engine._ha.set_thermostat_fan_mode(self._tid, mode)

    async def _restore_fan(self, run: FanRun) -> str | None:
        target = self._restore_target(run)
        if target is None:
            log.warning("Fan run %s on %s: no fan mode known to restore", run.id, self._tid)
            return None
        switch = run.fan_entity_id
        try:
            await self._command(switch, target)
        except Exception:
            log.exception("Failed to restore fan mode %s on %s", target, self._tid)
            self._pending_restore = (target, run.fan_mode_on, switch)
            self._restore_failures = 1
            await self._log(
                "error",
                f"Could not turn {switch} {target} — retrying every minute"
                if switch
                else f"Could not restore the fan on {self._tid} to {target!r} — retrying every minute",
                {"fan_mode": target, **({"fan_entity_id": switch} if switch else {})},
            )
            return None
        return target

    async def _retry_restore(self) -> None:
        pending = self._pending_restore
        assert pending is not None
        target, on_mode, switch = pending
        if switch:
            live = switch_state(self._engine._ha.get_state(switch))
            if live is None:
                return
        else:
            state = self._engine._ha.get_state(self._tid)
            if not thermostat_available(state):
                return
            live = current_fan_mode(state)
        if live != on_mode:
            # The fan is no longer in the on mode (someone changed it, or the
            # earlier command landed late) — nothing left to undo.
            self._pending_restore = None
            return
        try:
            await self._command(switch, target)
        except Exception:
            self._restore_failures += 1
            if self._restore_failures % RESTORE_LOG_EVERY == 0:
                log.exception("Fan restore still failing on %s", self._tid)
                await self._log(
                    "error",
                    f"Still cannot turn {switch} {target} after {self._restore_failures} attempts"
                    if switch
                    else f"Still cannot restore the fan on {self._tid} to {target!r} "
                    f"after {self._restore_failures} attempts",
                    {"fan_mode": target, "attempts": self._restore_failures},
                )
            return
        attempts = self._restore_failures + 1
        tail = f" after {attempts} attempts" if attempts > 1 else ""
        await self._log(
            "info",
            f"{switch} turned {target}{tail}"
            if switch
            else f"Fan on {self._tid} restored to {target!r}{tail}",
            {"fan_mode": target, "attempts": attempts},
        )
        self._pending_restore = None
        self._restore_failures = 0
