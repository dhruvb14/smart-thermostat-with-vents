# Observability

## Dashboard

The Dashboard shows one card per thermostat zone:

- Friendly thermostat name and HA entity ID.
- Current HVAC action (heating / cooling / fan / idle / off) and mode. **Fan** (purple) means the blower is running with no heating or cooling.
- Ambient temperature and current setpoint.
- Cycle state (idle / running / terminating) and a per-room progress indicator.
- While Plenum runs the fan after a cycle or to circulate the air, a **Fan** row with the run's end time and how many vents it holds closed, e.g. *Fan after heating until 10:05 AM · 2 vents held closed*. See [Fan purge and air circulation](./fan-circulation.md).
- Live vent states (open / closed) for each room in the active cycle.

Cards update in real time — the Dashboard subscribes to the WebSocket and re-renders on each status push.

## Reading the logs one day at a time

The **Logs** page shows one house-local day at a time, newest first, so every row is tied to a date even when the clock time alone would be ambiguous. Both log tabs, **Events** and **Cycles**, work the same way:

- A **day strip** at the top shows 14 days at a time with a bar for each day's count (events turn the bar's top red when that day had warnings or errors). Tap a day to jump to it. The strip's **‹** and **›** buttons page it 14 days older or newer, back as far as the tab's retention reaches: the event log retention for **Events**, and the cycle history retention (capped by metrics retention) for **Cycles**.
- The selected day's **header stays pinned** under the navigation bar while you scroll, so on a day with thousands of rows you always know which day you are reading. Its ‹ and › buttons step to the previous or next day, and the header shows the day's count ("1,383 events", or "99 shown of 1,383" when a filter is on).
- A **Filters** button opens a sheet (a bottom sheet on a phone) with chips for each filter value and how many rows that value has on the selected day. Active filters show as removable chips under the search box, and **Reset** clears them.
- The list scrolls infinitely: as you near the bottom it loads the next 200 rows of the day, and at the end of a day it carries on into the day before under its own pinned header, back to the oldest retained day. (**Load more** and **Continue to …** buttons do the same from the keyboard.)

### Events

The **Events** tab lists every significant event:

- Engine decisions (cycle start, vents opened/closed, setpoint changes, cycle end).
- Presence activations and holdover expiries.
- API mutations (rooms added, schedules edited, config changed).
- HA connection events (connected, reconnected, service-call failures).
- System enable/disable and Dev Mode toggles.
- [Fan purge and circulation](./fan-circulation.md) runs: started, ended (with the reason and what happened to the fan), skipped or waiting (with the reason), rooms held closed, and fan restores that failed or finally landed.
- Periodic drift reconciliation — the engine checks that actual vent/thermostat state still matches its own intent and logs a correction if it doesn't.
- Dev Mode dry-runs — with Dev Mode on, the "would set thermostat / would open vent" actions the engine *would* have sent, logged instead of actually calling HA services.

Each row has a **level** (info/warning/error) and a **category** (`engine` / `fan` / `presence` / `api` / `ha` / `system` / `reconcile` / `dev` / `auth`), plus the room or thermostat it is about when the event names one. Search matches the message text; the filter sheet narrows by level, category, thermostat and room (a vent, sensor or presence entity counts toward its room). Rows are split by hour, consecutive look-alike rows a few seconds apart (five vents opening at once) fold into one row with **+N more like this**, and a row with details expands to show its JSON payload.

While today is showing, new events stream in at the top over the WebSocket; **Pause** stops that. **Clear logs** deletes every event row after a confirmation.

### Cycles

The **Cycles** tab lists one card per completed or running cycle on the selected day: mode, start and end time, duration, outcome (completed, timeout, aborted, running), overflow and Eco Mode badges, and the rooms and thermostat involved. The header adds the day's total runtime. Filter by mode, outcome, thermostat or room. Tapping a card expands the drill-down:

- Per-room timeline (entered cycle, hit target, vent closed).
- Temperature samples over the cycle's lifetime.
- Setpoint changes.
- Individual vent events.

Use this to diagnose runaway cycles, rooms that never reach target, or surprises from external overrides.

Every day boundary and timestamp on both tabs is in the house's time zone, with its short name (`EST`) as a tooltip, so two people looking at the same cycle from different zones see the same day and clock. See [Time zones](./time-zones.md).

## WebSocket

Everything above is driven by a single `/ws` endpoint that pushes two event types relevant to observability:

- **`log_event`** — one per persisted log entry (the Events tab).
- **`zone_status`** — pushed whenever the engine's view changes (cycle transitions, vent moves, setpoint updates, a fan run starting or ending); the Dashboard treats it as a change notification and re-fetches zone/room state over REST rather than rendering the payload directly. Its `fan_run` field (also in `GET /api/status`) describes an open fan run, or is `null`.

(The `/ws` endpoint also pushes a handful of non-observability event types — `system_enabled_changed`, `dev_mode_changed`, `mcp_enabled_changed`, `theme_changed` — used to keep other parts of the UI in sync; they're not part of the Logs/Dashboard flow described here.)

The WebSocket is push-only from server to client; the UI opens it once and reconnects automatically if dropped.

## Retention

The **Logs** page has a third tab, **Retention**, with three independent settings. Only two of the three delete anything; the middle one is a view, not a purge.

| Setting | Default | What it governs |
|---|---|---|
| **Event log retention (days)** | 7 | Deletes `event_log` rows past that age. This is the only bound on the event log: there is no row-count cap, so a busy day is kept in full. Each day of a busy house can add thousands of rows, so very long retention grows the database accordingly. No metric reads `event_log`, so this purge costs the Metrics page nothing. |
| **Cycle history retention (days)** | 30 | A **display window** for the Cycles tab: you can browse back this many days (or as far as metrics retention keeps, if that is shorter). Deletes nothing — older cycles stay in the database and stay counted by every chart. |
| **Metrics retention (days)** | 365 | Deletes `cycle_logs` past that age, and with them (via `ON DELETE CASCADE`) all four child tables: `room_cycle_states`, `cycle_temp_samples`, `cycle_setpoint_history` and `cycle_vent_events`. Every chart on the Metrics page is computed live from those rows, so this is the only setting that can shorten your charts. It is also a hard cap on the cycle-history window above. Closed [fan runs](./fan-circulation.md) (`fan_runs`) are pruned on the same window; an open one never is. So are the background room samples that [adaptive vent control](./adaptive-vents.md) learns from (`room_thermal_samples`). `0` keeps everything forever. |

The scheduler runs the purge daily and once on every startup.

Lowering **metrics retention** destroys history irreversibly on the next purge — there is no undo, and the daily rollup tables are a derived cache, not a fallback archive. Raising it costs disk, and the parent row is the small part: the engine writes one `cycle_temp_samples` row per active room per 60-second tick, so storage tracks how many hours your system actually runs rather than how many cycles it logs. An install that had set a short cycle-history retention specifically to bound `app.db` now keeps cycle records for the metrics window instead; setting metrics retention to that old number restores the old storage profile exactly — but as a deliberate choice about *metrics* rather than a side effect of a log setting (Issue #617).
