# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deterministic room physics for the adaptive vent control scenarios (#808).

The simulator drives the REAL ``CycleEngine`` against ``FakeHomeAssistant``:
each simulated minute the test ticks the scheduler, the simulator reads what
the engine commanded (vent states, thermostat mode/setpoint, fan mode), moves
every room's true temperature by one minute of physics, advances the fake
clock by one minute and publishes the new sensor readings.

Physics per room and cycle type (all °F, every rate a DELTA):

- **delay**: minutes with the vent open while the compressor runs before the
  room starts to move;
- **open rate**: °F/min toward the cycle's direction with the vent open, by
  the number of OTHER open vents (0, 1, 2+);
- **carry-over**: °F the room keeps moving after it stops receiving
  conditioned air (vent closed, or the compressor stopped), spread evenly over
  ``CARRY_OVER_WINDOW_MIN`` minutes. It happens even if the cycle ends;
- **leak**: °F/min toward the cycle's direction past a closed vent while the
  compressor runs, and for every room while a fan-only run (post-cycle purge
  or circulation) moves air over the still-conditioned coil;
- **idle drift**: always, ``idle_k × (outside − room)`` °F per hour.

The same ``Fitted`` values build the ``RoomThermalModel`` a scenario seeds, so
a "ready" model describes exactly the physics the room follows (a scenario can
still hand the model different numbers, see ``HouseSim.seed_models``).

Time: ``FakeClock.install`` replaces the ``datetime`` name in every loaded
``backend.*`` module with a subclass whose ``now()`` reads the fake clock, so
the engine, the DB helpers, the schedule matcher and the fake HA's sensor
freshness all agree on "now". No real sleeps happen.
"""

from __future__ import annotations

import importlib
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

import pytest

from backend.adaptive.constants import CARRY_OVER_WINDOW_MIN, OTHER_VENT_BUCKETS
from backend.adaptive.thermal import CycleType, Fitted, RoomThermalModel

__all__ = [
    "CyclePhysics",
    "FakeClock",
    "HouseSim",
    "RoomPhysics",
    "SimRoom",
    "fitted_line",
]


# ----------------------------------------------------------------------
# Fake clock
# ----------------------------------------------------------------------


# Imported before patching so the clock reaches them even when a test installs
# it before the app is built; any other loaded backend module is patched too.
_CLOCKED_MODULES = (
    "backend.db",
    "backend.scheduler",
    "backend.tz",
    "backend.engine.cycle_engine",
    "backend.engine.fan_controller",
    "backend.engine.room_manager",
    "backend.engine.vent_controller",
)


_FAKE_HA_MODULE = "backend.tests.integration.fake_ha"


class FakeClock:
    """A settable UTC clock that ``datetime.now()`` reads once installed."""

    def __init__(self, start: datetime) -> None:
        if start.tzinfo is None:
            raise ValueError("FakeClock needs an aware start time")
        self.now = start.astimezone(UTC)

    def advance(self, minutes: float = 1.0) -> None:
        self.now = self.now + timedelta(minutes=minutes)

    def datetime_class(self) -> type[datetime]:
        clock = self

        class ClockedDatetime(datetime):
            @classmethod
            def now(cls, tz: tzinfo | None = None) -> datetime:  # type: ignore[override]
                if tz is None:
                    # Naive local wall clock, as the real datetime.now() gives.
                    return clock.now.astimezone().replace(tzinfo=None)
                return clock.now.astimezone(tz)

        return ClockedDatetime

    def install(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        """Point every loaded ``backend.*`` module's ``datetime`` at this clock.

        Returns the patched module names (for the unit tests). Test modules,
        this one included, keep the real class; the fake HA is the exception,
        because its sensor-freshness check must read the fake clock.
        """
        for name in _CLOCKED_MODULES:
            importlib.import_module(name)
        cls = self.datetime_class()
        patched: list[str] = []
        for name, mod in list(sys.modules.items()):
            if not name.startswith("backend."):
                continue
            if name.startswith("backend.tests.") and name != _FAKE_HA_MODULE:
                continue
            if getattr(mod, "datetime", None) is datetime:
                monkeypatch.setattr(mod, "datetime", cls)
                patched.append(name)
        return patched


# ----------------------------------------------------------------------
# Physics description
# ----------------------------------------------------------------------


def fitted_line(at_a: tuple[float, float], at_b: tuple[float, float]) -> Fitted:
    """A ``Fitted`` straight line through two (outside gap, value) points.

    The median (used when there is no outside reading) is the midpoint value.
    """
    (ga, va), (gb, vb) = at_a, at_b
    slope = (vb - va) / (gb - ga)
    intercept = va - slope * ga
    return Fitted(median=(va + vb) / 2, slope=slope, intercept=intercept, points=40)


def _const(value: float) -> Fitted:
    return Fitted(median=value, points=40)


@dataclass(frozen=True)
class CyclePhysics:
    """How a room responds to one cycle type. Every value toward target."""

    delay_min: float
    open_rate: dict[int, Fitted]
    carry_over: Fitted
    leak: Fitted

    @classmethod
    def simple(
        cls,
        *,
        delay_min: float,
        open_rate: tuple[float, float, float],
        carry_over: float | Fitted,
        leak: float | Fitted,
    ) -> CyclePhysics:
        return cls(
            delay_min=delay_min,
            open_rate={b: _const(r) for b, r in zip(OTHER_VENT_BUCKETS, open_rate, strict=True)},
            carry_over=carry_over if isinstance(carry_over, Fitted) else _const(carry_over),
            leak=leak if isinstance(leak, Fitted) else _const(leak),
        )

    def rate(self, other_open_vents: int, outside_gap: float) -> float:
        bucket = min(max(other_open_vents, 0), max(OTHER_VENT_BUCKETS))
        return self.open_rate[bucket].value(outside_gap)


@dataclass(frozen=True)
class RoomPhysics:
    """One simulated room: its name, entities and physics."""

    name: str
    idle_k: float  # °F per hour per °F of (outside − room)
    heat: CyclePhysics
    cool: CyclePhysics
    # The sensor reads true + sensor_error; a room whose temp_offset is
    # -sensor_error is corrected back to the true temperature.
    sensor_error: float = 0.0

    @property
    def slug(self) -> str:
        return self.name.lower().replace(" ", "_")

    @property
    def sensor(self) -> str:
        return f"sensor.{self.slug}_temp"

    @property
    def vent(self) -> str:
        return f"cover.{self.slug}_vent"

    def for_cycle(self, cycle_type: CycleType) -> CyclePhysics:
        return self.heat if cycle_type is CycleType.HEAT else self.cool

    def model(
        self,
        room_id: str,
        cycle_type: CycleType,
        *,
        ready: bool = True,
        cycles_used: int = 24,
        days_used: float = 21.0,
    ) -> RoomThermalModel:
        """The learned model that matches this room's physics."""
        cp = self.for_cycle(cycle_type)
        return RoomThermalModel(
            room_id=room_id,
            cycle_type=cycle_type,
            delay_min=cp.delay_min,
            open_rate=dict(cp.open_rate),
            carry_over=cp.carry_over,
            leak=cp.leak,
            idle_drift=Fitted(median=0.0, slope=self.idle_k, intercept=0.0, points=200),
            cycles_used=cycles_used,
            days_used=days_used,
            ready=ready,
            fitted_at=None,
        )


# ----------------------------------------------------------------------
# Simulation state
# ----------------------------------------------------------------------


@dataclass
class SimRoom:
    physics: RoomPhysics
    temp: float  # true temperature, °F
    target: float | None = None  # None: no schedule, the room stays out
    room_id: str = ""
    open_minutes: float = 0.0  # minutes with vent open and compressor running
    receiving: bool = False  # past its delay, getting conditioned air
    # Pending carry-over: [minutes left, °F per minute (signed)].
    carry: list[list[float]] = field(default_factory=list)

    @property
    def sensor_reading(self) -> float:
        return round(self.temp + self.physics.sensor_error, 1)


@dataclass
class Minute:
    """One recorded simulated minute (state AFTER that minute's tick)."""

    minute: int
    temps: dict[str, float]  # true temps by room name, before the physics step
    readings: dict[str, float]  # sensor readings the tick saw
    vents: dict[str, bool]  # vent open, by room name, after the tick
    blower: str  # "cycle" | "fan" | "off" during the physics step
    cycle_running: bool
    cycle_mode: str | None  # the engine's "cooling" / "heating" while running
    active_rooms: tuple[str, ...]  # room names in the engine's cycle
    calls: list[dict[str, Any]]  # HA service calls made by this tick


class HouseSim:
    """Rooms on one thermostat, with an outside temperature.

    ``outside_available=False`` keeps the physics using ``outside_temp`` but
    reports the outside sensor as ``unavailable`` to the engine.
    """

    OUTSIDE_SENSOR = "sensor.outside_temp"

    def __init__(
        self,
        ha: Any,
        clock: FakeClock,
        rooms: list[SimRoom],
        *,
        thermostat: str,
        outside_temp: float,
        outside_available: bool = True,
    ) -> None:
        self.ha = ha
        self.clock = clock
        self.rooms = rooms
        self.thermostat = thermostat
        self.outside_temp = outside_temp
        self.outside_available = outside_available
        self.last_direction: int | None = None  # +1 heat, -1 cool
        self.last_cycle_type: CycleType | None = None
        self.minute = 0
        self.history: list[Minute] = []

    # -- lookup ---------------------------------------------------------

    def room(self, name: str) -> SimRoom:
        for r in self.rooms:
            if r.physics.name == name:
                return r
        raise KeyError(name)

    def vent_open(self, room: SimRoom) -> bool:
        state = self.ha.get_state(room.physics.vent)
        return bool(state) and state.get("state") == "open"

    # -- HA publishing ----------------------------------------------------

    def thermostat_ambient(self) -> float:
        return round(sum(r.temp for r in self.rooms) / len(self.rooms), 1)

    def seed(self, hvac_mode: str) -> None:
        """Seed every entity before the first tick (vents rest open)."""
        ambient = self.thermostat_ambient()
        self.ha.seed_state(
            self.thermostat,
            hvac_mode,
            {
                "current_temperature": ambient,
                "temperature": ambient,
                "hvac_action": "idle",
                "fan_modes": ["on", "auto"],
                "fan_mode": "auto",
            },
        )
        for r in self.rooms:
            self.ha.seed_state(r.physics.vent, "open", {})
        self.publish_sensors()

    def publish_sensors(self) -> None:
        for r in self.rooms:
            self.ha.seed_state(
                r.physics.sensor, str(r.sensor_reading), {"unit_of_measurement": "°F"}
            )
        if self.outside_available:
            self.ha.seed_state(
                self.OUTSIDE_SENSOR, str(self.outside_temp), {"unit_of_measurement": "°F"}
            )
        else:
            self.ha.seed_state(self.OUTSIDE_SENSOR, "unavailable", {})

    def blower(self) -> tuple[str, int | None]:
        """What the air handler does now, emulating the thermostat.

        The compressor runs while the thermostat's mode asks for it against
        its setpoint (cool: ambient above setpoint; heat: ambient below).
        Otherwise a fan mode of ``on`` runs the blower alone.
        """
        state = self.ha.get_state(self.thermostat) or {}
        mode = state.get("state")
        attrs = state.get("attributes", {})
        setpoint = attrs.get("temperature")
        ambient = self.thermostat_ambient()
        if isinstance(setpoint, (int, float)):
            if mode == "cool" and ambient > setpoint:
                return "cycle", -1
            if mode == "heat" and ambient < setpoint:
                return "cycle", 1
        if attrs.get("fan_mode") == "on":
            return "fan", self.last_direction
        return "off", None

    def refresh_thermostat(self) -> tuple[str, int | None]:
        """Publish ambient + hvac_action for what the engine just commanded."""
        blower, sign = self.blower()
        state = self.ha.get_state(self.thermostat) or {"state": "off", "attributes": {}}
        action = "idle"
        if blower == "cycle":
            action = "cooling" if sign == -1 else "heating"
        elif blower == "fan":
            action = "fan"
        attrs = {
            **state.get("attributes", {}),
            "current_temperature": self.thermostat_ambient(),
            "hvac_action": action,
        }
        self.ha.seed_state(self.thermostat, state.get("state", "off"), attrs)
        return blower, sign

    def apply_mode_commands(self, calls: list[dict[str, Any]]) -> None:
        """Reflect ``set_temperature(hvac_mode=…)`` into the thermostat's state.

        ``FakeHomeAssistant`` records the mode but keeps the old state, while a
        real thermostat switches mode; the physics needs the real behaviour.
        """
        for c in calls:
            if (
                c["service"] == "set_temperature"
                and c.get("entity_id") == self.thermostat
                and c.get("hvac_mode")
            ):
                state = self.ha.get_state(self.thermostat) or {"attributes": {}}
                self.ha.seed_state(self.thermostat, c["hvac_mode"], state.get("attributes", {}))

    # -- physics ----------------------------------------------------------

    def _start_carry(self, r: SimRoom, cp: CyclePhysics, sign: int, gap: float) -> None:
        amount = cp.carry_over.value(gap)
        r.carry.append([CARRY_OVER_WINDOW_MIN, sign * amount / CARRY_OVER_WINDOW_MIN])

    def step(self, blower: str, sign: int | None) -> None:
        """Move every room by one minute of physics, then advance the clock."""
        if blower == "cycle":
            assert sign is not None
            self.last_direction = sign
            self.last_cycle_type = CycleType.HEAT if sign == 1 else CycleType.COOL
        open_now = {r.physics.name: self.vent_open(r) for r in self.rooms}
        deltas: dict[str, float] = {}
        for r in self.rooms:
            gap = self.outside_temp - r.temp
            d = r.physics.idle_k * gap / 60.0
            was_receiving = r.receiving
            if blower == "cycle" and sign is not None:
                cp = r.physics.for_cycle(CycleType.HEAT if sign == 1 else CycleType.COOL)
                if open_now[r.physics.name]:
                    r.open_minutes += 1
                    r.receiving = r.open_minutes > cp.delay_min
                    if r.receiving:
                        others = sum(1 for n, o in open_now.items() if o and n != r.physics.name)
                        d += sign * cp.rate(others, gap)
                else:
                    r.open_minutes = 0
                    r.receiving = False
                    d += sign * cp.leak.value(gap)
            else:
                r.open_minutes = 0
                r.receiving = False
                if (
                    blower == "fan"
                    and self.last_direction is not None
                    and self.last_cycle_type is not None
                ):
                    cp = r.physics.for_cycle(self.last_cycle_type)
                    d += self.last_direction * cp.leak.value(gap)
            if was_receiving and not r.receiving:
                assert self.last_cycle_type is not None and self.last_direction is not None
                self._start_carry(
                    r, r.physics.for_cycle(self.last_cycle_type), self.last_direction, gap
                )
            for c in r.carry:
                d += c[1]
                c[0] -= 1
            r.carry = [c for c in r.carry if c[0] > 0]
            deltas[r.physics.name] = d
        for r in self.rooms:
            r.temp += deltas[r.physics.name]
        self.clock.advance(1)
        self.minute += 1
        self.publish_sensors()

    # -- driving the engine -------------------------------------------------

    async def run(self, tick: Any, engine_of: Any, minutes: int) -> None:
        """Tick the scheduler, then step the physics, ``minutes`` times."""
        id_to_name = {r.room_id: r.physics.name for r in self.rooms}
        for _ in range(minutes):
            temps = {r.physics.name: r.temp for r in self.rooms}
            readings = {r.physics.name: r.sensor_reading for r in self.rooms}
            before = len(self.ha.calls)
            await tick()
            calls = [
                {"domain": c.domain, "service": c.service, **c.data} for c in self.ha.calls[before:]
            ]
            self.apply_mode_commands(calls)
            blower, sign = self.refresh_thermostat()
            eng = engine_of()
            self.history.append(
                Minute(
                    minute=self.minute,
                    temps=temps,
                    readings=readings,
                    vents={r.physics.name: self.vent_open(r) for r in self.rooms},
                    blower=blower,
                    cycle_running=eng is not None and eng.cycle_state.value != "idle",
                    cycle_mode=eng._cycle_mode if eng is not None else None,
                    active_rooms=tuple(
                        sorted(
                            id_to_name.get(rid, rid) for rid in (eng._active_rooms if eng else {})
                        )
                    ),
                    calls=calls,
                )
            )
            self.step(blower, sign)

    # -- analysis -----------------------------------------------------------

    def vent_changes(self, name: str) -> list[tuple[int, bool, float]]:
        """(minute, now_open, corrected reading the tick saw) at each change."""
        out: list[tuple[int, bool, float]] = []
        prev: bool | None = None
        r = self.room(name)
        for m in self.history:
            cur = m.vents[name]
            if prev is not None and cur != prev:
                out.append((m.minute, cur, m.readings[name] - r.physics.sensor_error))
            prev = cur
        return out

    def cycles(self) -> list[tuple[int, int | None, set[str], str | None]]:
        """(start minute, end minute or None if still running, rooms in it,
        the engine's cycle mode) for each cycle."""
        out: list[tuple[int, int | None, set[str], str | None]] = []
        start: int | None = None
        mode: str | None = None
        rooms: set[str] = set()
        for m in self.history:
            if m.cycle_running and start is None:
                start, rooms, mode = m.minute, set(), m.cycle_mode
            if m.cycle_running:
                rooms |= set(m.active_rooms)
            if not m.cycle_running and start is not None:
                out.append((start, m.minute, rooms, mode))
                start = None
        if start is not None:
            out.append((start, None, rooms, mode))
        return out

    def temps_of(self, name: str, start: int = 0, end: int | None = None) -> list[float]:
        return [
            m.temps[name]
            for m in self.history
            if m.minute >= start and (end is None or m.minute <= end)
        ]

    def commands(self) -> list[list[Any]]:
        """Every vent and thermostat command, as ``[minute, service, entity, data]``."""
        out: list[list[Any]] = []
        for m in self.history:
            for c in m.calls:
                if c["domain"] not in ("cover", "climate"):
                    continue
                data = {
                    k: v
                    for k, v in sorted(c.items())
                    if k not in ("domain", "service", "entity_id")
                }
                out.append([m.minute, f"{c['domain']}.{c['service']}", c["entity_id"], data])
        return out
