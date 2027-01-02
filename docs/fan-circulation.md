# Fan purge and air circulation

Plenum can run the HVAC fan (the blower), with no heating or cooling, in three situations (#779, #805):

- **Fan purge after a cycle.** When a heating or cooling cycle ends normally, the blower keeps running for a few minutes. The heat or cold still in the furnace, the coil and the ducts then lands in the house instead of soaking away into the attic or basement.
- **Air circulation.** Once the fan has sat idle for a while (60 minutes by default), Plenum runs it for a few minutes on its own. This evens out the rooms and moves the air through the filter.
- **Fan cooling while the AC is locked out.** When the outdoor [cooling lockout](./safety.md#outdoor-temperature-cooling-lockout) refuses a cooling cycle because it is too cold outside, Plenum can run the fan in its place, give it 20 minutes to show the warm rooms are cooling, and keep it running for as long as they keep cooling. See [fan cooling while the AC is locked out](#fan-cooling-while-the-ac-is-locked-out).

All three are set per thermostat on the **Thermostats** page and **ship off**. With every fan setting at its default, the engine does exactly what it did before the feature existed.

The risk the feature has to manage is that a fan run can overheat or overcool a room, and air mixing between rooms can push a room out of its comfort band and start an opposite cycle. Most of this page is about how that is prevented.

> **Scope:** Plenum runs the fan either through the thermostat, with `climate.set_fan_mode`, or by turning a **fan switch** you pick on and off. A thermostat that reports no `fan_modes`, or no mode that runs the blower continuously, needs a fan switch: without one the **Thermostats** page says so, and the engine never sends a fan command.

## What runs the fan

### The thermostat's fan mode

This is the default. Checked on an ecobee paired through Home Assistant's HomeKit Controller integration:

- The `climate` entity reports `fan_modes: ["on", "auto"]` and the current `fan_mode`. There is no separate `fan.*` entity.
- While only the blower runs, it reports `hvac_action: fan`. Its `state` stays `heat` or `cool`, so a running fan does not confuse Plenum's heating/cooling detection.
- It also reports `current_humidity`, which the cooling purge uses unless you pick a humidity sensor (below).

### A fan switch

Pick one under **Or a switch that runs the fan** when Home Assistant cannot set the thermostat's fan (some thermostats and integrations report no fan modes), or when something other than the thermostat runs the blower, such as a relay on the fan wire. It can be a `switch.*`, `fan.*` or `input_boolean.*` entity.

- A run turns the switch on and, at its end, off. A run only starts while the switch reads `off`, so Plenum never turns off a fan someone else turned on.
- While a switch is picked, **Mode that runs the fan** does not apply and the fan mode warnings go away. The thermostat's mode is still checked: no run starts while it is `off` or unavailable.
- A switch run does not need the thermostat to stay online: the switch is commanded and confirmed on its own.
- Pick the switch for the furnace or air handler blower, not a ceiling fan. The comfort protection below assumes the run moves air through the ducts and vents.
- An `input_boolean` helper does nothing on its own. It suits an automation that follows it, and it is also a way to watch the feature work without touching the HVAC: pick a helper, then watch it turn on and off next to the `fan` events in **Logs**. Vent holds during such a run are still real.

> **ecobee's own fan settings.** **Fan Min On Time** (minutes an hour the ecobee runs its fan on its own) shows as the `fan_min_on_time` attribute in Home Assistant's ecobee integration, though not over HomeKit. Either way those runs report `hvac_action: fan`, which Plenum counts as fan activity, so Plenum's circulation rarely starts while Fan Min On Time is set. When the thermostat entity reports the attribute, the **Thermostats** page says so. **Heat/Cool Dissipation Time** (the ecobee's own purge) is not visible in Home Assistant at all. If either is set on the thermostat, set Plenum's equivalent to 0, so it is clear which one runs the fan.

## Why the defaults are short

- **A furnace already purges.** A gas furnace's control board keeps the blower on for roughly 60–180 s after the burner stops, to cool the heat exchanger. Plenum's purge comes on top of that, so useful values are short: about **2–5 minutes** after heating. Start at 2–3 and raise it only if the supply air is still warm when the fan stops.
- **A cooling purge puts humidity back.** After cooling, the evaporator coil is cold and wet. Running the blower recovers a little cooling, but it also blows the water on the coil back into the house as vapor. Keep the cooling purge short (**0–2 minutes**); Plenum skips it at or above a humidity limit (60% by default).
- **Circulation mixes the air, it does not condition it.** With the burner and compressor off, the supply air is roughly the average of the return air. Each room moves toward the zone's average temperature, whatever its target is.
- **Circulation also blows over the coil.** The humidity limit applies only to the cooling purge. Circulation waits for the idle time, which gives the coil time to drain after a cooling cycle, so in humid weather keep **Once the fan has been idle for** at 60 minutes or more.

## Settings

All on the **Thermostats** page, in the **Fan** section of each thermostat. None of them is a temperature, so they read the same in °F and °C.

| Setting | Default | Range | What it does |
|---|---|---|---|
| **Run the fan after heating (min)** (`fan_purge_heat_min`) | 0 (off) | 0–30, whole minutes | Purge length after a heating cycle. Recommended **2–5**. |
| **Run the fan after cooling (min)** (`fan_purge_cool_min`) | 0 (off) | 0–30, whole minutes | Purge length after a cooling cycle. Recommended **0–2**. |
| **Not after cooling at or above humidity (%)** (`fan_purge_max_humidity`) | 60 | 1–100, or blank for no limit | The cooling purge is skipped, or stopped, once indoor humidity reaches this. Disabled while the cooling purge is 0. |
| **Read humidity from** (`fan_humidity_entity_id`) | the thermostat | a `sensor.*` with device class `humidity` | Where the limit reads indoor humidity. Blank uses the thermostat's own `current_humidity`. Pick one if the thermostat reports none, or if you have one at the main return, which reads the whole house's air. See [where the humidity limit reads](#where-the-humidity-limit-reads). |
| **Circulate for (min)** (`fan_circulation_min`) | 0 (off) | 0–60, whole minutes | Length of one circulation run. |
| **Once the fan has been idle for (min)** (`fan_circulation_idle_min`) | 60 | 10–720, whole minutes | How long the fan must sit idle before a circulation run. |
| **Quiet hours from … to …** (`fan_circulation_quiet_start` / `_end`) | none | `HH:MM`, house time | No circulation in this window. Set both ends or neither; they must differ. An overnight window such as 22:00 to 07:00 works. |
| **Also circulate during vacation** (`fan_circulation_in_vacation`) | off | on / off | Circulation is off during [vacation](./vacation-mode.md) unless this is ticked. |
| **Mode that runs the fan** (`fan_on_mode`) | Auto-detect | a mode the thermostat reports | The fan mode Plenum switches to for a run. Auto-detect picks the one called `on` (any capitalization). The list comes from the thermostat's live `fan_modes`. Does not apply while a fan switch is picked. |
| **Or a switch that runs the fan** (`fan_entity_id`) | none | a `switch.*`, `fan.*` or `input_boolean.*` entity | Runs the fan by turning this on and off instead of through the thermostat. See [a fan switch](#a-fan-switch). |
| **Cool with the fan while the cold keeps the AC locked out** (`fan_lockout_cooling_enabled`) | off | on / off | Runs the fan in place of a cooling cycle the [cooling lockout](#fan-cooling-while-the-ac-is-locked-out) refused. |
| **Give it this long to start cooling (min)** (`fan_lockout_cooling_trial_min`) | 20 | 5–120, whole minutes | The trial: by then the rooms must have dropped by the amount below, or the run ends. |
| **Rooms must drop at least** (`fan_lockout_cooling_min_drop`) | 0.3 °F (0.17 °C) | 0.1–5 °F, in the display unit | The drop the trial needs. A temperature difference, so °C is ×5/9 with no −32. |
| **After that, stop once they have not dropped for (min)** (`fan_lockout_cooling_check_min`) | 10 | 5–60, whole minutes | After the trial, the run ends once no calling room has reached a new low for this long. |
| **If it did not cool, wait (min)** (`fan_lockout_cooling_backoff_min`) | 60 | 0–720, whole minutes | After a run that failed its trial or ended because a room warmed, no new run starts for this long. The AC is never delayed by it. |

With the defaults and circulation set to 10 minutes, the fan runs 10 minutes in every 70 while nothing else runs.

The page also shows the indoor humidity the limit reads right now (the thermostat's, or the picked sensor's), whether the picked fan switch is on or off, and a note when the thermostat runs its own Fan Min On Time. It warns when the thermostat reports no fan modes, no mode called `on`, or not the mode you saved, and when a cooling purge is on with a limit but nothing to read humidity from.

The fields are accepted by `POST /api/thermostats` and `PUT /api/thermostats/{id}`, which answer 400 with a clear message outside the ranges above. The two entities are checked against Home Assistant when they change: the entity must exist and be of the right kind, and a humidity sensor must have device class `humidity` (a battery also reports `%`). An unchanged entity is not checked again, so a switch or sensor that is offline does not block saving other settings. On MQTT only the three durations are exposed; see [MQTT](./mqtt.md).

## Fan runs

A **fan run** is one stretch of Plenum holding the fan on. A thermostat has at most one at a time: a `purge`, a `circulation` or a `lockout_cooling` run.

- **Start:** Plenum records the current `fan_mode` (usually `auto`), saves the run, then sends `climate.set_fan_mode` with the on mode. With a fan switch it records the switch's state and calls `turn_on` on it instead.
- **End:** Plenum puts back the mode it recorded (with a fan switch, it calls `turn_off`), re-opens any vents it held closed (see below), and closes the run with a reason.

If the recorded mode is unknown, Plenum puts back the thermostat's `auto` mode, or else any other mode it reports. When it knows of none, it leaves the fan as it is and logs `no fan mode to restore`.

## When a purge starts

Right after a cycle ends, when all of these hold:

- The purge minutes for the cycle's mode are above 0. A `heat_cool` (auto) thermostat uses the mode the cycle was locked to.
- The cycle ended normally: `completed`, `no active rooms` (the schedule or hold ended), `no compatible rooms after filtering`, or `vacation mode - envelope restored`. A purge **never** follows a `cycle_timeout_hours` timeout (something is wrong, so don't add runtime) or any abort: thermostat unavailable, system off, vacation start, developer-mode toggle, database restore, thermostat removed.
- The cycle ran at least 2 minutes, and Home Assistant reported `hvac_action` `heating` or `cooling` at some point during it. Otherwise there is nothing to recover. Developer mode skips the second check.
- It is starting within 5 minutes of the cycle's end. A purge is never started late.
- **Cooling only:** indoor humidity is below the limit (see the next section).
- The common checks below pass.

When a purge is set but a normally ended cycle does not get one, the event log says why in one `Fan purge skipped … — <reason>` line. A cycle that timed out or was aborted gets no line.

## Where the humidity limit reads

The cooling purge's humidity limit reads the sensor picked under **Read humidity from**, or the thermostat's own `current_humidity` when none is picked. Rooms' sensors are not read for humidity (ecobee's room sensors report none anyway), so pick one here to use a separate sensor.

- **A picked sensor** must be a `sensor.*` with device class `humidity`. It follows the same [sensor staleness](./safety.md#sensor-staleness-guard) rule as room sensors: with no reading newer than the staleness time, the purge is skipped (`the humidity sensor … has no fresh reading`), and a running cooling purge ends. A skipped purge costs a few minutes of fan; a purge in humid air puts the coil's water back in the house.
- **Nothing to read** (no sensor picked and the thermostat reports none): the limit cannot apply, so the purge runs, and its start event ends with `the thermostat reports no humidity, so the 60% humidity limit was not applied`. The **Thermostats** page warns about this while the cooling purge is on.
- A heating purge never reads humidity.

## When circulation starts

When all of these hold:

- **Circulate for** is above 0.
- The fan has been idle for at least **Once the fan has been idle for**. All of these count as fan activity and reset the idle clock:
  - a running cycle, and the end of each cycle;
  - a Plenum fan run, and its end;
  - any `hvac_action` other than idle or off, which includes the thermostat's own fan programs (`fan`);
  - the fan already reading its on mode, or the fan switch reading `on`, for example when someone turned it on by hand.

  After a restart the idle clock starts from the later of the last cycle end and the last fan run end in the database. With no history at all, the first look starts it, so a fresh install never circulates straight away.
- It is not quiet hours.
- It is not vacation mode, unless **Also circulate during vacation** is ticked.
- The common checks below pass.

A run that is due but held back writes one `Fan circulation is due … but waiting — <reason>` line, once per reason, not every minute. Routine reasons (system off, a cycle running, the thermostat unavailable, the fan already on, a restore still pending) are not logged.

[Adaptive vent control](./adaptive-vents.md#idle-drift-and-fan-circulation) treats circulation runs as time between cycles, so a room still learns its idle drift however short the idle interval is. A fan purge after a cycle does not count.

## Fan cooling while the AC is locked out

On a cold night the [cooling lockout](./safety.md#outdoor-temperature-cooling-lockout) (`cooling_lockout_below_f`, #209) refuses to run the AC compressor. A room can still call for cooling then, typically one that a heating cycle for another room overheated through its closed vent (#806). Without this setting the room waits until it cools on its own. With it on, Plenum runs the fan alone instead, like a cooling cycle, and keeps checking that it works (#805).

**Starts** on the minute the engine refuses a cooling cycle because of the lockout, when all of these hold:

- the setting is on for the thermostat;
- at least one room calling for cooling has a temperature reading of its own (a room that would fall back on the thermostat's reading is left out, because the run could not tell whether it cooled);
- it is colder outside than the warmest calling room (a sanity check: the lockout threshold is far below room temperatures);
- no failed run is still in its wait (**If it did not cool, wait**);
- the [checks before every run](#checks-before-every-run) pass, and the [comfort protection](#comfort-protection) can hold the rooms it must.

Quiet hours do not apply: this runs in place of a cooling cycle, not as circulation. The vents follow the comfort protection with every room pushed cooler: the calling rooms stay open, and rooms at or below their target are held closed as far as the airflow floor allows.

Every condition below is checked on every engine tick (once a minute) for as long as the run lasts.

**The trial.** For **Give it this long to start cooling** (20 minutes by default) the run is left to work. At the end of it Plenum compares the calling rooms with their temperatures at the start, averaged over the rooms: they must have dropped by at least **Rooms must drop at least** (0.3 °F). If not (flat, or warmer), the run ends as `not cooling: …` and no new run starts for **If it did not cool, wait** (60 minutes). The trend from before the run is logged next to the rate with the fan on, for comparison, but does not decide.

**After the trial: no limit, until the rooms level out.** A run that passed keeps going for as long as any calling room still above its target keeps reaching new lows. Once none has for **After that, stop once they have not dropped for** (10 minutes), the rooms have leveled out and the run ends as `leveled out: …`, without the wait. A slow drop still counts: a room cooling 0.2 °F every 10 minutes keeps the fan on. Example: rooms cooling for 30 minutes and then holding still end at minute 40.

A reading counts as a new low only when it is at least 0.1 °F (`LOCKOUT_NEW_LOW_F`) below the room's last counted low. That margin comes from the sensors in the house that prompted this: most report 0.1 °C steps (0.18 °F) and flick one step up and back again for hours when nothing changes, which never makes a new low; a finer sensor wanders by a few hundredths of a degree, which the 0.1 °F margin ignores. So a run cannot be kept alive by sensor noise, and any real drop of one sensor step or more keeps it going.

**Warming stops it at once.** A calling room still above its target that reads 0.5 °F above the lowest it read during the run ends the run on that tick, inside the trial too, as `warming: …`, and the wait applies. This is checked room by room, so one room warming cannot hide behind another one cooling in the average. 0.5 °F is fixed, above the usual sensor wobble.

**The lockout is re-checked every tick.** The run stands in for a cooling cycle only while the lockout refuses one. When it warms up past the lockout and a room still calls for cooling, the engine starts the cooling cycle that same tick, ending the fan run first. A fan run never runs the compressor, so it does not start the compressor off-time (`min_cycle_offtime_min`); only a real cycle that ended recently still makes the AC wait out the rest of its off time. The wait after a failed run only holds back the next fan run, never the AC. When the lockout lifts and no room calls any more (they cooled below the point that calls for cooling), the fan run ends as `the cooling lockout lifted: …` and the rooms wait for the AC like any other time.

The call for cooling (a room above its target plus its deadband) only decides when a run starts. Once running, the fan keeps cooling a room down to its target.

**Ends** at the first of:

| Event | End reason |
|---|---|
| Every calling room reaches its target | `the rooms reached their targets` |
| The trial ends without the drop | `not cooling: …` (then the wait) |
| A calling room warms 0.5 °F above its lowest | `warming: …` (then the wait) |
| After the trial, no calling room reaches a new low for 10 min | `leveled out: …` |
| The lockout lifts and a room calls for cooling | `cycle starting` (the cooling cycle starts that tick) |
| The lockout lifts and no room calls | `the cooling lockout lifted: …` |
| The setting is switched off | `turned off in settings` |
| Plenum restarts during the run | `Plenum restarted during the run`; the trial lives in memory, so the run is ended and the fan restored. The wait after a failed run is also forgotten |

There is no overall limit on a run that keeps cooling; the vent watchdog and the other ends below still apply. Every other end in [what ends a run](#what-ends-a-run) applies too. The start event lists the outdoor reading, the lockout threshold and each calling room with its temperature, target and trend before the run; the trial and the end events add each room's temperature now and its rate with the fan on, so the effect can be measured from the log after a few cold nights. A skip is logged once per lockout episode with its reason, for example `backing off for 42 more min after a run that did not cool`.

What to expect: on the night that prompted this, a room cooled about 30% faster with the fan on than with it off, so a run shortens the wait rather than removing it. The check exists for houses where the fan does not help at all.

## Checks before every run

- The system is on, or developer mode is on.
- No cycle is running.
- The thermostat is available, and its mode is not `off`. If you turned the HVAC off at the thermostat, Plenum leaves the fan alone too.
- With the fan mode: the thermostat reports the on mode (the saved one, or `on` when auto-detecting). With a fan switch: the switch reads `on` or `off`; an unavailable or missing switch holds the run back (`the fan switch … is unavailable`).
- The fan is not already on: in its on mode, or the switch reading `on`. If someone else has the fan on, Plenum neither starts a run nor ever turns their fan off.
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
| A cooling purge, and humidity rises to the limit, or the picked humidity sensor stops reporting | Ends now |
| A circulation run, and quiet hours or vacation begin | Ends now |
| The thermostat is turned off | Ends now |
| **Mode that runs the fan** is changed (fan mode runs only) | Ends now |
| A fan switch is picked, changed or cleared | Ends now (`fan switch setting changed`); the fan goes back the way the run started it, so a switch run turns its old switch off |
| A room reaches its hard limit and cannot be held | Ends now, `protection infeasible: …` |
| A held vent reaches **Max vent closed** | Ends now |
| System switched on or off, developer mode switched, a vacation starts, ends or hands over to welcome home, a database restore, the thermostat removed | Ends and the fan is restored (a run that was only simulated in developer mode is left alone; see below). With the system off this is Plenum's one cleanup write, the same exception the in-flight cycle cleanup makes |
| The fan mode changes to anything else after Plenum saw it on, or the fan switch is turned off | A **manual override**: the run ends and Plenum leaves the fan as you set it |
| The on mode never shows within 2 minutes of the command | Ends as `not confirmed`; one restore is sent in case the first command lands late |
| The thermostat becomes unavailable | The run stays open with no commands. It still ends at its planned length or at **Max vent closed**: held vents re-open on time, and the fan goes back once the thermostat is available again. A fan switch run carries on as usual |
| The fan switch becomes unavailable | The same: the run ends on time, and the switch is turned off once it is available again |
| Plenum restarts | The open run is reloaded from the database. If the fan still reads the on mode the run carries on, with its held vents remembered; if not, it is closed without touching the fan |

A restart starts the **Max vent closed** clock again for vents the run is holding.

## A fan that will not go back

A fan stuck on is the one way this feature can cost energy and humidity, so a restore that Home Assistant rejects is retried every minute, until it lands or the fan no longer reads the on mode. A fan switch that will not turn off is retried the same way, until it does or it reads `off`. The event log gets the first failure, a reminder about once an hour, and the success. No new fan run starts while a restore is still pending.

## Developer mode

[Developer mode](./system-modes.md#dev-mode) intercepts every fan command as usual (`Would set thermostat … fan mode → on`, or `Would turn on switch.…`), and Plenum skips confirmation and override detection because nothing changes in Home Assistant. Runs play out on paper. A run that started in developer mode never sends a real restore after developer mode is switched off, because its command never reached the thermostat. Switching developer mode **on** ends a real run first, while its restore can still reach the thermostat.

## Seeing it work

- **Dashboard:** a thermostat whose fan runs on its own shows a purple **Fan** badge. During a Plenum run, its card shows a **Fan** row such as *Fan after heating until 10:05 AM · 2 vents held closed*. A run in place of a locked-out cooling cycle reads *Fan cooling (AC locked out) until …*.
- **Logs:** every start, end (with the reason and what happened to the fan), skip, held room and restore failure is logged under the `fan` category. See [Observability](./observability.md).
- **API:** `GET /api/status` and the `zone_status` WebSocket event carry a `fan_run` object (kind, direction, start, planned end, fan mode, held vents, and the fan switch when one runs the fan) while a run is open.
- **Database:** every run is a row in the `fan_runs` table. Closed runs are pruned with the metrics retention setting; an open run is never pruned.

## Situations and outcomes

| Situation | What Plenum does |
|---|---|
| Heating cycle completes, purge after heating 5 min | Fan on 5 min. Rooms at or above target are held closed when the airflow floor allows, so the leftover heat goes to rooms still below target or with no target |
| Cooling cycle completes at 48% humidity (limit 60%), purge after cooling 2 min | Fan on 2 min; rooms at or below their cooling target are held |
| Cooling cycle completes at 65% humidity | No purge; logged as skipped |
| Cooling purge running, humidity climbs to 60% | The purge ends early |
| The thermostat reports no humidity and no humidity sensor is picked | The cooling purge runs; its start event says the limit was not applied, and the **Thermostats** page warns |
| A picked humidity sensor stops reporting | No cooling purge, and a running one ends, until it reports again |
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
| Someone turns the fan on by hand, at the thermostat or with the fan switch | Counts as activity; Plenum never starts a run and never turns it off |
| Someone changes the fan mode during a Plenum run | Manual override: the run ends and Plenum leaves the fan alone |
| Quiet hours | No circulation starts, and a running one ends at the start of quiet hours. Purges are unaffected |
| Vacation | Purges after the per-room safety cycles still run; circulation only with the opt-in |
| The off-time lockout is active | A purge still runs: it is the blower only, not the compressor |
| The thermostat reports no fan modes, and no fan switch is picked | Nothing happens; the **Thermostats** page warns and suggests picking a switch |
| A fan switch is picked | Runs turn it on and off instead of changing the thermostat's fan mode |
| Cold night, the lockout refuses a cooling cycle for a room at 72 °F (target 68), fan cooling on | Fan on; rooms at or below target are held; after 20 min the room must be 0.3 °F lower, then it runs on, with no limit, until it reaches target or makes no new low for 10 min |
| The same, but the room has not dropped 0.3 °F after 20 min | The run ends as `not cooling`; no new run for 60 min |
| The same, but the room warms 0.5 °F during the run | The run ends at once as `warming`; no new run for 60 min |
| The same, and it warms up past the lockout mid-run | The cooling cycle starts that tick; the fan run adds no off-time wait |
| Fan cooling on, but no cooling lockout is set | Nothing happens; the **Thermostats** page warns that the lockout is off |

## Related

- [Cycle engine](./cycle-engine.md) — where the fan step runs in each tick
- [Vent control](./vent-control.md) — the held-vent exception to "all vents open while idle"
- [Safety features](./safety.md) — the airflow floor and **Max vent closed**, which bound every hold
- [Thermostat settings](./thermostat-settings.md) — the rest of the per-thermostat settings
