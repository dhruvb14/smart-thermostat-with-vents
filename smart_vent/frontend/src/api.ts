// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Typed REST client + WebSocket hook for the Plenum API.
 */

export interface Room {
  id: string;
  name: string;
  thermostat_entity_id: string;
  include_thermostat_sensor: boolean;
  system_wide_temp: number | null;
  presence_holdover_hours: number;
  notes: string;
  temp_offset: number;
  // Per-room deadband override (Issue #277). Stored in °F as a delta; null
  // means inherit the thermostat's deadband. The form holds display units.
  deadband_override: number | null;
  // Ambient-aware presence suppression / pre-cool / pre-heat (Issue #248).
  // The two delta fields are stored in °F; the form holds display units.
  ambient_suppression_enabled: boolean;
  ambient_suppression_mode: "any_presence" | "off_schedule_only";
  ambient_suppression_min_differential: number;
  ambient_suppression_deadband: number;
  ambient_suppression_off_schedule_window_min: number;
  // Eco Mode per-room overrides (Issue #404). Every field is nullable: null
  // means inherit the thermostat's value for that field (field-level
  // null-inheritance). eco_mode_enabled is a tri-state: null inherits, true
  // opts in even if the thermostat has Eco off, false opts out. The form holds
  // display units for the temperature fields and submits the raw value.
  eco_mode_enabled: boolean | null;
  eco_cooling_outdoor_threshold: number | null;
  eco_cooling_full_drift_temp: number | null;
  eco_cooling_max_drift: number | null;
  eco_heating_outdoor_threshold: number | null;
  eco_heating_full_drift_temp: number | null;
  eco_heating_max_drift: number | null;
  eco_hysteresis_band: number | null;
  // Adaptive vent control for this room (Issue #808). Off by default, and it
  // does nothing unless the thermostat's own switch is on too.
  adaptive_vent_enabled?: boolean;
  sensors?: RoomSensor[];
  vents?: RoomVent[];
  presence_sensors?: RoomPresenceSensor[];
  schedules?: Schedule[];
}

export interface RoomSensor {
  id: string;
  room_id: string;
  entity_id: string;
}
export type ControlMethod = "open_close" | "set_position" | "set_tilt_position" | "toggle";

export const CONTROL_METHOD_LABELS: Record<ControlMethod, string> = {
  open_close: "Open / close (cover.open_cover · cover.close_cover)",
  set_position: "Set position 0/100 (cover.set_cover_position)",
  set_tilt_position: "Set tilt 0/100 (cover.set_cover_tilt_position)",
  toggle: "Toggle (cover.toggle)",
};

export interface RoomVent {
  id: string;
  room_id: string;
  entity_id: string;
  control_method: ControlMethod;
}
export interface RoomPresenceSensor {
  id: string;
  room_id: string;
  entity_id: string;
}

export interface Schedule {
  id: string;
  room_id: string;
  days_of_week: number[];
  start_time: string;
  end_time: string;
  target_temp: number;
  // Lifecycle (Issue #359). `enabled=false` parks a block without deleting it.
  // `expires_at` is a naive LOCAL datetime-local string (or null = never
  // expire); a backend sweep flips `enabled` to false once it passes.
  enabled: boolean;
  expires_at: string | null;
  // Per-block deadband override (Issue #517). °F delta, or null/undefined to
  // inherit the room's override and then the thermostat's deadband. Optional so
  // `createSchedule`'s `Omit<Schedule, "id" | "room_id">` stays satisfiable by
  // existing call sites that never set it.
  deadband_override?: number | null;
  // Optional display name (Issue #520). null/undefined = unnamed, and the block
  // is identified by `id` — which stays the only identifier either way (names
  // are not unique). Optional for the same `Omit<…>` reason as above.
  name?: string | null;
}

export interface ScheduleCopyResult {
  room_id: string;
  schedule_id: string;
  status: "created" | "created_disabled_conflict";
  conflict_with: string | null;
}

export interface ThermostatConfig {
  thermostat_entity_id: string;
  name: string;
  default_temp: number | null;
  min_setpoint: number;
  max_setpoint: number;
  deadband: number;
  max_vent_closed_min: number;
  overshoot_delta: number;
  cycle_timeout_hours: number;
  // 0 = disabled. How often (minutes) the engine re-checks vent/thermostat state
  // against actual HA state and corrects external changes.
  reconciliation_interval_min: number;
  // How to hold the thermostat during vacation mode.
  // "range"  → heat_cool/auto with low=min_setpoint, high=max_setpoint
  // "single" → turn off; correct when a bound is breached
  vacation_hvac_mode: "range" | "single";
  // Per-room safety cycles during vacation (#626). Only honoured when
  // vacation_hvac_mode is "single" — a range thermostat holds heat_cool and the
  // equipment owns the heat/cool decision, so the engine cannot lock a cycle
  // direction and falls back to sensing on the thermostat's own probe.
  vacation_safety_cycles: boolean;
  // Welcome home before a vacation return (Issue #728): one presence tick for
  // every room, welcome_home_lead_min before return_at, held for
  // welcome_home_hours. Optional so configs from older backends still type.
  welcome_home_enabled?: boolean;
  welcome_home_lead_min?: number;
  welcome_home_hours?: number;
  // Fan purge after cycles + idle air circulation (Issue #779). None of these
  // is a temperature. Optional so configs from older backends still type.
  // fan_purge_heat_min / fan_purge_cool_min: whole minutes the blower keeps
  //   running after a heating / cooling cycle ends normally (0 = off, max 30).
  // fan_purge_max_humidity: skip or end a cooling purge at or above this
  //   indoor %RH (null = no limit).
  // fan_circulation_min: run length once the fan has been idle
  //   fan_circulation_idle_min minutes (0 = off).
  // fan_circulation_quiet_start / _end: house-local "HH:MM" with no
  //   circulation; both or neither.
  // fan_on_mode: the climate fan mode that runs the blower; null auto-detects "on".
  // fan_entity_id: a switch / fan / input_boolean that runs the blower instead
  //   of the thermostat's fan mode (a run turns it on, then off); null uses
  //   the fan mode.
  // fan_humidity_entity_id: the humidity sensor the cooling purge's limit
  //   reads; null uses the thermostat's own current_humidity.
  fan_purge_heat_min?: number;
  fan_purge_cool_min?: number;
  fan_purge_max_humidity?: number | null;
  fan_circulation_min?: number;
  fan_circulation_idle_min?: number;
  fan_circulation_quiet_start?: string | null;
  fan_circulation_quiet_end?: string | null;
  fan_circulation_in_vacation?: boolean;
  fan_on_mode?: string | null;
  fan_entity_id?: string | null;
  fan_humidity_entity_id?: string | null;
  // Fan cooling while the outdoor cooling lockout blocks a cooling cycle
  // (Issue #805). Off by default. Optional so configs from older backends
  // still type.
  // fan_lockout_cooling_enabled: run the blower alone when the lockout
  //   refuses a cooling cycle that rooms are calling for.
  // fan_lockout_cooling_trial_min: the trial; the rooms must have dropped by
  //   fan_lockout_cooling_min_drop by then, or the run ends.
  // fan_lockout_cooling_check_min: after the trial (no limit), the run ends
  //   once no calling room has reached a new low for this long.
  // fan_lockout_cooling_min_drop: A temperature DELTA: °F from the API, display units in the form,
  //   sent as typed (the backend's _delta_to_f converts).
  // fan_lockout_cooling_backoff_min: the wait after a run that did not cool
  //   or ended because a room warmed; fan runs only, never the AC.
  fan_lockout_cooling_enabled?: boolean;
  fan_lockout_cooling_check_min?: number;
  fan_lockout_cooling_min_drop?: number;
  fan_lockout_cooling_trial_min?: number;
  fan_lockout_cooling_backoff_min?: number;
  // Adaptive vent control master switch (Issue #808). Off by default; each
  // room also needs its own switch. Optional: absent from an older backend.
  adaptive_vent_enabled?: boolean;
  // Short-cycle protection. 0 = disabled for either guard.
  // min_cycle_runtime_min: hold a cycle open at least this long before completing.
  // min_cycle_offtime_min: wait at least this long after a cycle ends before starting a new one.
  min_cycle_runtime_min: number;
  min_cycle_offtime_min: number;
  // Outdoor-temperature cooling lockout (°F). When set, the engine refuses to
  // start a cooling cycle while the outdoor sensor reads below this value.
  // null = disabled. Requires the house-wide outdoor sensor to be configured.
  cooling_lockout_below_f: number | null;
  // Airflow floor / dead-head protection (Issue #213). Replaces the prior
  // count-based ``min_open_vents``.
  // total_vents_count: total registers on this thermostat (smart + passive).
  //   Required when registering a new thermostat. NULL on legacy thermostats —
  //   the banner asks the user to fill it in.
  total_vents_count: number | null;
  // has_bypass_damper: when true, the airflow floor is not enforced — a
  //   bypass damper relieves duct static pressure mechanically.
  has_bypass_damper: boolean;
  // min_open_vents_fraction: share of total_vents_count that must stay open.
  //   Default 0.333 (one third).  Configurable per thermostat.
  min_open_vents_fraction: number;
  // Overflow conditioning during the minimum-runtime hold (Issue #237). When
  // true, the hold also opens vents in non-active rooms that can absorb the
  // surplus conditioned air without crossing into the opposite-direction
  // trigger. Disabled in vacation mode regardless of this flag.
  overflow_during_min_runtime: boolean;
  // Thermostat-unavailability abort (Issue #267). Minutes of sustained
  // climate-entity unavailability before a running cycle is aborted and all
  // zone vents re-opened — while unavailable, the engine cannot supervise the
  // cycle. 0 = never abort (not recommended).
  unavailable_abort_after_min: number;
  // Eco Mode (Issue #404). Outdoor-temperature-compensated setpoint drift.
  // Defaults OFF. Temperature fields are stored in °F; the form holds display
  // units and submits the raw display value (the backend converts). Thresholds
  // and full-drift temps are absolute outdoor °F; the max-drift and hysteresis
  // values are °F deltas. These are the global per-thermostat values; rooms
  // inherit them field by field (see Room.eco_* below).
  eco_mode_enabled: boolean;
  eco_cooling_outdoor_threshold: number;
  eco_cooling_full_drift_temp: number;
  eco_cooling_max_drift: number;
  eco_heating_outdoor_threshold: number;
  eco_heating_full_drift_temp: number;
  eco_heating_max_drift: number;
  eco_hysteresis_band: number;
  // Eco Suspend (Issue #500) — READ-ONLY. ISO-8601 UTC datetime while Eco is
  // temporarily suspended for this thermostat; null otherwise. Never send this
  // on config saves — use setEcoSuspend / clearEcoSuspend.
  eco_suspend_until: string | null;
}

export interface EcoSuspend {
  thermostat_entity_id: string;
  resume_at: string | null; // ISO-8601 UTC string; null after a clear
}

export type VacationState = "off" | "scheduled" | "active";

export interface VacationMode {
  // True while vacation is ACTIVE now (unchanged meaning since #363).
  enabled: boolean;
  return_at: string | null; // ISO-8601 UTC string
  // Issue #728 — optional so older payloads (and test fixtures) still type.
  state?: VacationState;
  start_at?: string | null; // set only while scheduled
  welcome_home_until?: string | null; // end of the latest open welcome-home window
  missed?: { start_at: string; return_at: string } | null;
}

export interface ZoneStatus {
  thermostat_entity_id: string;
  cycle_state: "idle" | "running" | "terminating";
  hvac_mode: string;
  hvac_action: string;
  current_temp: number | null;
  setpoint: number | null;
  cycle_id: string | null;
  cycle_started_at: string | null;
  rooms: RoomLiveStatus[];
  // Fan purge / circulation run in progress (Issue #779); null when idle.
  // Optional so older payloads and test fixtures still type.
  fan_run?: FanRun | null;
}

export interface FanRun {
  kind: "purge" | "circulation" | "lockout_cooling";
  // Cycle direction a purge follows ("cooling" for lockout_cooling); null
  // for circulation.
  direction: "heating" | "cooling" | null;
  started_at: string; // ISO-8601 UTC
  planned_end_at: string; // ISO-8601 UTC
  fan_mode: string;
  // Vents held closed so the run cannot push their room past its target.
  held_vents: string[];
  // The fan switch the run turned on; null when it set the thermostat's fan mode.
  fan_entity_id?: string | null;
}

export interface RoomLiveStatus {
  room_id: string;
  avg_temp: number | null;
  vent_states: Record<string, string>;
  presence_active: boolean;
  // Target the active room is running to in the current cycle (°F) — the
  // Eco-relaxed effective target when eco_active, else the requested target.
  // null when not derivable.
  target_temp: number | null;
  // Eco Mode (Issue #404): the pre-relaxation ask and whether Eco is relaxing
  // this room right now, so the Dashboard can show "requested X → effective Y".
  requested_target?: number | null;
  eco_active?: boolean;
}

export interface CycleLog {
  id: string;
  thermostat_entity_id: string;
  started_at: string;
  ended_at: string | null;
  mode: string;
  rooms: Record<string, { name: string; target: number; source: string }>;
  ended_reason?: string | null;
  thermostat_temp_at_start?: number | null;
  thermostat_temp_at_end?: number | null;
  setpoint_at_start?: number | null;
  setpoint_at_end?: number | null;
  // Outdoor temperature at the cycle boundaries (°F) — the Eco Mode input.
  outside_temp_at_start?: number | null;
  outside_temp_at_end?: number | null;
  vents_at_start?: Record<string, string> | null;
  vents_at_end?: Record<string, string> | null;
  // True when the cycle redirected surplus air into non-active rooms during
  // its minimum-runtime hold (Issue #254).
  had_overflow?: boolean;
  // True when Eco Mode relaxed at least one room's target this cycle (#404).
  eco_active?: boolean;
}

export interface CycleRoomDetail {
  room_id: string;
  name: string | null;
  source: string | null;
  target_temp: number;
  reached_at: string | null;
  vent_closed_at: string | null;
  temp_at_start: number | null;
  temp_at_end: number | null;
  trigger_detail: Record<string, unknown> | null;
  joined_at: string | null;
  // 'active' = a room the cycle targeted; 'overflow' = a non-active room
  // opened during the minimum-runtime hold to absorb surplus air (Issue #254).
  role?: string;
  // Eco Mode measurability (Issue #404): pre-relaxation vs relaxed target and
  // whether Eco actually moved it this cycle.
  requested_target?: number | null;
  effective_target?: number | null;
  eco_active?: boolean;
}

export interface CycleVentEvent {
  id: number;
  timestamp: string;
  entity_id: string;
  room_id: string | null;
  action: string;
  reason: string | null;
}

export interface CycleSetpointEvent {
  id: number;
  timestamp: string;
  setpoint: number;
  reason: string | null;
}

export interface CycleDetail {
  cycle: CycleLog;
  rooms: CycleRoomDetail[];
  vent_events: CycleVentEvent[];
  setpoint_history: CycleSetpointEvent[];
}

export interface CycleTempSample {
  id: number;
  cycle_id: string;
  room_id: string | null;
  timestamp: string;
  room_temp: number | null;
  thermostat_temp: number | null;
  setpoint: number | null;
}

export interface HAEntity {
  entity_id: string;
  state: string;
  friendly_name: string;
}

export interface SystemStatus {
  enabled: boolean;
  dev_mode?: boolean;
  mcp_enabled?: boolean;
  // MQTT bridge runtime toggle (#519) — the twin of mcp_enabled.
  mqtt_enabled?: boolean;
  // Read-only reflection of the `require_auth` add-on option (#373).
  require_auth?: boolean;
  // The running backend's version, from the image's config.yaml (#828).
  version?: string;
}

// Whether a newer Plenum is published for the running channel (#828). The
// backend reads the channel's config.yaml on GitHub only when asked.
export interface UpdateCheck {
  current_version: string;
  channel: "stable" | "beta" | null;
  latest_version: string | null;
  update_available: boolean;
  checked_at: string | null;
  // "ok" | "unavailable" (GitHub not reachable) | "not_applicable" (dev/CI build)
  status: "ok" | "unavailable" | "not_applicable";
  dismissed_version: string | null;
  // True when the banner for latest_version was dismissed; a newer one clears it.
  dismissed: boolean;
}

export interface AuthStatus {
  // Whether the direct-port/MCP auth boundary is enforced (add-on option).
  require_auth: boolean;
  // Whether THIS caller is already authenticated.
  authenticated: boolean;
  // How: "open" (auth off) | "ingress" (HA sidebar) | "session" (logged in) |
  // "none" (auth on, no credential → show login).
  method: "open" | "ingress" | "session" | "none";
  // OIDC single sign-on (#464). When oidc_enabled, the login screen shows a
  // "Sign in with {oidc_provider_name}" button that navigates to oidc_login_url
  // instead of the HA username/password form (which is disabled server-side in
  // this mode). Fields are absent when the backend predates this feature.
  oidc_enabled?: boolean;
  oidc_provider_name?: string;
  oidc_login_url?: string;
}

export interface EventLogEntry {
  id: number;
  timestamp: string;
  level: "info" | "warning" | "error";
  category: string;
  message: string;
  details: Record<string, unknown> | null;
}

// ---------------------------------------------------------------------------
// Base path detection (HA Ingress compatibility)
// ---------------------------------------------------------------------------
// When served through HA Ingress the browser URL looks like:
//   https://ha.example.com/api/hassio_ingress/<token>/
// Absolute paths like /api/rooms would resolve against the HA root instead
// of through the ingress proxy, so we prefix every request with the ingress
// base path. In direct / dev mode BASE is empty and nothing changes.

const _ingressMatch =
  typeof location !== "undefined"
    ? location.pathname.match(/^(\/api\/hassio_ingress\/[^/]+)/)
    : null;
const BASE = _ingressMatch ? _ingressMatch[1] : "";
/** True when the UI is being served through Home Assistant ingress. */
export const isIngress = BASE !== "";

// ---------------------------------------------------------------------------
// Base fetch helper
// ---------------------------------------------------------------------------

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    headers: {
      "Content-Type": "application/json",
      // Custom header a cross-origin page cannot set without a (failing) CORS
      // preflight, so it satisfies the backend CSRF check via the exempt-header
      // path — instead of the Origin-vs-Host comparison, which breaks behind a
      // reverse proxy that rewrites Host (e.g. a custom domain). #373 carryover.
      "X-Requested-With": "XMLHttpRequest",
    },
    // Send the session cookie (same-origin is the default, but be explicit so
    // the #373 direct-port session round-trips reliably behind proxies).
    credentials: "same-origin",
    ...init,
  });
  if (!res.ok) {
    if (res.status === 401 && typeof window !== "undefined") {
      // Not authenticated / session expired — let the auth gate re-show login.
      window.dispatchEvent(new CustomEvent("plenum-unauthorized"));
    }
    const body = await res.json().catch(() => ({}));
    throw new Error(body.error ?? `HTTP ${res.status}`);
  }
  return res.json();
}

// ---------------------------------------------------------------------------
// Rooms
// ---------------------------------------------------------------------------

export const getRooms = () => api<Room[]>("/api/rooms");
export const getRoom = (id: string) => api<Room>(`/api/rooms/${id}`);
export const createRoom = (data: Partial<Room>) =>
  api<Room>("/api/rooms", { method: "POST", body: JSON.stringify(data) });
export const updateRoom = (id: string, data: Partial<Room>) =>
  api<Room>(`/api/rooms/${id}`, { method: "PUT", body: JSON.stringify(data) });
export const deleteRoom = (id: string) =>
  api<{ deleted: string }>(`/api/rooms/${id}`, { method: "DELETE" });

// Sensors
export const addSensor = (room_id: string, entity_id: string) =>
  api<RoomSensor>(`/api/rooms/${room_id}/sensors`, {
    method: "POST",
    body: JSON.stringify({ entity_id }),
  });
export const removeSensor = (room_id: string, entity_id: string) =>
  api<unknown>(`/api/rooms/${room_id}/sensors/${entity_id}`, { method: "DELETE" });

// Vents
export const addVent = (
  room_id: string,
  entity_id: string,
  control_method: ControlMethod = "open_close"
) =>
  api<RoomVent>(`/api/rooms/${room_id}/vents`, {
    method: "POST",
    body: JSON.stringify({ entity_id, control_method }),
  });
export const updateVentControlMethod = (
  room_id: string,
  entity_id: string,
  control_method: ControlMethod
) =>
  api<{ updated: boolean; control_method: ControlMethod }>(
    `/api/rooms/${room_id}/vents/${entity_id}`,
    { method: "PATCH", body: JSON.stringify({ control_method }) }
  );
export const removeVent = (room_id: string, entity_id: string) =>
  api<unknown>(`/api/rooms/${room_id}/vents/${entity_id}`, { method: "DELETE" });
export const testVent = (
  entity_id: string,
  control_method: ControlMethod,
  direction: "open" | "close"
) =>
  api<{ ok: true }>("/api/vents/test", {
    method: "POST",
    body: JSON.stringify({ entity_id, control_method, direction }),
  });

// Presence sensors
export const addPresence = (room_id: string, entity_id: string) =>
  api<RoomPresenceSensor>(`/api/rooms/${room_id}/presence`, {
    method: "POST",
    body: JSON.stringify({ entity_id }),
  });
export const removePresence = (room_id: string, entity_id: string) =>
  api<unknown>(`/api/rooms/${room_id}/presence/${entity_id}`, { method: "DELETE" });

// Overrides (temporary holds, #576)
export interface RoomOverrideHold {
  room_id: string;
  target_temp: number; // raw °F — convert for display via toDisplay/fmtTemp
  expires_at: string; // naive-UTC ISO string
  respect_eco: boolean;
  ends_in_seconds: number;
}

// target_temp is the raw DISPLAY-unit value; the backend converts via _to_f
// at the write boundary (#231 — never call toStorage here).
export const setOverride = (
  room_id: string,
  target_temp: number,
  duration_hours = 2,
  respect_eco = false
) =>
  api<RoomOverrideHold>(`/api/rooms/${room_id}/override`, {
    method: "POST",
    body: JSON.stringify({ target_temp, duration_hours, respect_eco }),
  });
export const clearOverride = (room_id: string) =>
  api<unknown>(`/api/rooms/${room_id}/override`, { method: "DELETE" });
export const getOverrides = () => api<RoomOverrideHold[]>("/api/overrides");

// ---------------------------------------------------------------------------
// Schedules
// ---------------------------------------------------------------------------

export const getSchedules = (room_id: string) => api<Schedule[]>(`/api/rooms/${room_id}/schedules`);
export const createSchedule = (room_id: string, data: Omit<Schedule, "id" | "room_id">) =>
  api<Schedule>(`/api/rooms/${room_id}/schedules`, {
    method: "POST",
    body: JSON.stringify(data),
  });
export const updateSchedule = (room_id: string, schedule_id: string, data: Partial<Schedule>) =>
  api<Schedule>(`/api/rooms/${room_id}/schedules/${schedule_id}`, {
    method: "PUT",
    body: JSON.stringify(data),
  });
export const deleteSchedule = (room_id: string, schedule_id: string) =>
  api<unknown>(`/api/rooms/${room_id}/schedules/${schedule_id}`, { method: "DELETE" });
export const copySchedule = (room_id: string, schedule_id: string, target_room_ids: string[]) =>
  api<ScheduleCopyResult[]>(`/api/rooms/${room_id}/schedules/${schedule_id}/copy`, {
    method: "POST",
    body: JSON.stringify({ target_room_ids }),
  });

// ---------------------------------------------------------------------------
// Thermostats
// ---------------------------------------------------------------------------

export const getThermostats = () => api<ThermostatConfig[]>("/api/thermostats");
export const createThermostat = (
  data: { thermostat_entity_id: string } & Partial<ThermostatConfig>
) => api<ThermostatConfig>("/api/thermostats", { method: "POST", body: JSON.stringify(data) });
export const updateThermostat = (entity_id: string, data: Partial<ThermostatConfig>) =>
  api<ThermostatConfig>(`/api/thermostats/${entity_id}`, {
    method: "PUT",
    body: JSON.stringify(data),
  });
export const deleteThermostat = (entity_id: string) =>
  api<{ deleted: string }>(`/api/thermostats/${entity_id}`, { method: "DELETE" });

// ---------------------------------------------------------------------------
// System
// ---------------------------------------------------------------------------

export interface LogRetentionSettings {
  /** Days of event_log history kept before the purge deletes it. */
  event_log_retention_days: number;
  /** Display window (days) for the Cycles tab. Deletes nothing (#617). */
  cycle_log_retention_days: number;
  /** Days of cycle_logs — and therefore of every metric — kept. 0 = forever (#617). */
  metrics_retention_days: number;
}

export interface EventLogFilters {
  /** One category (legacy) — `categories` takes a list. */
  category?: string;
  categories?: string[];
  levels?: string[];
  /** Message text to search for (case-insensitive). */
  q?: string;
  thermostats?: string[];
  rooms?: string[];
}

export interface EventLogParams extends EventLogFilters {
  limit?: number;
  offset?: number;
  since?: string;
  until?: string;
}

export interface CycleLogFilters {
  modes?: string[];
  outcomes?: string[];
  thermostats?: string[];
  rooms?: string[];
}

export interface CycleLogParams extends CycleLogFilters {
  limit?: number;
  offset?: number;
  since?: string;
  until?: string;
}

/** One value of a Logs-page filter, with how many rows carry it that day. */
export interface LogFacetValue {
  value: string;
  label: string;
  count: number;
}

/** A house-local day range for the Logs page day strip (`YYYY-MM-DD`). */
export interface LogSummaryRange {
  start?: string;
  end?: string;
  /** The day whose facets to return. */
  day?: string;
}

export interface EventLogDay {
  date: string;
  /** Events matching the filters. */
  total: number;
  info: number;
  warning: number;
  error: number;
  /** Events that day, unfiltered. */
  all: number;
}

export interface EventLogSummary {
  start: string;
  end: string;
  day: string;
  days: EventLogDay[];
  facets: Record<"level" | "category" | "thermostat" | "room", LogFacetValue[]>;
}

export interface CycleLogDay {
  date: string;
  total: number;
  run_seconds: number;
  all: number;
}

export interface CycleLogSummary {
  start: string;
  end: string;
  day: string;
  days: CycleLogDay[];
  facets: Record<"mode" | "outcome" | "thermostat" | "room", LogFacetValue[]>;
}

const setList = (p: URLSearchParams, key: string, values?: string[]) => {
  if (values?.length) p.set(key, values.join(","));
};

const eventFilterParams = (p: URLSearchParams, f: EventLogFilters) => {
  const categories = [...(f.categories ?? []), ...(f.category ? [f.category] : [])];
  setList(p, "category", categories);
  setList(p, "level", f.levels);
  if (f.q?.trim()) p.set("q", f.q.trim());
  setList(p, "thermostat", f.thermostats);
  setList(p, "room", f.rooms);
};

const cycleFilterParams = (p: URLSearchParams, f: CycleLogFilters) => {
  setList(p, "mode", f.modes);
  setList(p, "outcome", f.outcomes);
  setList(p, "thermostat", f.thermostats);
  setList(p, "room", f.rooms);
};

const rangeParams = (p: URLSearchParams, r: LogSummaryRange) => {
  if (r.start) p.set("start", r.start);
  if (r.end) p.set("end", r.end);
  if (r.day) p.set("day", r.day);
};

export const getStatus = () => api<ZoneStatus[]>("/api/status");

export const getLogs = (params: CycleLogParams = {}) => {
  const p = new URLSearchParams();
  if (params.limit != null) p.set("limit", String(params.limit));
  if (params.offset != null) p.set("offset", String(params.offset));
  if (params.since) p.set("since", params.since);
  if (params.until) p.set("until", params.until);
  cycleFilterParams(p, params);
  return api<CycleLog[]>(`/api/logs?${p}`);
};

export const getCycleLogSummary = (range: LogSummaryRange, filters: CycleLogFilters = {}) => {
  const p = new URLSearchParams();
  rangeParams(p, range);
  cycleFilterParams(p, filters);
  return api<CycleLogSummary>(`/api/logs/summary?${p}`);
};

export const getCycleDetail = (cycleId: string) =>
  api<CycleDetail>(`/api/logs/${encodeURIComponent(cycleId)}/detail`);

export const getCycleTempSamples = (cycleId: string, roomId?: string) => {
  const p = new URLSearchParams();
  if (roomId) p.set("room_id", roomId);
  const q = p.toString();
  return api<CycleTempSample[]>(
    `/api/logs/${encodeURIComponent(cycleId)}/temp-samples${q ? `?${q}` : ""}`
  );
};

export const getEventLogs = (params: EventLogParams = {}) => {
  const p = new URLSearchParams();
  if (params.limit != null) p.set("limit", String(params.limit));
  if (params.offset != null) p.set("offset", String(params.offset));
  if (params.since) p.set("since", params.since);
  if (params.until) p.set("until", params.until);
  eventFilterParams(p, params);
  return api<EventLogEntry[]>(`/api/logs/events?${p}`);
};

export const getEventLogSummary = (range: LogSummaryRange, filters: EventLogFilters = {}) => {
  const p = new URLSearchParams();
  rangeParams(p, range);
  eventFilterParams(p, filters);
  return api<EventLogSummary>(`/api/logs/events/summary?${p}`);
};

export const clearEventLogs = () =>
  api<{ cleared: boolean }>("/api/logs/events", { method: "DELETE" });

export const getLogRetention = () => api<LogRetentionSettings>("/api/settings/log-retention");

export const setLogRetention = (data: Partial<LogRetentionSettings>) =>
  api<LogRetentionSettings>("/api/settings/log-retention", {
    method: "POST",
    body: JSON.stringify(data),
  });

export const getSystemStatus = () => api<SystemStatus>("/api/system/status");
export const getUpdateCheck = (refresh = false) =>
  api<UpdateCheck>(`/api/system/update-check${refresh ? "?refresh=true" : ""}`);
export const dismissUpdate = (version: string) =>
  api<UpdateCheck>("/api/system/update-check/dismiss", {
    method: "POST",
    body: JSON.stringify({ version }),
  });

// --- Authentication (#373) ---
export const getAuthStatus = () => api<AuthStatus>("/api/auth/status");
export const login = (username: string, password: string) =>
  api<{ ok: boolean }>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ username, password }),
  });
export const logout = () => api<{ ok: boolean }>("/api/auth/logout", { method: "POST" });

// --- MCP bearer tokens (#373 Phase 4) ---
export type McpScope = "read" | "write" | "destructive";
export interface McpToken {
  id: string;
  label: string;
  scope: McpScope;
  created_at: string;
  last_used_at: string | null;
}
export interface McpTokenCreated extends McpToken {
  // The raw secret — returned once at mint time, never again.
  token: string;
}
export const listMcpTokens = () => api<McpToken[]>("/api/mcp/tokens");
export const mintMcpToken = (label: string, scope: McpScope) =>
  api<McpTokenCreated>("/api/mcp/tokens", {
    method: "POST",
    body: JSON.stringify({ label, scope }),
  });
export const revokeMcpToken = (id: string) =>
  api<{ deleted: boolean }>(`/api/mcp/tokens/${id}`, { method: "DELETE" });
export const updateMcpTokenScope = (id: string, scope: McpScope) =>
  api<McpToken>(`/api/mcp/tokens/${id}`, {
    method: "PATCH",
    body: JSON.stringify({ scope }),
  });

export const setSystemEnabled = (enabled: boolean) =>
  api<SystemStatus>("/api/system/enabled", { method: "POST", body: JSON.stringify({ enabled }) });
export const setMcpEnabled = (mcp_enabled: boolean) =>
  api<{ mcp_enabled: boolean }>("/api/system/mcp", {
    method: "POST",
    body: JSON.stringify({ mcp_enabled }),
  });

// --- MQTT interface for HA automations (#519) ---
/**
 * Resolved MQTT configuration and live connection state.
 *
 * Everything except `enabled` is deployment config (add-on options / env vars)
 * resolved at boot and reported read-only — the same shape as `require_auth`.
 * The topic prefix in particular is otherwise invisible: it is derived from the
 * add-on slug, so this panel is the only place a user can see what it resolved
 * to.
 */
export interface MqttStatus {
  enabled: boolean;
  configured: boolean;
  connected: boolean;
  host: string | null;
  port: number | null;
  topic_prefix: string;
  prefix_is_fallback: boolean;
  discovery: boolean;
  discovery_prefix: string;
  last_error: string | null;
}
export const getMqttStatus = () => api<MqttStatus>("/api/settings/mqtt");
export const setMqttEnabled = (mqtt_enabled: boolean) =>
  api<{ mqtt_enabled: boolean }>("/api/system/mqtt", {
    method: "POST",
    body: JSON.stringify({ mqtt_enabled }),
  });
// --- HTTPS on the direct ports (#817) ---
export interface HttpsCertificate {
  subject: string;
  names: string[];
  /** ISO-8601 instant the certificate expires. */
  not_after: string;
  /** Already past `not_after`. */
  expired: boolean;
  /** Expires within 14 days (false once expired). */
  expires_soon: boolean;
}
/**
 * The HTTPS setting for the web UI (8099) and MCP (9099) ports, which always
 * switch together. `trial_until` is set during the 5-minute confirm-or-roll-back
 * trial; `request_secure` says whether THIS request arrived over HTTPS, the only
 * place Keep HTTPS counts. Host ports come from the Supervisor (null on Docker
 * or when a port is not published).
 */
export interface HttpsStatus {
  enabled: boolean;
  serving_https: boolean;
  certfile: string;
  keyfile: string;
  default_certfile: string;
  default_keyfile: string;
  trial_until: string | null;
  trial_seconds: number;
  last_error: string | null;
  certificate: HttpsCertificate | null;
  supervisor: boolean;
  web_host_port: number | null;
  mcp_host_port: number | null;
  request_secure: boolean;
  external_url_insecure: boolean;
}
export const getHttpsStatus = () => api<HttpsStatus>("/api/settings/https");
export const setHttps = (enabled: boolean, certfile: string, keyfile: string) =>
  api<HttpsStatus>("/api/settings/https", {
    method: "POST",
    body: JSON.stringify({ enabled, certfile, keyfile }),
  });
export const confirmHttps = () =>
  api<HttpsStatus>("/api/settings/https/confirm", { method: "POST" });
export const getDevMode = () => api<{ dev_mode: boolean }>("/api/system/dev-mode");
export const setDevModeApi = (dev_mode: boolean) =>
  api<{ dev_mode: boolean }>("/api/system/dev-mode", {
    method: "POST",
    body: JSON.stringify({ dev_mode }),
  });
export const getDevLogs = (limit = 200) =>
  api<EventLogEntry[]>(`/api/logs/events?limit=${limit}&category=dev`);

export function downloadBackup(): void {
  const a = document.createElement("a");
  a.href = `${BASE}/api/backup`;
  a.download = "app.db";
  a.click();
}

export async function restoreBackup(file: File): Promise<void> {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`${BASE}/api/restore`, { method: "POST", body: form });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.error ?? `HTTP ${res.status}`);
  }
}
export interface EntityState {
  state: string;
  numeric: number | null;
  unit: string;
  attributes: Record<string, unknown>;
}

export interface RoomActiveStatus {
  room_id: string;
  source: "schedule" | "presence" | "override" | "idle";
  target_temp: number | null;
  ends_in_seconds: number | null;
  // #576: the active hold's Eco opt-in; null for every non-override source.
  override_respect_eco: boolean | null;
  presence_holdover_active: boolean;
  // #439: presence was cleared and stays ignored until the room empties.
  presence_suppressed: boolean;
  next_schedule_in_seconds: number | null;
  next_schedule_target: number | null;
  next_schedule_label: string | null;
}

export async function getEntityStates(
  entityIds: string[]
): Promise<Record<string, EntityState | null>> {
  return api<Record<string, EntityState | null>>("/api/ha/states", {
    method: "POST",
    body: JSON.stringify({ entity_ids: entityIds }),
  });
}

export const getRoomActiveStatuses = (room_ids: string[]) =>
  api<Record<string, RoomActiveStatus>>("/api/rooms/active-status", {
    method: "POST",
    body: JSON.stringify({ room_ids }),
  });

export const clearPresenceHoldover = (roomId: string): Promise<void> =>
  api<void>(`/api/rooms/${roomId}/presence/holdover`, { method: "DELETE" });

export const getHAEntities = (
  domain: string | string[],
  opts?: {
    hasAttribute?: string;
    excludeIcon?: string;
    deviceClass?: string;
    temperatureSensor?: boolean;
  }
) => {
  const domainParam = Array.isArray(domain) ? domain.join(",") : domain;
  const params = new URLSearchParams({ domain: domainParam });
  if (opts?.hasAttribute) params.set("has_attribute", opts.hasAttribute);
  if (opts?.excludeIcon) params.set("exclude_icon", opts.excludeIcon);
  if (opts?.deviceClass) params.set("device_class", opts.deviceClass);
  if (opts?.temperatureSensor) params.set("temperature_sensor", "true");
  return api<HAEntity[]>(`/api/ha/entities?${params}`);
};

// ---------------------------------------------------------------------------
// Metrics (Issue #85)
// ---------------------------------------------------------------------------

export interface MetricsRange {
  start?: string; // YYYY-MM-DD local
  end?: string;
}

export interface MetricsSummary {
  start_date: string;
  end_date: string;
  thermostat_entity_id: string | null;
  heating_seconds: number;
  cooling_seconds: number;
  cycle_count: number;
  completed_count: number;
  timeout_count: number;
  aborted_count: number;
  avg_cycle_duration_seconds: number | null;
  duty_cycle_pct: number;
  avg_outside_temp_at_start: number | null;
  avg_outside_temp_at_end: number | null;
  thermostat_count: number;
  source_breakdown: Record<string, number>;
  // Eco Mode split (Issue #404): cycles/runtime where Eco relaxed a target.
  eco_cycle_count: number;
  eco_seconds: number;
}

export type MetricsTimeseriesMetric =
  | "hours"
  | "cycles"
  | "avg_duration"
  | "duty_cycle"
  | "outside_temp"
  | "time_to_target"
  | "degree_minutes"
  | "short_cycles";

export interface MetricsTimeseriesPoint {
  period: string;
  value?: number | null;
  heating_seconds?: number;
  cooling_seconds?: number;
}

export interface MetricsTimeseries {
  thermostat_entity_id: string;
  metric: MetricsTimeseriesMetric;
  granularity: "day" | "month";
  start: string;
  end: string;
  series: MetricsTimeseriesPoint[];
}

export interface RoomMetric {
  room_id: string;
  room_name: string;
  participation_count: number;
  participation_rate: number;
  heating_seconds: number;
  cooling_seconds: number;
  avg_time_to_target_seconds: number | null;
}

export interface CyclesVsOutsideTempPoint {
  cycle_id: string;
  mode: string;
  outside_temp: number;
  outside_temp_at_end: number | null;
  duration_minutes: number;
  started_at: string;
  // Eco Mode (Issue #404): true when Eco relaxed a target in this cycle.
  eco_active?: boolean;
}

export interface HourHeatmap {
  start_date: string;
  end_date: string;
  thermostat_entity_id: string;
  day_labels: string[];
  grid_seconds: number[][];
}

export interface VentTimelineEvent {
  cycle_id: string;
  timestamp: string;
  entity_id: string;
  room_id: string | null;
  action: string;
  reason: string | null;
  cycle_mode: string;
  cycle_started_at: string;
  // NULL while the cycle is running (Issue #607). The timeline deliberately
  // keeps open cycles — the running one is what an operator most wants to see —
  // so anything rendering this must guard: `new Date(null + "Z")` is
  // `Invalid Date`.
  cycle_ended_at: string | null;
}

export interface MetricsLive {
  thermostat_entity_id: string;
  as_of: string;
  today: MetricsSummary;
  current_cycle: {
    cycle_id: string;
    mode: string;
    started_at: string;
    thermostat_temp_at_start: number | null;
    setpoint_at_start: number | null;
    outside_temp_at_start: number | null;
  } | null;
  outside_temp_entity_id: string | null;
  current_outside_temp: number | null;
}

export interface OutsideTempEntitySetting {
  entity_id: string | null;
  current_value: number | null;
}

const _rangeQuery = (r: MetricsRange = {}) => {
  const p = new URLSearchParams();
  if (r.start) p.set("start", r.start);
  if (r.end) p.set("end", r.end);
  const qs = p.toString();
  return qs ? `?${qs}` : "";
};

export const getMetricsThermostatSummary = (entityId: string, range: MetricsRange = {}) =>
  api<MetricsSummary>(
    `/api/metrics/thermostats/${encodeURIComponent(entityId)}/summary${_rangeQuery(range)}`
  );

export const getMetricsHomeSummary = (range: MetricsRange = {}) =>
  api<MetricsSummary>(`/api/metrics/thermostats/summary${_rangeQuery(range)}`);

export const getMetricsTimeseries = (
  entityId: string,
  metric: MetricsTimeseriesMetric,
  granularity: "day" | "month" = "day",
  range: MetricsRange = {}
) => {
  const p = new URLSearchParams({ metric, granularity });
  if (range.start) p.set("start", range.start);
  if (range.end) p.set("end", range.end);
  return api<MetricsTimeseries>(
    `/api/metrics/thermostats/${encodeURIComponent(entityId)}/timeseries?${p}`
  );
};

export const getMetricsRoomBreakdown = (entityId: string, range: MetricsRange = {}) =>
  api<{ thermostat_entity_id: string; start: string; end: string; rooms: RoomMetric[] }>(
    `/api/metrics/thermostats/${encodeURIComponent(entityId)}/rooms${_rangeQuery(range)}`
  );

export const getMetricsCyclesVsOutsideTemp = (entityId: string, range: MetricsRange = {}) =>
  api<{
    thermostat_entity_id: string;
    start: string;
    end: string;
    points: CyclesVsOutsideTempPoint[];
  }>(
    `/api/metrics/thermostats/${encodeURIComponent(entityId)}/cycles-vs-outside-temp${_rangeQuery(range)}`
  );

export interface OvershootHistogram {
  thermostat_entity_id: string;
  start_date: string;
  end_date: string;
  bin_size: number;
  labels: string[];
  counts: number[];
  total_room_cycles: number;
  overshot_count: number;
  overshot_pct: number;
  max_overshoot_f: number;
  avg_overshoot_f: number;
}

export const getMetricsOvershootHistogram = (entityId: string, range: MetricsRange = {}) =>
  api<OvershootHistogram>(
    `/api/metrics/thermostats/${encodeURIComponent(entityId)}/overshoot-histogram${_rangeQuery(range)}`
  );

export const getMetricsHourHeatmap = (entityId: string, range: MetricsRange = {}) =>
  api<HourHeatmap>(
    `/api/metrics/thermostats/${encodeURIComponent(entityId)}/hour-heatmap${_rangeQuery(range)}`
  );

export const getMetricsVentTimeline = (entityId: string, range: MetricsRange = {}) =>
  api<{
    thermostat_entity_id: string;
    start: string;
    end: string;
    note: string;
    events: VentTimelineEvent[];
  }>(`/api/metrics/thermostats/${encodeURIComponent(entityId)}/vent-timeline${_rangeQuery(range)}`);

export const getMetricsLive = (entityId: string) =>
  api<MetricsLive>(`/api/metrics/thermostats/${encodeURIComponent(entityId)}/live`);

// --- Eco Mode impact (Issues #404/#442) -----------------------------------

export interface EcoImpactRoom {
  room_id: string;
  name: string | null;
  eco_active_cycles: number;
  avg_drift_f: number; // °F delta — convert via toDisplayDelta
  max_drift_f: number; // °F delta
}

export interface EcoImpactDay {
  date: string; // YYYY-MM-DD local
  total_cycles: number;
  total_seconds: number;
  eco_active_cycles: number;
  eco_active_seconds: number;
  avg_drift_f: number; // °F delta
}

export interface EcoImpact {
  start_date: string;
  end_date: string;
  thermostat_entity_id: string | null;
  total_cycles: number;
  total_seconds: number;
  eco_active_cycles: number;
  eco_active_seconds: number;
  avg_drift_f: number; // °F delta
  days: EcoImpactDay[];
  rooms: EcoImpactRoom[];
}

/** entityId=null → home-wide aggregate. */
export const getMetricsEcoImpact = (entityId: string | null, range: MetricsRange = {}) =>
  api<EcoImpact>(
    entityId
      ? `/api/metrics/thermostats/${encodeURIComponent(entityId)}/eco-impact${_rangeQuery(range)}`
      : `/api/metrics/thermostats/eco-impact${_rangeQuery(range)}`
  );

// --- Demo metrics seeding (Issue #442, dev mode only) ----------------------

export interface SeedDemoMetricsResult {
  seeded_cycles: number;
  eco_cycles: number;
  // Events feed rows seeded alongside the cycles (Logs page goldens).
  seeded_events: number;
  thermostats: number;
  start_date: string;
  end_date: string;
}

export const seedDemoMetrics = () =>
  api<SeedDemoMetricsResult>("/api/dev/seed-demo-metrics", {
    method: "POST",
    body: JSON.stringify({}),
  });

export function downloadMetricsCsv(
  range: MetricsRange,
  scope: "home" | "thermostat",
  entityId?: string
): void {
  const p = new URLSearchParams({ scope });
  if (range.start) p.set("start", range.start);
  if (range.end) p.set("end", range.end);
  if (scope === "thermostat" && entityId) p.set("entity_id", entityId);
  const a = document.createElement("a");
  a.href = `${BASE}/api/metrics/export.csv?${p}`;
  a.download = `metrics_${range.start ?? ""}_${range.end ?? ""}.csv`;
  a.click();
}

export const getOutsideTempEntity = () =>
  api<OutsideTempEntitySetting>("/api/settings/outside-temp-entity");

export const setOutsideTempEntity = (entity_id: string | null) =>
  api<OutsideTempEntitySetting>("/api/settings/outside-temp-entity", {
    method: "PUT",
    body: JSON.stringify({ entity_id }),
  });

// Sensor-staleness guard (Issue #211). The threshold is a single
// system-wide setting in minutes. /api/sensor-health summarises which
// configured room sensors have not reported within that threshold — used by
// the Dashboard banner and the per-room badges on the Rooms page.

export interface SensorStalenessSetting {
  stale_after_min: number;
}

export interface StaleSensor {
  entity_id: string;
  age_seconds: number | null;
  reason: "stale" | "not_in_cache";
}

// A room sensor the engine leaves out of the room average because it does not
// measure temperature, e.g. a humidity sibling on a multi-sensor (#782).
// `detail` completes "it …", e.g. "measures humidity in %".
export interface IgnoredSensor {
  entity_id: string;
  reason: "not_temperature";
  device_class: string | null;
  unit: string | null;
  detail: string;
}

export interface StaleRoom {
  room_id: string;
  room_name: string;
  thermostat_entity_id: string;
  stale_sensors: StaleSensor[];
  ignored_sensors: IgnoredSensor[];
}

export interface SensorHealth {
  stale_after_min: number;
  rooms: StaleRoom[];
}

export const getSensorStaleness = () =>
  api<SensorStalenessSetting>("/api/settings/sensor-staleness");

export const setSensorStaleness = (stale_after_min: number) =>
  api<SensorStalenessSetting>("/api/settings/sensor-staleness", {
    method: "PUT",
    body: JSON.stringify({ stale_after_min }),
  });

export const getSensorHealth = () => api<SensorHealth>("/api/sensor-health");

// Leaky-vent warning (Issue #806). For heating and cooling separately: how many
// finished cycles in the last `window_days` days closed this room's vent, and
// in how many of those the room still went more than its deadband past target
// (above in heating, below in cooling) with the vent closed. `warning` is the
// backend's verdict (>= min_events and >= min_rate). Temperatures are °F
// deltas; convert with `toDisplayDelta`.
export interface VentLeakMode {
  mode: "heating" | "cooling";
  closed_cycles: number;
  leak_cycles: number;
  max_past_target_f: number | null;
  warning: boolean;
}

export interface VentLeaks {
  room_id: string;
  window_days: number;
  min_events: number;
  min_rate: number;
  deadband_f: number;
  // ISO-8601 UTC: when the count was restarted after a fix, while that is
  // inside the window; null otherwise.
  counting_since: string | null;
  modes: VentLeakMode[];
}

export const getVentLeaks = (roomId: string) =>
  api<VentLeaks>(`/api/rooms/${encodeURIComponent(roomId)}/vent-leaks`);

// Adaptive vent control (Issue #808): what a room has learned and uses right
// now, per cycle type. Read-only. Every temperature is °F and the amounts and
// rates are DELTAS, so display them with `toDisplayDelta`, never `toDisplay`.
// `value` is null where nothing is in use (the room still runs today's rules).
export interface AdaptiveValue {
  value: number | null;
  source: "default" | "learned";
}

// Why an adaptive room's idle drift is still the default (Issue #838): no
// quiet time between cycles seen yet, or none long enough. Quiet means no
// cycle, no fan purge and not within 20 min of either; fan circulation counts.
export type AdaptiveDefaultReason =
  | { code: "no_quiet_samples"; longest_quiet_min: null; needed_min: number }
  | { code: "quiet_too_short"; longest_quiet_min: number; needed_min: number };

export interface AdaptiveIdleDrift extends AdaptiveValue {
  reason?: AdaptiveDefaultReason;
}

export interface AdaptiveCycleType {
  status: "learning" | "adaptive";
  days_used: number;
  days_needed: number;
  cycles_used: number;
  cycles_needed: number;
  delay_min: AdaptiveValue;
  // Keyed by the number of OTHER open vents: "0", "1", "2" (two or more).
  open_rate_f_per_min: Record<"0" | "1" | "2", AdaptiveValue>;
  carry_over_f: AdaptiveValue;
  leak_f_per_min: AdaptiveValue;
  // Signed °F/h (positive = warming), at the current outside temperature.
  idle_drift_f_per_hour: AdaptiveIdleDrift;
  early_close_now_f: AdaptiveValue;
  early_close_cap_f: number;
}

export interface RoomAdaptive {
  room_id: string;
  thermostat_enabled: boolean;
  room_enabled: boolean;
  outside_temp_f: number | null; // absolute °F
  room_temp_f: number | null; // absolute °F, sensor-corrected
  offset_warn_f: number;
  cycle_types: { heat: AdaptiveCycleType; cool: AdaptiveCycleType };
}

export const getRoomAdaptive = (roomId: string) =>
  api<RoomAdaptive>(`/api/rooms/${encodeURIComponent(roomId)}/adaptive`);

// "I fixed it": start the room's leak count over from now. Returns the new counts.
export const resetVentLeaks = (roomId: string) =>
  api<VentLeaks>(`/api/rooms/${encodeURIComponent(roomId)}/vent-leaks/reset`, {
    method: "POST",
  });

// Thermostat availability (Issue #267). /api/thermostat-health lists the
// registered thermostats whose climate entity is currently unavailable in
// Home Assistant — used by the Dashboard banner, mirroring the stale-sensors
// one. While a thermostat is unavailable the engine cannot supervise its
// cycle; after `abort_after_min` minutes a running cycle is aborted and all
// zone vents re-opened (configurable per thermostat on the Thermostats page).

export interface UnavailableThermostat {
  thermostat_entity_id: string;
  name: string;
  reason: "unavailable" | "not_in_cache";
  unavailable_seconds: number | null;
  abort_after_min: number;
  cycle_running: boolean;
}

export interface ThermostatHealth {
  thermostats: UnavailableThermostat[];
}

export const getThermostatHealth = () => api<ThermostatHealth>("/api/thermostat-health");

export const triggerDailyRollup = (days_back?: number) =>
  api<{ rows_written: number; days_back: number }>("/api/metrics/rollup/daily", {
    method: "POST",
    body: JSON.stringify(days_back !== undefined ? { days_back } : {}),
  });

export const triggerMonthlyRollup = (months_back?: number) =>
  api<{ rows_written: number; months_back: number }>("/api/metrics/rollup/monthly", {
    method: "POST",
    body: JSON.stringify(months_back !== undefined ? { months_back } : {}),
  });

// ---------------------------------------------------------------------------
// App settings (temperature unit, etc.)
// ---------------------------------------------------------------------------

export type Theme = "light" | "dark" | "system";

export interface AppSettings {
  temperature_unit: "F" | "C";
  unit_change_ack_required: boolean;
  theme: Theme;
  // The house's time zone (Issue #729): IANA name, or "UTC±HH:MM" on the
  // backend's OS fallback. Every time in the UI is shown and entered in it.
  // Optional so older fixtures without it still type-check.
  timezone?: string;
  // True when the add-on `timezone` option was missing/invalid and the
  // backend fell back to the OS/UTC zone.
  timezone_fallback?: boolean;
  vacation_mode: VacationMode;
  // Eco Suspend (Issue #500): thermostat_entity_id → resume_at (ISO-8601 UTC)
  // for every thermostat whose Eco Mode is currently suspended.
  eco_suspend: Record<string, string>;
}

export const getSettings = () => api<AppSettings>("/api/settings");

export const setThemeApi = (theme: Theme) =>
  api<{ theme: Theme }>("/api/settings/theme", {
    method: "POST",
    body: JSON.stringify({ theme }),
  });

export const ackUnitChange = () =>
  api<{ ok: true }>("/api/settings/ack-unit-change", { method: "POST" });

export const getVacationMode = () => api<VacationMode>("/api/settings/vacation-mode");
// No start_at = start now (or, while active, move the return). A future
// start_at schedules the trip; posting again edits it (#728).
export const enableVacationMode = (return_at: string, start_at?: string) =>
  api<VacationMode>("/api/settings/vacation-mode", {
    method: "POST",
    body: JSON.stringify(start_at ? { return_at, start_at } : { return_at }),
  });
// Ends an active trip (firing welcome home unless told not to) or cancels a
// scheduled one.
export const disableVacationMode = (welcomeHome = true) =>
  api<VacationMode>(
    welcomeHome ? "/api/settings/vacation-mode" : "/api/settings/vacation-mode?welcome_home=false",
    { method: "DELETE" }
  );
export const dismissVacationMissedNotice = () =>
  api<VacationMode>("/api/settings/vacation-mode/missed-notice", { method: "DELETE" });
// Eco Suspend (Issue #500) — temporary per-thermostat Eco Mode suspension.
// POST replaces any existing suspension (that is the edit path); DELETE is
// idempotent. Both take effect from the NEXT cycle only.
export const setEcoSuspend = (entity_id: string, resume_at: string) =>
  api<EcoSuspend>(`/api/thermostats/${encodeURIComponent(entity_id)}/eco-suspend`, {
    method: "POST",
    body: JSON.stringify({ resume_at }),
  });
export const clearEcoSuspend = (entity_id: string) =>
  api<EcoSuspend>(`/api/thermostats/${encodeURIComponent(entity_id)}/eco-suspend`, {
    method: "DELETE",
  });
export const testVacationMode = (entity_id: string) =>
  api<{ ok: true; min_setpoint: number; max_setpoint: number; thermostat_state: unknown }>(
    `/api/thermostats/${encodeURIComponent(entity_id)}/test-vacation`,
    { method: "POST" }
  );

export const revertVacationTest = (entity_id: string) =>
  api<{ ok: true }>(`/api/thermostats/${encodeURIComponent(entity_id)}/test-vacation`, {
    method: "DELETE",
  });

export const restartApp = () => api<{ restarting: true }>("/api/restart", { method: "POST" });

// ---------------------------------------------------------------------------
// WebSocket hook
// ---------------------------------------------------------------------------

export type WSEvent = { type: string; data: Record<string, unknown> };
export type WSHandler = (event: WSEvent) => void;

export function connectWS(onMessage: WSHandler): () => void {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const url = `${proto}//${location.host}${BASE}/ws`;

  // Track liveness in the closure so an intentional dispose stops the auto
  // reconnect. The old version returned `() => ws.close()`, but closing the
  // socket fired the `close` listener which *unconditionally* scheduled a new
  // connectWS() — whose disposer was discarded, so it reconnected forever.
  // Each Dashboard visit / Logs filter change leaked a zombie socket that kept
  // re-running its handler (duplicated requests, duplicated feed rows). (#283)
  let closed = false;
  let ws: WebSocket;

  const open = () => {
    ws = new WebSocket(url);

    ws.addEventListener("message", (e) => {
      try {
        onMessage(JSON.parse(e.data));
      } catch {
        // ignore malformed messages
      }
    });

    ws.addEventListener("close", () => {
      // Only reconnect if the caller has not disposed this connection.
      if (!closed) {
        setTimeout(open, 3000);
      }
    });
  };

  open();

  return () => {
    closed = true;
    ws.close();
  };
}
