# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared data shapes for adaptive vent control (Issue #808).

Sign conventions (read these before using a field):

- Cycle-related amounts (``delay_min`` aside) are MAGNITUDES TOWARD TARGET in
  °F or °F/min: positive means the room moves the way the cycle wants (warmer
  in a heating cycle, cooler in a cooling cycle). A negative value means the
  room moved away from target.
- ``idle_drift`` is a SIGNED rate in °F per hour (positive = warming), because
  idle drift has no cycle direction.
- Every fit is a function of the outside gap, ``outside_temp - room_temp``
  (°F, signed: positive when it is warmer outside than in the room).

All temperatures are °F. Nothing here converts units.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from .constants import OTHER_VENT_BUCKETS


class CycleType(StrEnum):
    HEAT = "heat"
    COOL = "cool"

    @classmethod
    def from_hvac_mode(cls, hvac_mode: str) -> CycleType | None:
        """``heat`` → HEAT, ``cool`` → COOL, anything else → None."""
        if hvac_mode == "heat":
            return cls.HEAT
        if hvac_mode == "cool":
            return cls.COOL
        return None

    @property
    def sign(self) -> int:
        """+1 when moving toward target means warming (heat), -1 for cool."""
        return 1 if self is CycleType.HEAT else -1


class SamplePhase(StrEnum):
    """What the room was doing when a background sample was taken."""

    IDLE = "idle"  # no cycle and no fan run on the thermostat, and no tail
    CALLING = "calling"  # in a cycle with its vent open
    SERVED = "served"  # in a cycle with its vent closed (reached target)
    FAN_ONLY = "fan_only"  # a fan run (purge/circulation) is open, no cycle
    POST = "post"  # in the dense tail after a cycle or fan run ended
    OUT = "out"  # a cycle is running but this room is not part of it


@dataclass(frozen=True)
class ThermalSample:
    room_id: str
    thermostat_entity_id: str
    ts: datetime  # UTC-aware
    raw_temp: float  # °F, sensor average before temp_offset
    temp_offset: float  # °F delta, the room's offset at sample time
    outside_temp: float | None  # °F, None when no plausible reading
    vent_open: bool
    hvac_mode: str  # thermostat hvac_mode at sample time
    phase: SamplePhase
    cycle_id: str | None = None

    @property
    def corrected_temp(self) -> float:
        """Sensor-corrected temperature (raw + offset), what the engine compares."""
        return self.raw_temp + self.temp_offset


@dataclass(frozen=True)
class Fitted:
    """A learned value that may depend on the outside gap.

    ``value(gap)`` uses the linear fit when one was accepted (enough points and
    a usable R²), otherwise the median of the observations.
    """

    median: float
    slope: float | None = None
    intercept: float | None = None
    points: int = 0

    def value(self, outside_gap: float | None) -> float:
        if self.slope is None or self.intercept is None or outside_gap is None:
            return self.median
        return self.intercept + self.slope * outside_gap

    def to_dict(self) -> dict:
        return {
            "median": self.median,
            "slope": self.slope,
            "intercept": self.intercept,
            "points": self.points,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Fitted:
        return cls(
            median=float(d["median"]),
            slope=None if d.get("slope") is None else float(d["slope"]),
            intercept=None if d.get("intercept") is None else float(d["intercept"]),
            points=int(d.get("points", 0)),
        )


ZERO = Fitted(median=0.0)


def _zero_open_rates() -> dict[int, Fitted]:
    return dict.fromkeys(OTHER_VENT_BUCKETS, ZERO)


@dataclass(frozen=True)
class RoomThermalModel:
    """What Plenum has learned about one room for one cycle type.

    ``ready`` is True once the learning period (7 days and 10 cycles, see
    ``constants``) is over; until then the engine uses today's rules and the
    UI shows the learning progress.
    """

    room_id: str
    cycle_type: CycleType
    # Minutes from the vent opening on a call until the room starts moving.
    delay_min: float = 0.0
    # °F/min toward target with the vent open, by number of OTHER open vents
    # (keys 0, 1, 2 where 2 means 2 or more).
    open_rate: dict[int, Fitted] = field(default_factory=_zero_open_rates)
    # °F toward target the room keeps moving in the first minutes after its
    # vent closes, from air already in the duct. Happens even if the cycle ends.
    carry_over: Fitted = ZERO
    # °F/min toward target past a closed vent while the blower runs (cycle or
    # post-cycle fan), after the carry-over window.
    leak: Fitted = ZERO
    # Signed °F/h between cycles, as a function of the outside gap: no cycle,
    # no fan purge and not within 20 min of either. Fan circulation counts as
    # between cycles (Issue #838).
    idle_drift: Fitted = ZERO
    # Minutes spanned by the longest quiet stretch the learner found (None:
    # none at all). Explains a default idle drift on the Rooms page (#838).
    idle_longest_quiet_min: float | None = None
    cycles_used: int = 0
    days_used: float = 0.0
    ready: bool = False
    fitted_at: datetime | None = None

    def open_rate_for(self, other_open_vents: int, outside_gap: float | None) -> float:
        bucket = min(max(other_open_vents, 0), max(OTHER_VENT_BUCKETS))
        return self.open_rate[bucket].value(outside_gap)

    def to_json(self) -> str:
        return json.dumps(
            {
                "delay_min": self.delay_min,
                "open_rate": {str(k): v.to_dict() for k, v in self.open_rate.items()},
                "carry_over": self.carry_over.to_dict(),
                "leak": self.leak.to_dict(),
                "idle_drift": self.idle_drift.to_dict(),
                "idle_longest_quiet_min": self.idle_longest_quiet_min,
                "cycles_used": self.cycles_used,
                "days_used": self.days_used,
                "ready": self.ready,
            },
            sort_keys=True,
        )

    @classmethod
    def from_json(
        cls,
        room_id: str,
        cycle_type: CycleType,
        text: str,
        fitted_at: datetime | None = None,
    ) -> RoomThermalModel:
        d = json.loads(text)
        rates = _zero_open_rates()
        for k, v in d.get("open_rate", {}).items():
            rates[int(k)] = Fitted.from_dict(v)
        return cls(
            room_id=room_id,
            cycle_type=cycle_type,
            delay_min=float(d.get("delay_min", 0.0)),
            open_rate=rates,
            carry_over=Fitted.from_dict(d["carry_over"]) if "carry_over" in d else ZERO,
            leak=Fitted.from_dict(d["leak"]) if "leak" in d else ZERO,
            idle_drift=Fitted.from_dict(d["idle_drift"]) if "idle_drift" in d else ZERO,
            idle_longest_quiet_min=(
                None
                if d.get("idle_longest_quiet_min") is None
                else float(d["idle_longest_quiet_min"])
            ),
            cycles_used=int(d.get("cycles_used", 0)),
            days_used=float(d.get("days_used", 0.0)),
            ready=bool(d.get("ready", False)),
            fitted_at=fitted_at,
        )

    @classmethod
    def learning(cls, room_id: str, cycle_type: CycleType) -> RoomThermalModel:
        """The placeholder for a room with nothing learned yet."""
        return cls(room_id=room_id, cycle_type=cycle_type)
