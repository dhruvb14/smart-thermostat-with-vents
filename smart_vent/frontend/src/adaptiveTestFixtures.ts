// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Test fixtures for adaptive vent control (Issue #808): the
 * `GET /api/rooms/{id}/adaptive` payload, still learning or adaptive.
 * All temperatures °F (the amounts and rates are deltas), as the API sends.
 */
import type { AdaptiveCycleType, AdaptiveValue, RoomAdaptive } from "./api";

const none: AdaptiveValue = { value: null, source: "default" };
const learned = (value: number): AdaptiveValue => ({ value, source: "learned" });

/** A cycle type still learning: today's rules, nothing in use. */
export function learningType(over: Partial<AdaptiveCycleType> = {}): AdaptiveCycleType {
  return {
    status: "learning",
    days_used: 4.6,
    days_needed: 7,
    cycles_used: 6,
    cycles_needed: 10,
    delay_min: none,
    open_rate_f_per_min: { "0": none, "1": none, "2": none },
    carry_over_f: none,
    leak_f_per_min: none,
    idle_drift_f_per_hour: none,
    early_close_now_f: { value: 0, source: "default" },
    early_close_cap_f: 3,
    ...over,
  };
}

/** A cycle type that is adaptive, with the design's back-bedroom cooling numbers. */
export function adaptiveType(over: Partial<AdaptiveCycleType> = {}): AdaptiveCycleType {
  return {
    status: "adaptive",
    days_used: 9.5,
    days_needed: 7,
    cycles_used: 14,
    cycles_needed: 10,
    delay_min: learned(6),
    open_rate_f_per_min: { "0": learned(0.21), "1": learned(0.18), "2": learned(0.14) },
    carry_over_f: learned(0.6),
    leak_f_per_min: learned(-0.06),
    idle_drift_f_per_hour: learned(-1.1),
    early_close_now_f: learned(2.4),
    early_close_cap_f: 3,
    ...over,
  };
}

export function roomAdaptive(over: Partial<RoomAdaptive> = {}): RoomAdaptive {
  return {
    room_id: "room-1",
    thermostat_enabled: false,
    room_enabled: false,
    outside_temp_f: null,
    room_temp_f: null,
    offset_warn_f: 2,
    cycle_types: { heat: learningType(), cool: learningType() },
    ...over,
  };
}
