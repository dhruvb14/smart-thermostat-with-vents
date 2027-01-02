# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Marshmallow schemas for API request validation and response documentation.
Generated from models.py dataclasses where possible.
"""

from __future__ import annotations

from marshmallow import Schema, fields
from marshmallow_dataclass import class_schema

from .. import models

# --- Base Model Schemas (Auto-generated from models.py) ---

RoomSchema = class_schema(models.Room)
RoomSensorSchema = class_schema(models.RoomSensor)
RoomVentSchema = class_schema(models.RoomVent)
RoomPresenceSensorSchema = class_schema(models.RoomPresenceSensor)
ScheduleSchema = class_schema(models.Schedule)
ThermostatConfigSchema = class_schema(models.ThermostatConfig)
RoomOverrideSchema = class_schema(models.RoomOverride)
ZoneStatusSchema = class_schema(models.ZoneStatus)
RoomLiveStateSchema = class_schema(models.RoomLiveState)
CycleTempSampleSchema = class_schema(models.CycleTempSample)


# --- Custom Request/Response Schemas ---


class ErrorSchema(Schema):
    error = fields.Str(required=True)


class SuccessSchema(Schema):
    ok = fields.Bool(dump_default=True)


class ClearedSchema(Schema):
    cleared = fields.Bool(dump_default=True)


class DeletedSchema(Schema):
    deleted = fields.Str()


class DeletedTrueSchema(Schema):
    deleted = fields.Bool(dump_default=True)


class ScheduleCopyRequestSchema(Schema):
    target_room_ids = fields.List(fields.Str(), required=True)


class ScheduleCopyResultSchema(Schema):
    room_id = fields.Str()
    schedule_id = fields.Str()
    # "created" | "created_disabled_conflict"
    status = fields.Str()
    conflict_with = fields.Str(allow_none=True)


class UpdatedSchema(Schema):
    updated = fields.Bool(dump_default=True)


class RoomResponseSchema(RoomSchema):  # type: ignore[misc, valid-type]
    sensors = fields.List(fields.Nested(RoomSensorSchema))
    vents = fields.List(fields.Nested(RoomVentSchema))
    presence_sensors = fields.List(fields.Nested(RoomPresenceSensorSchema))
    schedules = fields.List(fields.Nested(ScheduleSchema))


class RoomVentUpdateSchema(Schema):
    control_method = fields.Str(required=True)


class RoomVentUpdateResponseSchema(UpdatedSchema):
    control_method = fields.Str()


class VentTestSchema(Schema):
    entity_id = fields.Str(required=True)
    control_method = fields.Str(required=True)
    direction = fields.Str(required=True)


class RoomOverrideRequestSchema(Schema):
    target_temp = fields.Float(required=True)
    # Capped at 8 h (#576): a hold is temporary relief, not a standing setting.
    duration_hours = fields.Float(load_default=2.0)
    # Eco opt-IN (#576). False (the default every pre-#576 caller keeps)
    # preserves #419: the hold is never Eco-relaxed. True lets Eco relax it.
    respect_eco = fields.Bool(load_default=False)


class RoomOverrideStatusSchema(Schema):
    """One live hold as returned by GET /api/overrides (#576)."""

    room_id = fields.Str()
    target_temp = fields.Float()  # raw °F; the frontend converts for display
    expires_at = fields.Str()  # naive-UTC ISO string
    respect_eco = fields.Bool()
    ends_in_seconds = fields.Int()


class RoomActiveStatusSchema(Schema):
    room_id = fields.Str()
    source = fields.Str()  # 'schedule' | 'presence' | 'override' | 'safety' | 'idle'
    target_temp = fields.Float(allow_none=True)
    ends_in_seconds = fields.Int(allow_none=True)
    # #576: the active hold's Eco opt-in; null for every non-override source.
    override_respect_eco = fields.Bool(allow_none=True)
    # #434: stale holdover rows are ignored by the engine and the UI alike.
    presence_holdover_active = fields.Bool()
    # #439: presence was cleared and stays ignored until the room empties.
    presence_suppressed = fields.Bool()
    next_schedule_in_seconds = fields.Int(allow_none=True)
    next_schedule_target = fields.Float(allow_none=True)
    next_schedule_label = fields.Str(allow_none=True)


class RoomActiveStatusResponseSchema(Schema):
    # Mapping of room_id -> RoomActiveStatus
    pass


class EntityStateSchema(Schema):
    state = fields.Str()
    numeric = fields.Float(allow_none=True)
    unit = fields.Str()
    attributes = fields.Dict()


class EntityStateResponseSchema(Schema):
    # Mapping of entity_id -> EntityState
    pass


class HAEntitySchema(Schema):
    entity_id = fields.Str()
    state = fields.Str(allow_none=True)
    friendly_name = fields.Str()


class CycleLogResponseSchema(Schema):
    id = fields.Str()
    thermostat_entity_id = fields.Str()
    started_at = fields.DateTime()
    ended_at = fields.DateTime(allow_none=True)
    mode = fields.Str()
    rooms = fields.Dict()  # JSON object in response
    ended_reason = fields.Str(allow_none=True)
    thermostat_temp_at_start = fields.Float(allow_none=True)
    thermostat_temp_at_end = fields.Float(allow_none=True)
    setpoint_at_start = fields.Float(allow_none=True)
    setpoint_at_end = fields.Float(allow_none=True)
    # Outdoor temperature at the cycle boundaries (°F) — the Eco Mode input.
    outside_temp_at_start = fields.Float(allow_none=True)
    outside_temp_at_end = fields.Float(allow_none=True)
    vents_at_start = fields.Dict(allow_none=True)
    vents_at_end = fields.Dict(allow_none=True)
    had_overflow = fields.Bool()
    # Eco Mode (Issue #404): cycle-level rollup — True when Eco relaxed any room.
    eco_active = fields.Bool()


class CycleRoomDetailSchema(Schema):
    room_id = fields.Str()
    name = fields.Str(allow_none=True)
    source = fields.Str(allow_none=True)
    target_temp = fields.Float()
    reached_at = fields.DateTime(allow_none=True)
    vent_closed_at = fields.DateTime(allow_none=True)
    temp_at_start = fields.Float(allow_none=True)
    temp_at_end = fields.Float(allow_none=True)
    trigger_detail = fields.Dict(allow_none=True)
    joined_at = fields.DateTime(allow_none=True)
    role = fields.Str()
    # Eco Mode measurability (Issue #404).
    requested_target = fields.Float(allow_none=True)
    effective_target = fields.Float(allow_none=True)
    eco_active = fields.Bool()


class CycleVentEventSchema(Schema):
    id = fields.Int()
    timestamp = fields.DateTime()
    entity_id = fields.Str()
    room_id = fields.Str(allow_none=True)
    action = fields.Str()
    reason = fields.Str(allow_none=True)


class CycleSetpointHistorySchema(Schema):
    id = fields.Int()
    timestamp = fields.DateTime()
    setpoint = fields.Float()
    reason = fields.Str(allow_none=True)


class CycleDetailResponseSchema(Schema):
    cycle = fields.Nested(CycleLogResponseSchema)
    rooms = fields.List(fields.Nested(CycleRoomDetailSchema))
    vent_events = fields.List(fields.Nested(CycleVentEventSchema))
    setpoint_history = fields.List(fields.Nested(CycleSetpointHistorySchema))


class EventLogEntrySchema(Schema):
    id = fields.Int()
    timestamp = fields.DateTime()
    level = fields.Str()
    category = fields.Str()
    message = fields.Str()
    details = fields.Dict(allow_none=True)


class LogFacetValueSchema(Schema):
    value = fields.Str(metadata={"description": "The value to pass back as a filter"})
    label = fields.Str(metadata={"description": "Display name (room / thermostat name)"})
    count = fields.Int()


class EventLogFacetsSchema(Schema):
    level = fields.List(fields.Nested(LogFacetValueSchema))
    category = fields.List(fields.Nested(LogFacetValueSchema))
    thermostat = fields.List(fields.Nested(LogFacetValueSchema))
    room = fields.List(fields.Nested(LogFacetValueSchema))


class EventLogDaySchema(Schema):
    date = fields.Str(metadata={"description": "House-local day, YYYY-MM-DD"})
    total = fields.Int(metadata={"description": "Events matching the filters"})
    info = fields.Int()
    warning = fields.Int()
    error = fields.Int()
    all = fields.Int(metadata={"description": "Events that day, unfiltered"})


class EventLogSummarySchema(Schema):
    start = fields.Str()
    end = fields.Str()
    day = fields.Str()
    days = fields.List(fields.Nested(EventLogDaySchema))
    facets = fields.Nested(EventLogFacetsSchema)


class CycleLogFacetsSchema(Schema):
    mode = fields.List(fields.Nested(LogFacetValueSchema))
    outcome = fields.List(fields.Nested(LogFacetValueSchema))
    thermostat = fields.List(fields.Nested(LogFacetValueSchema))
    room = fields.List(fields.Nested(LogFacetValueSchema))


class CycleLogDaySchema(Schema):
    date = fields.Str(metadata={"description": "House-local day, YYYY-MM-DD"})
    total = fields.Int(metadata={"description": "Cycles started that day matching the filters"})
    run_seconds = fields.Int(metadata={"description": "Their total runtime"})
    all = fields.Int(metadata={"description": "Cycles started that day, unfiltered"})


class CycleLogSummarySchema(Schema):
    start = fields.Str()
    end = fields.Str()
    day = fields.Str()
    days = fields.List(fields.Nested(CycleLogDaySchema))
    facets = fields.Nested(CycleLogFacetsSchema)


class SystemStatusSchema(Schema):
    enabled = fields.Bool()
    dev_mode = fields.Bool()
    mcp_enabled = fields.Bool()
    # MQTT bridge runtime toggle (Issue #519) — the twin of mcp_enabled. The
    # broker itself is deployment config; whether Plenum connects is runtime.
    mqtt_enabled = fields.Bool()
    # Read-only reflection of the `require_auth` add-on option (#373). Surfaced
    # so the UI can show whether the direct-port/MCP auth boundary is enforced;
    # it is a deployment setting (config.yaml), not a runtime toggle.
    require_auth = fields.Bool()
    # The running Plenum version (Issue #828), read from the image's
    # config.yaml. Only behind login: /api/healthz stays {"ok": true}.
    version = fields.Str(dump_only=True)


class UpdateCheckSchema(Schema):
    """Whether a newer Plenum is published for the running channel (Issue #828)."""

    current_version = fields.Str()
    channel = fields.Str(
        allow_none=True, metadata={"description": "stable, beta, or null for a dev/CI build"}
    )
    latest_version = fields.Str(allow_none=True)
    update_available = fields.Bool()
    checked_at = fields.Str(
        allow_none=True, metadata={"description": "ISO-8601 UTC time of the GitHub check"}
    )
    status = fields.Str(
        metadata={"description": "ok, unavailable (GitHub not reachable) or not_applicable"}
    )
    dismissed_version = fields.Str(allow_none=True)
    dismissed = fields.Bool(
        metadata={
            "description": "True when the banner for latest_version was dismissed; a newer version clears it"
        }
    )


class UpdateDismissSchema(Schema):
    version = fields.Str(required=True)


class HttpsCertificateSchema(Schema):
    subject = fields.Str()
    names = fields.List(fields.Str())
    not_after = fields.Str()
    expired = fields.Bool()
    expires_soon = fields.Bool()


class HttpsStatusSchema(Schema):
    """HTTPS on the direct ports (Issue #817).

    ``enabled`` is the stored setting; ``serving_https`` is what the web UI and
    MCP ports are speaking, or will be a moment after a change (the ports
    restart just after the request that changed the setting is answered). ``trial_until`` is set while a five-minute
    confirm-or-roll-back trial runs. The host ports come from the Supervisor
    (null on Docker or when a port is not published).
    """

    enabled = fields.Bool()
    serving_https = fields.Bool()
    certfile = fields.Str()
    keyfile = fields.Str()
    default_certfile = fields.Str()
    default_keyfile = fields.Str()
    trial_until = fields.Str(allow_none=True)
    trial_seconds = fields.Int()
    last_error = fields.Str(allow_none=True)
    certificate = fields.Nested(HttpsCertificateSchema, allow_none=True)
    supervisor = fields.Bool()
    web_host_port = fields.Int(allow_none=True)
    mcp_host_port = fields.Int(allow_none=True)
    request_secure = fields.Bool()
    external_url_insecure = fields.Bool()


class HttpsSettingsRequestSchema(Schema):
    enabled = fields.Bool(required=True)
    certfile = fields.Str()
    keyfile = fields.Str()


class MqttStatusSchema(Schema):
    """Resolved MQTT configuration + live connection state (Issue #519).

    Everything except ``enabled`` is deployment config (add-on options / env
    vars) resolved at boot, reported read-only so the Settings panel can show
    what the bridge actually resolved — the topic prefix especially, which is
    derived from the add-on slug and is otherwise invisible.
    """

    enabled = fields.Bool()
    configured = fields.Bool()
    connected = fields.Bool()
    host = fields.Str(allow_none=True)
    port = fields.Int(allow_none=True)
    topic_prefix = fields.Str()
    prefix_is_fallback = fields.Bool()
    discovery = fields.Bool()
    discovery_prefix = fields.Str()
    last_error = fields.Str(allow_none=True)


class AuthStatusSchema(Schema):
    """Public probe the SPA reads on load to decide whether to show login."""

    # Whether the auth boundary is enforced at all (the add-on option).
    require_auth = fields.Bool()
    # Whether THIS caller is already authenticated (ingress, a valid session, or
    # require_auth off). When require_auth is on and this is false, show login.
    authenticated = fields.Bool()
    # How the caller is authenticated: "open" (auth off) | "ingress" | "session"
    # | "none" (require_auth on, no credential → the SPA shows login). Lets the UI
    # show a logout control only for "session" (ingress users have no cookie).
    method = fields.Str()
    # OIDC single sign-on (#464). When enabled, the direct-port login screen shows
    # a "Sign in with <provider>" button (navigating to oidc_login_url) instead of
    # the HA username/password form, which is disabled server-side in this mode.
    oidc_enabled = fields.Bool()
    oidc_provider_name = fields.Str()
    oidc_login_url = fields.Str()


class LoginRequestSchema(Schema):
    """POST /api/auth/login body — an HA username + password validated against
    the Supervisor /auth backend (never stored)."""

    username = fields.Str(required=True)
    password = fields.Str(required=True)


class McpTokenSchema(Schema):
    """A minted MCP token's metadata — NEVER includes the secret or its hash."""

    id = fields.Str()
    label = fields.Str()
    scope = fields.Str(metadata={"description": "read | write | destructive"})
    created_at = fields.Str()
    last_used_at = fields.Str(allow_none=True)


class McpTokenCreateSchema(Schema):
    """POST /api/mcp/tokens body."""

    label = fields.Str(required=True)
    scope = fields.Str(required=True, metadata={"description": "read | write | destructive"})


class McpTokenUpdateSchema(Schema):
    """PATCH /api/mcp/tokens/{token_id} body."""

    scope = fields.Str(required=True, metadata={"description": "read | write | destructive"})


class McpTokenCreatedSchema(McpTokenSchema):
    """The mint response — carries the raw secret ONCE (never stored, never
    returned again)."""

    token = fields.Str(metadata={"description": "The bearer secret — shown once."})


class LogRetentionSettingsSchema(Schema):
    event_log_retention_days = fields.Int(
        metadata={"description": "Days of `event_log` history kept before the purge deletes it."}
    )
    cycle_log_retention_days = fields.Int(
        metadata={
            "description": (
                "Display window (days) for the Cycles tab. Deletes nothing (Issue #617)."
            )
        }
    )
    metrics_retention_days = fields.Int(
        metadata={
            "description": (
                "Days of `cycle_logs` — and therefore of every metric — kept before the "
                "purge deletes them, cascading to all four child tables (per-room results, "
                "temperature samples, setpoint history, vent events). "
                "0 = keep forever (Issue #617)."
            )
        }
    )


class OutsideTempEntitySettingSchema(Schema):
    entity_id = fields.Str(allow_none=True)
    current_value = fields.Float(allow_none=True)


class SensorStalenessSettingSchema(Schema):
    stale_after_min = fields.Float()


class StaleSensorSchema(Schema):
    entity_id = fields.Str()
    age_seconds = fields.Float(allow_none=True)
    reason = fields.Str()


class IgnoredSensorSchema(Schema):
    """A room sensor the engine leaves out because it is not a temperature (#782)."""

    entity_id = fields.Str()
    reason = fields.Str()
    device_class = fields.Str(allow_none=True)
    unit = fields.Str(allow_none=True)
    detail = fields.Str()


class StaleRoomSchema(Schema):
    room_id = fields.Str()
    room_name = fields.Str()
    thermostat_entity_id = fields.Str()
    stale_sensors = fields.List(fields.Nested(StaleSensorSchema))
    ignored_sensors = fields.List(fields.Nested(IgnoredSensorSchema))


class VentLeakModeSchema(Schema):
    """Leaky-vent counts for one cycle type (Issue #806). Temperatures in °F."""

    mode = fields.Str(metadata={"description": "heating | cooling"})
    closed_cycles = fields.Int(
        metadata={"description": "Finished cycles in the window where this room's vent was closed"}
    )
    leak_cycles = fields.Int(
        metadata={
            "description": "Of those, cycles where the room went more than its deadband past "
            "target (above in heating, below in cooling) while its vent was closed"
        }
    )
    max_past_target_f = fields.Float(
        allow_none=True,
        metadata={"description": "Furthest past target in a leak cycle (°F delta), or null"},
    )
    warning = fields.Bool(
        metadata={
            "description": "True when leak_cycles >= min_events and >= min_rate of closed_cycles"
        }
    )


class VentLeaksSchema(Schema):
    """Leaky-vent warning for one room (Issue #806)."""

    room_id = fields.Str()
    window_days = fields.Int()
    min_events = fields.Int()
    min_rate = fields.Float()
    deadband_f = fields.Float(
        metadata={
            "description": "The room's deadband (°F delta): its override, else the thermostat's"
        }
    )
    counting_since = fields.Str(
        allow_none=True,
        metadata={
            "description": "ISO-8601 UTC time the count was restarted (POST …/vent-leaks/reset), "
            "while that is inside the window; null otherwise"
        },
    )
    modes = fields.List(fields.Nested(VentLeakModeSchema))


class AdaptiveValueSchema(Schema):
    """One value adaptive vent control uses (Issue #808). A °F DELTA (or minutes)."""

    value = fields.Float(
        allow_none=True,
        metadata={"description": "The value in use, or null when there is none (today's rules)"},
    )
    source = fields.Str(metadata={"description": "default | learned"})


class AdaptiveDefaultReasonSchema(Schema):
    """Why a value is still the default although the room is adaptive (Issue #838)."""

    code = fields.Str(
        metadata={
            "description": "no_quiet_samples (no sample between cycles yet) | "
            "quiet_too_short (no stretch between cycles long enough yet)"
        }
    )
    longest_quiet_min = fields.Float(
        allow_none=True,
        metadata={
            "description": "Minutes of the longest stretch between cycles seen "
            "(no cycle, no fan purge, not within 20 min of either; fan circulation "
            "counts), or null when there is none"
        },
    )
    needed_min = fields.Float(metadata={"description": "Minutes a stretch needs (20)"})


class AdaptiveIdleDriftSchema(AdaptiveValueSchema):
    """Idle drift (signed °F/h), with the reason while it is still the default."""

    reason = fields.Nested(
        AdaptiveDefaultReasonSchema,
        metadata={"description": "Present only while an adaptive room's idle drift is default"},
    )


class AdaptiveOpenRateSchema(Schema):
    """Open rate (°F/min toward target) by number of OTHER open vents (Issue #808)."""

    # The keys are the vent counts "0", "1" and "2" (2 = two or more).
    zero = fields.Nested(AdaptiveValueSchema, data_key="0")
    one = fields.Nested(AdaptiveValueSchema, data_key="1")
    two = fields.Nested(AdaptiveValueSchema, data_key="2")


class AdaptiveCycleTypeSchema(Schema):
    """What adaptive vent control uses for one cycle type (Issue #808).

    Every temperature is a °F DELTA; amounts and rates are magnitudes toward
    target except ``idle_drift_f_per_hour``, which is signed (positive = warming).
    """

    status = fields.Str(metadata={"description": "learning | adaptive"})
    days_used = fields.Float(metadata={"description": "Days of learnable data so far"})
    days_needed = fields.Int(metadata={"description": "Days needed before adaptive (7)"})
    cycles_used = fields.Int(metadata={"description": "Learnable cycles so far"})
    cycles_needed = fields.Int(metadata={"description": "Cycles needed before adaptive (10)"})
    delay_min = fields.Nested(AdaptiveValueSchema)
    open_rate_f_per_min = fields.Nested(AdaptiveOpenRateSchema)
    carry_over_f = fields.Nested(AdaptiveValueSchema)
    leak_f_per_min = fields.Nested(AdaptiveValueSchema)
    idle_drift_f_per_hour = fields.Nested(AdaptiveIdleDriftSchema)
    early_close_now_f = fields.Nested(AdaptiveValueSchema)
    early_close_cap_f = fields.Float(
        metadata={"description": "Hard cap on closing early (°F delta), never exceeded"}
    )


class AdaptiveCycleTypesSchema(Schema):
    heat = fields.Nested(AdaptiveCycleTypeSchema)
    cool = fields.Nested(AdaptiveCycleTypeSchema)


class RoomAdaptiveSchema(Schema):
    """Adaptive vent control status and thresholds in use for one room (Issue #808)."""

    room_id = fields.Str()
    thermostat_enabled = fields.Bool(
        metadata={"description": "The thermostat's adaptive_vent_enabled master switch"}
    )
    room_enabled = fields.Bool(metadata={"description": "The room's adaptive_vent_enabled switch"})
    outside_temp_f = fields.Float(
        allow_none=True,
        metadata={"description": "Current outside temperature (°F), or null when unavailable"},
    )
    room_temp_f = fields.Float(
        allow_none=True,
        metadata={
            "description": "Current sensor-corrected room temperature (°F, reading + offset), "
            "or null when unavailable"
        },
    )
    offset_warn_f = fields.Float(
        metadata={"description": "The Rooms page warns above this |temp_offset| (°F delta)"}
    )
    cycle_types = fields.Nested(AdaptiveCycleTypesSchema)


class SensorHealthSchema(Schema):
    stale_after_min = fields.Float()
    rooms = fields.List(fields.Nested(StaleRoomSchema))


class UnavailableThermostatSchema(Schema):
    thermostat_entity_id = fields.Str()
    name = fields.Str()
    reason = fields.Str()
    unavailable_seconds = fields.Float(allow_none=True)
    abort_after_min = fields.Int()
    cycle_running = fields.Bool()


class ThermostatHealthSchema(Schema):
    thermostats = fields.List(fields.Nested(UnavailableThermostatSchema))


class VacationMissedSchema(Schema):
    start_at = fields.Str()
    return_at = fields.Str()


class VacationModeSchema(Schema):
    enabled = fields.Bool(metadata={"description": "True while vacation is ACTIVE now"})
    state = fields.Str(
        metadata={"description": "off | scheduled | active (Issue #728)"},
    )
    start_at = fields.Str(
        allow_none=True,
        metadata={"description": "Scheduled start (ISO-8601 UTC); set only while scheduled"},
    )
    return_at = fields.Str(allow_none=True)
    welcome_home_until = fields.Str(
        allow_none=True,
        metadata={
            "description": ("End of the latest open welcome-home window (ISO-8601 UTC), or null")
        },
    )
    missed = fields.Nested(
        VacationMissedSchema,
        allow_none=True,
        metadata={
            "description": "A scheduled trip missed while Plenum was offline, until dismissed"
        },
    )


class VacationModeRequestSchema(Schema):
    return_at = fields.Str(
        required=True,
        metadata={"description": "Return instant, ISO-8601; naive means UTC"},
    )
    start_at = fields.Str(
        allow_none=True,
        metadata={
            "description": (
                "Optional future start (ISO-8601; naive means UTC). Omitted or not in "
                "the future = start now. Rejected (409) while vacation is active."
            )
        },
    )


class EcoSuspendSchema(Schema):
    thermostat_entity_id = fields.Str()
    resume_at = fields.Str(
        allow_none=True,
        metadata={"description": "ISO-8601 UTC; null = not suspended"},
    )


class VacationTestSchema(Schema):
    ok = fields.Bool()
    min_setpoint = fields.Float(allow_none=True)
    max_setpoint = fields.Float(allow_none=True)
    thermostat_state = fields.Dict()


class AppSettingsSchema(Schema):
    temperature_unit = fields.Str()
    unit_change_ack_required = fields.Bool()
    theme = fields.Str(metadata={"description": "UI theme: light | dark | system"})
    timezone = fields.Str(
        metadata={
            "description": (
                "The house's time zone (IANA name, or 'UTC±HH:MM' on the OS fallback). "
                "The UI shows and enters every time in this zone (Issue #729)."
            )
        }
    )
    timezone_fallback = fields.Bool(
        metadata={
            "description": (
                "True when the add-on `timezone` option was missing or invalid and the "
                "zone fell back to the OS/UTC default."
            )
        }
    )
    eco_suspend = fields.Dict(
        keys=fields.Str(),
        values=fields.Str(),
        metadata={
            "description": "Active Eco suspensions: thermostat_entity_id → resume_at (ISO-8601 UTC)"
        },
    )


class ThemeSettingSchema(Schema):
    theme = fields.Str(metadata={"description": "UI theme: light | dark | system"})


class UnitChangeAckResponseSchema(Schema):
    unit_change_ack_required = fields.Bool(dump_default=False)


class RestartResponseSchema(Schema):
    restarting = fields.Bool(dump_default=True)


# --- Metrics Schemas ---


class MetricsSummarySchema(Schema):
    start_date = fields.Str()
    end_date = fields.Str()
    thermostat_entity_id = fields.Str(allow_none=True)
    heating_seconds = fields.Int()
    cooling_seconds = fields.Int()
    cycle_count = fields.Int()
    completed_count = fields.Int()
    timeout_count = fields.Int()
    aborted_count = fields.Int()
    avg_cycle_duration_seconds = fields.Float(allow_none=True)
    duty_cycle_pct = fields.Float()
    avg_outside_temp_at_start = fields.Float(allow_none=True)
    avg_outside_temp_at_end = fields.Float(allow_none=True)
    thermostat_count = fields.Int()
    source_breakdown = fields.Dict()
    # Eco Mode split (Issue #404): cycles/runtime where Eco relaxed a target.
    eco_cycle_count = fields.Int()
    eco_seconds = fields.Int()


class MetricsTimeseriesPointSchema(Schema):
    period = fields.Str()
    value = fields.Float(allow_none=True)
    heating_seconds = fields.Int(required=False)
    cooling_seconds = fields.Int(required=False)


class MetricsTimeseriesSchema(Schema):
    thermostat_entity_id = fields.Str()
    metric = fields.Str()
    granularity = fields.Str()
    start = fields.Str()
    end = fields.Str()
    series = fields.List(fields.Nested(MetricsTimeseriesPointSchema))


class RoomMetricSchema(Schema):
    room_id = fields.Str()
    room_name = fields.Str()
    participation_count = fields.Int()
    participation_rate = fields.Float()
    heating_seconds = fields.Int()
    cooling_seconds = fields.Int()
    avg_time_to_target_seconds = fields.Float(allow_none=True)


class RoomMetricsResponseSchema(Schema):
    thermostat_entity_id = fields.Str()
    start = fields.Str()
    end = fields.Str()
    rooms = fields.List(fields.Nested(RoomMetricSchema))


class CyclesVsOutsideTempPointSchema(Schema):
    cycle_id = fields.Str()
    mode = fields.Str()
    outside_temp = fields.Float()
    outside_temp_at_end = fields.Float(allow_none=True)
    duration_minutes = fields.Float()
    started_at = fields.Str()
    # Eco Mode (Issue #404): True when Eco relaxed a target in this cycle.
    eco_active = fields.Bool()


class CyclesVsOutsideTempResponseSchema(Schema):
    thermostat_entity_id = fields.Str()
    start = fields.Str()
    end = fields.Str()
    points = fields.List(fields.Nested(CyclesVsOutsideTempPointSchema))


class EcoImpactRoomSchema(Schema):
    room_id = fields.Str()
    name = fields.Str(allow_none=True)
    eco_active_cycles = fields.Int()
    avg_drift_f = fields.Float()
    max_drift_f = fields.Float()


class EcoImpactDaySchema(Schema):
    """One local-date bucket of the eco-vs-total split (Issue #442)."""

    date = fields.Str()
    total_cycles = fields.Int()
    total_seconds = fields.Int()
    eco_active_cycles = fields.Int()
    eco_active_seconds = fields.Int()
    avg_drift_f = fields.Float()


class EcoImpactResponseSchema(Schema):
    """Eco Mode impact over a date range (Issue #404)."""

    start_date = fields.Str()
    end_date = fields.Str()
    thermostat_entity_id = fields.Str(allow_none=True)
    total_cycles = fields.Int()
    total_seconds = fields.Int()
    eco_active_cycles = fields.Int()
    eco_active_seconds = fields.Int()
    avg_drift_f = fields.Float()
    days = fields.List(fields.Nested(EcoImpactDaySchema))
    rooms = fields.List(fields.Nested(EcoImpactRoomSchema))


class SeedUncheckedSensorRequestSchema(Schema):
    """POST /api/dev/seed-unchecked-sensor body (Issue #782, E2E stack only)."""

    room_id = fields.Str(required=True)
    entity_id = fields.Str(required=True)


class SeedDemoMetricsRequestSchema(Schema):
    """POST /api/dev/seed-demo-metrics body (Issue #442). Both optional."""

    start_date = fields.Str(required=False)
    days = fields.Int(required=False)


class SeedDemoMetricsResponseSchema(Schema):
    seeded_cycles = fields.Int()
    eco_cycles = fields.Int()
    # Events feed rows seeded alongside the cycles (Logs page goldens).
    seeded_events = fields.Int()
    thermostats = fields.Int()
    start_date = fields.Str()
    end_date = fields.Str()


class OvershootHistogramSchema(Schema):
    thermostat_entity_id = fields.Str()
    start_date = fields.Str()
    end_date = fields.Str()
    bin_size = fields.Float()
    labels = fields.List(fields.Str())
    counts = fields.List(fields.Int())
    total_room_cycles = fields.Int()
    overshot_count = fields.Int()
    overshot_pct = fields.Float()
    max_overshoot_f = fields.Float()
    avg_overshoot_f = fields.Float()


class HourHeatmapSchema(Schema):
    start_date = fields.Str()
    end_date = fields.Str()
    thermostat_entity_id = fields.Str()
    day_labels = fields.List(fields.Str())
    grid_seconds = fields.List(fields.List(fields.Int()))


class VentTimelineEventSchema(Schema):
    cycle_id = fields.Str()
    timestamp = fields.Str()
    entity_id = fields.Str()
    room_id = fields.Str(allow_none=True)
    action = fields.Str()
    reason = fields.Str(allow_none=True)
    cycle_mode = fields.Str()
    cycle_started_at = fields.Str()
    # NULL while the cycle is running (Issue #607). The timeline deliberately
    # keeps open cycles — see `db.get_vent_events_in_range` — so this schema has
    # to describe every payload that query can produce, exactly as `room_id` and
    # `reason` above already do.
    cycle_ended_at = fields.Str(allow_none=True)


class VentTimelineResponseSchema(Schema):
    thermostat_entity_id = fields.Str()
    start = fields.Str()
    end = fields.Str()
    note = fields.Str()
    events = fields.List(fields.Nested(VentTimelineEventSchema))


class MetricsLiveSchema(Schema):
    thermostat_entity_id = fields.Str()
    as_of = fields.Str()
    today = fields.Nested(MetricsSummarySchema)
    current_cycle = fields.Dict(allow_none=True)
    outside_temp_entity_id = fields.Str(allow_none=True)
    current_outside_temp = fields.Float(allow_none=True)
