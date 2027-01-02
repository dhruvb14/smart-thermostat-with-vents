# Thermostat settings

Per-thermostat configuration controls how aggressively Plenum drives the HVAC and what safety limits apply. These live on the **Thermostats** page.

## Page layout

Every thermostat card starts collapsed to one row: its name, entity id, a summary (rooms, setpoint range, Eco and Fan on or off), its first warning, and the Remove button. Click the name to open the card. An open card shows the friendly name and default presence temp at the top, and everything else sits in collapsible sections. Every section also starts collapsed, and its header shows a one-line summary of the current values, so the collapsed page works as an overview (#786).

| Section | What is in it |
|---|---|
| **House-wide settings** | One per page, above the cards: the outside-temperature sensor and the sensor-staleness threshold. |
| **Setpoint limits** | Min / max setpoint, deadband, overshoot delta. |
| **Equipment protection** | Min cycle runtime, min compressor off-time, redirect surplus air, cooling lockout. |
| **Airflow floor** | Total vent count, bypass damper, minimum open fraction. |
| **Eco Mode** | The Eco toggle, the cooling and heating drift and threshold fields (one row each), the hysteresis band, and the worked examples (behind **Worked examples**). See [Eco Mode](./eco-mode.md). |
| **Vacation hold** | Vacation HVAC mode, per-room safety cycles, the auto-mode test, and [welcome home](#welcome-home). |
| **Fan** | Fan run after cycles and idle circulation. See [Fan](#fan). |
| **Adaptive vent control** | The thermostat's switch for [adaptive vent control](./adaptive-vents.md). Each room also has its own switch on the Rooms page. |
| **Advanced** | Cycle timeout, max vent closed, abort when thermostat unavailable, drift correction interval. |

- **Warnings stay visible.** A section with a problem shows an orange chip on its header even when collapsed, for example *Airflow floor not set* or *Needs an outside sensor* (Eco on, or a cooling lockout, with no outside sensor configured). A collapsed card shows its first warning on its summary row, and an *Edited* chip if it has unsaved changes.
- **Expand all / Collapse all** in the page header opens every card and section on the page, or returns the page to its collapsed starting state.
- **Saving.** There is still one Save per thermostat. While a card has unsaved edits, each section you changed shows an *Edited* chip and a bar at the bottom of the card names those sections, with **Discard** and **Save changes**. The bar stays on screen while you scroll through that card. Errors and the *Saved!* confirmation show in the same bar.
- **Deep links.** `#thermostat-<entity id>-<section>` (for example `/thermostats#thermostat-climate.upstairs-eco`) opens that section (and its card) and scrolls to it, and `#thermostats-house` does the same for House-wide settings. Section ids: `limits`, `protection`, `airflow`, `eco`, `vacation`, `fan`, `advanced`.
- Long help texts show their first sentence, with the rest behind a **More** link.

Open and closed cards and sections are not remembered between visits.

## Settings reference

| Setting | Default | What it does |
|---|---|---|
| **Default presence temp** | — | Fallback target °F for presence-activated rooms that have no room-level presence temp of their own. |
| **Min / max setpoint** | 60 / 85 °F | Hard clamps — Plenum will never ask HA to set the thermostat outside this range, even with overshoot applied. |
| **Deadband** | 0.5 °F | Tolerance for "room at target". `0.5` means a 70 °F target is satisfied at 69.5–70.5 °F. Set to `0` for exact match. A room and a schedule block can each override it — see [Deadband inheritance](#deadband-inheritance). |
| **Overshoot delta** | 2 °F | How far past the most demanding room's target Plenum sets the thermostat, to keep the HVAC running while easier rooms catch up. |
| **Cycle timeout** | 3 hours | A cycle running longer than this is aborted and vents are restored. Safety net for stuck equipment. |
| **Reconciliation interval** | 0 (disabled) | How often (minutes) Plenum re-reads actual vent and thermostat state from HA and corrects external overrides. `0` disables. Cannot exceed cycle timeout. |
| **Max vent closed** | 0 (disabled) | Force-reopen a vent after this many minutes even if its room is still at target. Safety valve for systems that need airflow for equipment protection. `0` disables. |
| **Total vent count** | — (required at registration) | Total registers on this thermostat — **smart vents AND passive ones**. Drives the airflow-floor calculation; see [Safety: Airflow floor](./safety.md#airflow-floor--dead-head-protection). |
| **I have a bypass damper** | unchecked | When ticked, the airflow floor is not enforced — the bypass damper mechanically relieves duct static pressure. |
| **Minimum open fraction** | 0.333 (one third) | Share of total registers that must stay open. Slider 0.1 – 1.0. Disabled when the bypass-damper box is ticked. |

## Welcome home

Three settings in the **Welcome home** group decide what happens before a [vacation](./vacation-mode.md#welcome-home) return. None is a temperature, so they read the same in °F and °C.

| Setting | Default | Range | What it does |
|---|---|---|---|
| **Get the house ready before I return from vacation** (`welcome_home_enabled`) | on | on / off | Treats every room on this thermostat as occupied once before the return. Off ends the trip at the return time with no welcome home. |
| **Start (minutes before return)** (`welcome_home_lead_min`) | 60 | 0–240, whole minutes | How long before the return it fires. This thermostat leaves the vacation hold at that moment. `0` fires at the return time. |
| **Keep rooms occupied for (hours)** (`welcome_home_hours`) | 1 | 0.25–12 | How long the synthetic presence lasts after it fires. |

The two numbers are disabled while the toggle is off. Helper text on the page: *Before you return from vacation, Plenum treats every room on this thermostat as occupied once, so the house is comfortable when you walk in. Rooms with an active schedule follow their schedule; every other room heats or cools to its presence temperature for the time set here, then normal presence detection takes over. Rooms with presence holdover set to 0 are skipped. Ending vacation early fires it straight away.*

They are accepted by `POST /api/thermostats` and `PUT /api/thermostats/{id}` (400 with a clear message outside the ranges above) and are deliberately not exposed on MQTT: they are install-time preferences, not automation targets.

## Fan

The **Fan** section runs the HVAC fan, through the thermostat or a switch you pick, after a cycle (a *purge*), when the air has sat still for a while (*circulation*), and in place of a cooling cycle the outdoor cooling lockout refused (*fan cooling*, #805). All three are off until you turn them on. [Fan purge and air circulation](./fan-circulation.md) has the full rules, including how rooms are kept from overheating or overcooling.

| Setting | Default | Range | What it does |
|---|---|---|---|
| **Run the fan after heating (min)** (`fan_purge_heat_min`) | 0 (off) | 0–30, whole minutes | Keeps the blower on after a heating cycle ends, to move the furnace's leftover heat into the house. Recommended **2–5**. |
| **Run the fan after cooling (min)** (`fan_purge_cool_min`) | 0 (off) | 0–30, whole minutes | The same after cooling. Recommended **0–2**: it also blows the water on the coil back into the house. |
| **Not after cooling at or above humidity (%)** (`fan_purge_max_humidity`) | 60 | 1–100, or blank for no limit | Skips or stops the cooling purge at this indoor humidity. |
| **Read humidity from** (`fan_humidity_entity_id`) | the thermostat | a `sensor.*` with device class `humidity` | Where that limit reads indoor humidity. A picked sensor that stops reporting skips the cooling purge. |
| **Circulate for (min)** (`fan_circulation_min`) | 0 (off) | 0–60, whole minutes | Length of one circulation run. |
| **Once the fan has been idle for (min)** (`fan_circulation_idle_min`) | 60 | 10–720, whole minutes | How long neither a cycle nor the fan has run before circulating. |
| **Quiet hours from … to …** | none | `HH:MM`, house time | No circulation in this window; both ends or neither. |
| **Also circulate during vacation** | off | on / off | Circulation is otherwise off during vacation. |
| **Mode that runs the fan** (`fan_on_mode`) | Auto-detect (`on`) | a mode the thermostat reports | The fan mode used for a run; the list comes from the thermostat. |
| **Or a switch that runs the fan** (`fan_entity_id`) | none | a `switch.*`, `fan.*` or `input_boolean.*` entity | For a thermostat Home Assistant cannot run the fan on, or a blower run by something else: a run turns this on, then off, and the fan mode does not apply. |
| **Cool with the fan while the cold keeps the AC locked out** (`fan_lockout_cooling_enabled`) | off | on / off | When the cooling lockout refuses a cooling cycle, run the fan instead and check that the rooms cool. Needs the cooling lockout set under Equipment protection. |
| **Give it this long to start cooling (min)** (`fan_lockout_cooling_trial_min`) | 20 | 5–120, whole minutes | The trial: the rooms must have dropped by the amount below by then, or the run ends. |
| **Rooms must drop at least** (`fan_lockout_cooling_min_drop`) | 0.3 °F | 0.1–5 °F | The drop the trial needs. A temperature difference (delta). |
| **After that, stop once they have not dropped for (min)** (`fan_lockout_cooling_check_min`) | 10 | 5–60, whole minutes | After the trial the run has no limit; it ends once no calling room has reached a new low (0.1 °F below its last) for this long. |
| **If it did not cool, wait (min)** (`fan_lockout_cooling_backoff_min`) | 60 | 0–720, whole minutes | No new run for this long after a failed trial or a room warming. Never delays the AC. |

Only **Rooms must have dropped by** is a temperature: like every other temperature field it is typed in the display unit and converted once by the API (`_delta_to_f`). They are accepted by `POST /api/thermostats` and `PUT /api/thermostats/{id}` (400 with a clear message outside the ranges above; the two entities must exist in Home Assistant and be of the right kind when they change). MQTT exposes only the three purge/circulation durations; the rest, the fan cooling settings included, are install-time preferences.

## How these interact with a cycle

- **Overshoot** is applied when the cycle starts; the setpoint is restored to ambient when the cycle ends.
- **Deadband** is checked per-room at every tick to decide whether a room is calling for heating or cooling. It gates cycle start and mid-cycle join (including reopening a served room that has drifted a full band back past its target); a room's vents close at its exact target, not at the edge of the band.
- **Total vent count / minimum open fraction** together set the airflow floor — `ceil(total × fraction) − passive_vents_always_open` smart vents must stay open. If too many would close, the ones furthest from target stay open. Bypass-damper systems skip this enforcement.
- **Max vent closed** and **cycle timeout** are independent safety valves that can fire mid-cycle.
- **Max vent closed** also bounds a [fan run](./fan-circulation.md#comfort-protection): a vent the run holds closed that long ends the run.

## Deadband inheritance

The **Deadband** above is the base of a three-level chain. A room can override it, and a schedule block can override the room. Most specific first:

1. The active schedule block's **Temperature drift** — only while that block is what has the room active. See [Schedules](./schedules.md#deadband-override).
2. The room's **Deadband override** — for that room, whatever activated it. See [Rooms & zones](./rooms-and-zones.md).
3. This **Deadband** — everything else.

Each override is optional and unset means "inherit the next one down", so a system that sets neither behaves exactly as it did before those fields existed. Both overrides are bounded to 0–10 °F. This setting is still what applies to any room with no room-level override, including rooms that are not active at all (overflow conditioning, the vent safety sweep).

## Interaction with pre-cool / pre-heat

The per-room [pre-cool / pre-heat](./precool-presence.md) feature builds on these: while a room coasts it uses a **widened deadband** (which must be ≥ this thermostat **Deadband**) on the side it is drifting from, and the **Min / max setpoint** act as the hard floor/ceiling that always overrides coasting.
