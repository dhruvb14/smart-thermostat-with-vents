# Fan purge and air circulation

Plenum can run the thermostat's own fan, with no heating or cooling, in two situations (#779):

- **Fan purge after a cycle.** When a heating or cooling cycle ends normally, the blower keeps running for a few minutes. The heat or cold still in the furnace, the coil and the ducts then lands in the house instead of soaking away into the attic or basement.
- **Air circulation.** Once the fan has sat idle for a while (60 minutes by default), Plenum runs it for a few minutes on its own. This evens out the rooms and moves the air through the filter.

Both are set per thermostat on the **Thermostats** page and **ship off**. With every fan setting at its default, the engine does exactly what it did before the feature existed.

The risk the feature has to manage is that a fan run can overheat or overcool a room, and air mixing between rooms can push a room out of its comfort band and start an opposite cycle. Most of this page is about how that is prevented.

> **Scope:** Plenum commands the fan with `climate.set_fan_mode` on the thermostat entity. A thermostat that reports no `fan_modes`, or no mode that runs the blower continuously, cannot use these features: the **Thermostats** page says so, and the engine never sends it a fan command.

## What the thermostat needs

Checked on an ecobee paired through Home Assistant's HomeKit Controller integration:

- The `climate` entity reports `fan_modes: ["on", "auto"]` and the current `fan_mode`. There is no separate `fan.*` entity.
- While only the blower runs, it reports `hvac_action: fan`. Its `state` stays `heat` or `cool`, so a running fan does not confuse Plenum's heating/cooling detection.
- It also reports `current_humidity`, which the cooling purge uses.

> **ecobee's own fan settings stack with Plenum's.** The thermostat's **Fan Min On Time** and **Heat/Cool Dissipation Time** are not exposed over HomeKit, so Plenum cannot see them. If either is set on the thermostat, leave Plenum's equivalent at 0, or both will run.

## Why the defaults are short

- **A furnace already purges.** A gas furnace's control board keeps the blower on for roughly 60–180 s after the burner stops, to cool the heat exchanger. Plenum's purge comes on top of that, so useful values are short: about **2–5 minutes** after heating.
- **A cooling purge puts humidity back.** After cooling, the evaporator coil is cold and wet. Running the blower recovers a little cooling, but it also blows the water on the coil back into the house as vapor. Keep the cooling purge short (**0–2 minutes**); Plenum skips it at or above a humidity limit (60% by default).
- **Circulation mixes the air, it does not condition it.** With the burner and compressor off, the supply air is roughly the average of the return air. Each room moves toward the zone's average temperature, whatever its target is.

## Settings

All on the **Thermostats** page, in the **Fan** section of each thermostat. None of them is a temperature, so they read the same in °F and °C.

| Setting | Default | Range | What it does |
|---|---|---|---|
| **Run the fan after heating (min)** (`fan_purge_heat_min`) | 0 (off) | 0–30, whole minutes | Purge length after a heating cycle. Recommended **2–5**. |
| **Run the fan after cooling (min)** (`fan_purge_cool_min`) | 0 (off) | 0–30, whole minutes | Purge length after a cooling cycle. Recommended **0–2**. |
| **Not after cooling at or above humidity (%)** (`fan_purge_max_humidity`) | 60 | 1–100, or blank for no limit | The cooling purge is skipped, or stopped, once indoor humidity reaches this. Disabled while the cooling purge is 0. |
| **Circulate for (min)** (`fan_circulation_min`) | 0 (off) | 0–60, whole minutes | Length of one circulation run. |
| **Once the fan has been idle for (min)** (`fan_circulation_idle_min`) | 60 | 10–720, whole minutes | How long the fan must sit idle before a circulation run. |
| **Quiet hours from … to …** (`fan_circulation_quiet_start` / `_end`) | none | `HH:MM`, house time | No circulation in this window. Set both ends or neither; they must differ. An overnight window such as 22:00 to 07:00 works. |
| **Also circulate during vacation** (`fan_circulation_in_vacation`) | off | on / off | Circulation is off during [vacation](./vacation-mode.md) unless this is ticked. |
| **Mode that runs the fan** (`fan_on_mode`) | Auto-detect | a mode the thermostat reports | The fan mode Plenum switches to for a run. Auto-detect picks the one called `on` (any capitalization). The list comes from the thermostat's live `fan_modes`. |

With the defaults and circulation set to 10 minutes, the fan runs 10 minutes in every 70 while nothing else runs.

The page also shows the thermostat's current indoor humidity next to the limit, and a warning when the thermostat reports no fan modes, no mode called `on`, or not the mode you saved.

The fields are accepted by `POST /api/thermostats` and `PUT /api/thermostats/{id}`, which answer 400 with a clear message outside the ranges above. On MQTT only the three durations are exposed; see [MQTT](./mqtt.md).

## Fan runs

A **fan run** is one stretch of Plenum holding the fan in its on mode. A thermostat has at most one at a time, a `purge` or a `circulation`.

- **Start:** Plenum records the current `fan_mode` (usually `auto`), saves the run, then sends `climate.set_fan_mode` with the on mode.
- **End:** Plenum puts back the mode it recorded, re-opens any vents it held closed (see below), and closes the run with a reason.

If the recorded mode is unknown, Plenum puts back the thermostat's `auto` mode, or else any other mode it reports. When it knows of none, it leaves the fan as it is and logs `no fan mode to restore`.

## When a purge starts

Right after a cycle ends, when all of these hold:

- The purge minutes for the cycle's mode are above 0. A `heat_cool` (auto) thermostat uses the mode the cycle was locked to.
- The cycle ended normally: `completed`, `no active rooms` (the schedule or hold ended), `no compatible rooms after filtering`, or `vacation mode - envelope restored`. A purge **never** follows a `cycle_timeout_hours` timeout (something is wrong, so don't add runtime) or any abort: thermostat unavailable, system off, vacation start, developer-mode toggle, database restore, thermostat removed.
- The cycle ran at least 2 minutes, and Home Assistant reported `hvac_action` `heating` or `cooling` at some point during it. Otherwise there is nothing to recover. Developer mode skips the second check.
- It is starting within 5 minutes of the cycle's end. A purge is never started late.
- **Cooling only:** indoor humidity is below the limit. A thermostat that reports no humidity gets the purge, and Plenum notes that in its server log.
- The common checks below pass.

When a purge is set but a normally ended cycle does not get one, the event log says why in one `Fan purge skipped … — <reason>` line. A cycle that timed out or was aborted gets no line.

## When circulation starts

When all of these hold:

- **Circulate for** is above 0.
- The fan has been idle for at least **Once the fan has been idle for**. All of these count as fan activity and reset the idle clock:
  - a running cycle, and the end of each cycle;
  - a Plenum fan run, and its end;
  - any `hvac_action` other than idle or off, which includes the thermostat's own fan programs (`fan`);
  - the fan already reading its on mode, for example when someone turned it on by hand.

  After a restart the idle clock starts from the later of the last cycle end and the last fan run end in the database. With no history at all, the first look starts it, so a fresh install never circulates straight away.
- It is not quiet hours.
- It is not vacation mode, unless **Also circulate during vacation** is ticked.
- The common checks below pass.

A run that is due but held back writes one `Fan circulation is due … but waiting — <reason>` line, once per reason, not every minute. Routine reasons (system off, a cycle running, the thermostat unavailable, the fan already on, a restore still pending) are not logged.

## Checks before every run

- The system is on, or developer mode is on.
- No cycle is running.
- The thermostat is available, and its mode is not `off`. If you turned the HVAC off at the thermostat, Plenum leaves the fan alone too.
- The thermostat reports the on mode (the saved one, or `on` when auto-detecting).
- The fan is not already in its on mode. If someone else has the fan on, Plenum neither starts a run nor ever turns their fan off.
- No earlier fan restore is still failing (see below).
- Comfort protection allows the run (next section).

## Comfort protection

When a run starts, every vent in the zone is open, as it always is between cycles. Every minute Plenum works out which way the run pushes each room:

- **Purge:** the cycle's direction. Heating pushes rooms warmer, cooling pushes them cooler.
- **Circulation:** toward the zone's average room temperature. A room within 0.25 °F of the average gets no push.

Each room is then judged against two limits in its push direction. Room temperatures include the room's offset, as everywhere else in the engine.

| Room | Soft limit: vents held when the airflow floor allows | Hard limit: vents must be held, or the run ends |
|---|---|---|
| Has an active schedule, presence or hold | its target | the edge of its comfort band: target ± its effective [deadband](./thermostat-settings.md#deadband-inheritance) |
| Has no active trigger | n/a | the safety envelope inset by the deadband: max setpoint − deadband, or min setpoint + deadband |

- A room at or past its **hard** limit has its vents held closed for the rest of the run. If that would drop the zone below the [airflow floor](./safety.md#airflow-floor--dead-head-protection), or the room has no smart vents to close, the run does not start (or ends) with `protection infeasible`. This is what stops a heating purge from pushing a room past target + deadband and starting a cooling cycle.
- A room at or past its **soft** limit is held when the airflow floor allows, furthest past first. A room that cannot be held stays open: it is still inside its band, so no cycle starts. In practice a heating purge keeps rooms that just reached their target from overheating, and sends the leftover heat to rooms still below target or with no target.
- Holds last for the rest of the run, so vents never flap. The idle [reconciliation](./cycle-engine.md#reconciliation) pass leaves held vents alone, and they re-open when the run ends.
- A held vent closed for **Max vent closed** (when set) ends the run.
- A room with no temperature reading is left open.

The vents a cycle opens as it ends count as open for the airflow floor at a purge's start, even before Home Assistant reports them open: cloud-polled vents can take a while to update.

## What ends a run

| Event | What happens |
|---|---|
| The run reaches its planned length (checked every minute) | Fan restored, held vents re-opened |
| A cycle is about to start | The run ends first, so the cycle starts from the normal all-open idle state. The off-time lockout applies as usual |
| Its minutes are set to 0, or shortened below the time already run | Ends now |
| A cooling purge, and humidity rises to the limit | Ends now |
| A circulation run, and quiet hours or vacation begin | Ends now |
| The thermostat is turned off | Ends now |
| **Mode that runs the fan** is changed | Ends now |
| A room reaches its hard limit and cannot be held | Ends now, `protection infeasible: …` |
| A held vent reaches **Max vent closed** | Ends now |
| System switched on or off, developer mode switched, a vacation starts, ends or hands over to welcome home, a database restore, the thermostat removed | Ends and the fan is restored (a run that was only simulated in developer mode is left alone; see below). With the system off this is Plenum's one cleanup write, the same exception the in-flight cycle cleanup makes |
| The fan mode changes to anything else after Plenum saw it on | A **manual override**: the run ends and Plenum leaves the fan as you set it |
| The on mode never shows within 2 minutes of the command | Ends as `not confirmed`; one restore is sent in case the first command lands late |
| The thermostat becomes unavailable | The run stays open with no commands. It still ends at its planned length or at **Max vent closed**: held vents re-open on time, and the fan goes back once the thermostat is available again |
| Plenum restarts | The open run is reloaded from the database. If the fan still reads the on mode the run carries on, with its held vents remembered; if not, it is closed without touching the fan |

A restart starts the **Max vent closed** clock again for vents the run is holding.

## A fan that will not go back

A fan stuck on is the one way this feature can cost energy and humidity, so a restore that Home Assistant rejects is retried every minute, until it lands or the fan no longer reads the on mode. The event log gets the first failure, a reminder about once an hour, and the success. No new fan run starts while a restore is still pending.

## Developer mode

[Developer mode](./system-modes.md#dev-mode) intercepts every fan command as usual (`Would set thermostat … fan mode → on`), and Plenum skips confirmation and override detection because nothing changes in Home Assistant. Runs play out on paper. A run that started in developer mode never sends a real restore after developer mode is switched off, because its command never reached the thermostat. Switching developer mode **on** ends a real run first, while its restore can still reach the thermostat.

## Seeing it work

- **Dashboard:** a thermostat whose fan runs on its own shows a purple **Fan** badge. During a Plenum run, its card shows a **Fan** row such as *Fan after heating until 10:05 AM · 2 vents held closed*.
- **Logs:** every start, end (with the reason and what happened to the fan), skip, held room and restore failure is logged under the `fan` category. See [Observability](./observability.md).
- **API:** `GET /api/status` and the `zone_status` WebSocket event carry a `fan_run` object (kind, direction, start, planned end, fan mode, held vents) while a run is open.
- **Database:** every run is a row in the `fan_runs` table. Closed runs are pruned with the metrics retention setting; an open run is never pruned.

## Situations and outcomes

| Situation | What Plenum does |
|---|---|
| Heating cycle completes, purge after heating 5 min | Fan on 5 min. Rooms at or above target are held closed when the airflow floor allows, so the leftover heat goes to rooms still below target or with no target |
| Cooling cycle completes at 48% humidity (limit 60%), purge after cooling 2 min | Fan on 2 min; rooms at or below their cooling target are held |
| Cooling cycle completes at 65% humidity | No purge; logged as skipped |
| Cooling purge running, humidity climbs to 60% | The purge ends early |
| The thermostat reports no humidity | The cooling purge runs |
| The cycle hit its timeout | No purge |
| The cycle was aborted (unavailable, system off, vacation start, thermostat removed, database restore, developer-mode toggle) | No purge |
| A schedule block ended mid-cycle (`no active rooms`) | Purge: the HVAC ran and stopped the normal way |
| The cycle ran under 2 minutes, or Home Assistant never reported heating or cooling | No purge |
| A room calls for heat during a fan run | The run ends, vents re-open, the fan is restored, then the cycle starts |
| Heating purge, a room already at target + deadband | Held closed; if the airflow floor won't allow it, no purge. This prevents the opposite cooling cycle |
| Heating purge, a room at its target but inside its band, and the floor won't allow a hold | Stays open; the purge continues |
| A room with no smart vents is at its band edge in the push direction | No run, or the run ends |
| Circulation, a room above the zone average and at or below its heating target | Held, because mixing would pull it further from target |
| Circulation, a single-room zone | The average is that room, so nothing is held |
| No cycle and no fan for 60 min, circulation 10 min | Fan on 10 min; the next run 60 min after this one ends |
| The ecobee's own fan program runs (`hvac_action: fan`) | Counts as fan activity; the idle clock resets |
| Someone turns the fan on by hand | Counts as activity; Plenum never starts a run and never turns it off |
| Someone changes the fan mode during a Plenum run | Manual override: the run ends and Plenum leaves the fan alone |
| Quiet hours | No circulation starts, and a running one ends at the start of quiet hours. Purges are unaffected |
| Vacation | Purges after the per-room safety cycles still run; circulation only with the opt-in |
| The off-time lockout is active | A purge still runs: it is the blower only, not the compressor |
| The thermostat reports no fan modes | Nothing happens; the **Thermostats** page warns |

## Related

- [Cycle engine](./cycle-engine.md) — where the fan step runs in each tick
- [Vent control](./vent-control.md) — the held-vent exception to "all vents open while idle"
- [Safety features](./safety.md) — the airflow floor and **Max vent closed**, which bound every hold
- [Thermostat settings](./thermostat-settings.md) — the rest of the per-thermostat settings
