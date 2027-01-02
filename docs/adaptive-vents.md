# Adaptive vent control

Without adaptive control, Plenum uses two fixed rules: a room's vent closes when the room reaches target, and every scheduled, presence or hold room within its deadband rides along in another room's cycle. Both rules ignore what the room does next. Air already in the duct keeps arriving for a few minutes after the vent closes, the sensor lags, and a vent that doesn't seal fully keeps letting air in while the blower runs. A room can therefore end well past its target, and on a cold night a room that was overcooled then calls for heat. **Adaptive vent control** learns how each room heats, cools and drifts, and uses that to decide when to close its vent and whether the room joins another room's cycle.

> **Off by default.** Adaptive vent control runs for a room only when **both** its thermostat's switch and the room's own switch are on. With either off, the room keeps the fixed rules described above, and nothing about its cycles changes.

## Turning it on

| Setting | Where | Default | What it does |
|---|---|---|---|
| **Adaptive vent control** (thermostat) | **Thermostats** page → the thermostat's **Adaptive vent control** section | Off | Master switch for every room on this thermostat. While it is off, the room switches are disabled and every room keeps the fixed rules. |
| **Adaptive vent control** (room) | **Rooms** → edit a room | Off | Turns adaptive control on for this room. Works only once the thermostat's switch is on. A room that is off keeps the fixed rules, and the other rooms are not affected. |

Both switches are plain on/off values (`adaptive_vent_enabled` on the thermostat and on the room, set through the normal thermostat and room update endpoints). They are not exposed over [MQTT](./mqtt.md): they change how vents close and who joins a cycle, so they stay behind the web UI's and the API's authentication.

Learning runs whatever the switches say, so a room that has been in the house for a while can be ready the moment its switch is turned on.

## Learning period

Each room learns **heating and cooling separately**. For each cycle type, a room uses the fixed rules until it has **both**:

- **7 days** since its first usable cycle of that type, and
- **10 usable cycles** of that type.

A room can therefore be adaptive for cooling while it is still learning heating. Once both conditions are met, the estimates keep improving: every refit uses all the data Plenum still holds for the room (see [Background sampling](#background-sampling-and-retention)), not only the latest week.

A usable cycle is a finished cycle that ended normally with the room calling in it. Cycles that timed out, were aborted, or ended because the system was turned off are left out, and so are rooms that only took surplus air during the [minimum-runtime hold](./overflow-conditioning.md).

Plenum refits every room once a night (03:30 house time) and once a couple of minutes after the add-on starts. The engine reads the stored result; it does not recompute anything from raw samples on each tick.

## What is learned

All values are learned per room and per cycle type. Each one is fitted against the **outside gap** (outside temperature minus room temperature), because a room loses heat faster on a colder night. When there are too few points, or the fit explains too little, Plenum uses the median of what it has seen instead.

| Value | Meaning |
|---|---|
| **Delay** | Minutes from the vent opening until the room starts moving |
| **Open rate** | °F per minute the room moves with its vent open, learned separately for **0, 1 and 2 or more other vents open**, because a room changes more slowly when it shares the air |
| **Carry-over** | °F the room keeps moving in the ~7 minutes after its vent closes (air already in the duct, sensor lag). It happens even if the cycle ends |
| **Leak** | °F per minute the room keeps moving with its vent closed while the blower runs, including the [fan purge](./fan-circulation.md) after a cycle |
| **Idle drift** | °F per hour the room moves between cycles: no cycle, no fan purge, and not within 20 minutes of either. [Fan circulation](./fan-circulation.md#when-circulation-starts) counts as between cycles, because with circulation on that is what the house does between cycles (see [Idle drift and fan circulation](#idle-drift-and-fan-circulation)) |

Learning works from the **sensor-corrected** room temperature (reading + temperature offset), the same value the engine compares to target. Rates and amounts are temperature differences, stored in °F and shown in your display unit (1 °F of difference is 0.56 °C, with no 32° shift).

## How it decides

For a room that is adaptive for the running cycle type, each tick:

1. **Close early.** Plenum estimates how far the room will still move after its vent closes: carry-over, plus leak for the minutes the other open rooms still need. The vent closes once the room's temperature plus that amount reaches target. The amount is recalculated every tick and is never more than the [cap](#the-3f-cap).
2. **Correct live.** Once the room is past its delay and its vent has been open at least 4 minutes, Plenum uses the rate it is actually measuring in this cycle instead of the learned open rate, limited to between half and twice the learned rate so one sensor step can't swing it. This picks up the speed-up when another room's vent closes, and the effect of a bypass damper. A room with **no usable learned open rate** for the current case (nothing learned yet, or a learned rate of 0 or less, which usually means a few readings where the sensor did not move) counts as not learned yet: its measured rate is used only once it is at least 0.02 °F per minute, and until then the minutes it still needs are unknown. Unknown is the safe side: the other rooms then close on carry-over alone instead of assuming this room needs hours and closing up to the cap early.
3. **Check before the cycle ends.** If a room whose vent closed early is expected to finish **short** of target by more than 0.5 °F, its vent reopens and the cycle keeps running for that room. It then closes on carry-over alone, so it does not open and close repeatedly. For adaptive rooms this check replaces the usual reopen of a served room that drifts a full deadband past target (see [Cycle engine](./cycle-engine.md#what-a-tick-does)).
4. **Leave out or ride along.** When another room starts a cycle, a scheduled, presence or hold room within its deadband is **left out only if** its idle drift plus leak over the expected run is predicted to bring it to target by itself. Otherwise it rides along, as with the fixed rules. A room that was left out is **brought back once** per cycle if, past its delay, it isn't moving toward target at least half as fast as predicted (or is moving away). Rooms with no schedule, presence or hold stay out of cycles, as before.
5. **Minimum runtime.** If every room finishes before the thermostat's minimum runtime, rooms that closed early stay shut instead of being reopened to fill the time, **unless the [airflow floor](./safety.md#airflow-floor--dead-head-protection) needs them**; the floor always wins. Rooms are reopened for the floor in this order: first the one expected to finish furthest short of target, then the one with the smallest learned leak and carry-over.
6. **No outside reading.** See [Without an outside sensor](#without-an-outside-sensor).

Plenum writes these decisions to the **Logs → Events** tab, in °F:

- "Closed back bedroom vent 1.8°F early (carry-over 0.6, leak 1.2)"
- "Reopened back bedroom: would finish 0.7°F short of target"
- "Left main bedroom out of this cycle: predicted to drift to target"
- "Brought office back: drifting slower than predicted"

In a cycle's vent timeline, an early close is a normal `closed_reached_target` event whose reason starts with `adaptive early close`. The end-of-cycle reopen is `reopened_adaptive_end_check`, and a bring-back is `opened_adaptive_bring_back`.

### An example

The back bedroom targets 68 °F, it is 45 °F outside, and it is cooling along with the main bedroom. With the fixed rules its vent closes at 67.9 °F and the room keeps falling to about 65.3 °F within 15 minutes, then calls for heat. With adaptive control, its carry-over plus leak for the ~9 minutes the main bedroom still needs comes to about 2.4 °F, so its vent closes near 70.4 °F and the room settles close to 68 °F.

A room whose vent seals well (leak near 0) and has little carry-over closes at target, exactly as before.

## The 3°F cap

Closing early is **hard-capped at 3 °F (1.7 °C) before target**. However large the estimate, a vent never closes more than 3 °F short of target. The cap is fixed and cannot be changed, and the switches' help text states it.

## The calling room always reaches target

Adaptive control decides only when a room's **own** vent closes, reopens or joins. It never ends, shortens or slows a cycle to protect another room. A room whose vent closed early and is heading to finish short gets its vent reopened (step 3), and a room left out that isn't drifting as predicted is brought back (step 4).

## Thresholds in use

Each room's edit form on the **Rooms** page shows a read-only **Thresholds in use** table, with a column for heating and one for cooling:

| Row | Shows |
|---|---|
| **Status** | `Learning: 4/7 days, 6/10 cycles`, or `Adaptive` |
| **Closes vent early by (now)** | The early-close amount in use, with the cap |
| **Delay before room moves** | Minutes |
| **Carry-over after close** | °F |
| **Leak with vent closed (per min)** | °F per minute |
| **Open rate (0 / 1 / 2+ others open)** | °F per minute for each case |
| **Idle drift now (per hour)** | °F per hour at the current outside temperature |
| **Near target when another room cycles** | `Rides along` while learning; `Left out if predicted to reach target` once adaptive |

Each value carries a `learned` or `default` tag. When an adaptive room's idle drift is still `default`, a line under the table says why: either there has been no quiet time between cycles yet, or the longest quiet stretch so far (say 14 min) is shorter than the 20 minutes a measurement needs. The API gives the same as a `reason` on `idle_drift_f_per_hour` (`no_quiet_samples` or `quiet_too_short`, with `longest_quiet_min` and `needed_min`). An open rate of 0 or less is tagged `default`, because Plenum treats it as not learned yet (see step 2). While a cycle type is learning, the fixed rules are in charge, so its values show `—` and `default` (and the vent closes at target: early by 0). The table fills in even while the room's switch is off. The same data is available from `GET /api/rooms/{room_id}/adaptive`, with every amount in °F.

## Pre-cool / pre-heat

For a cycle type where a room is adaptive, step 4 decides whether the room sits out another room's cycle, so it **replaces** [pre-cool / pre-heat](./precool-presence.md) for that cycle type. The room's pre-cool / pre-heat settings show a note naming the cycle types adaptive control now decides, and are greyed out once both heating and cooling are adaptive. While a cycle type is still learning, pre-cool / pre-heat works as before.

## Background sampling and retention

The cycle history only records rooms while they are in a running cycle, which is not enough to see carry-over after the last vent closes, leak during a fan run, or drift with the system off. Plenum therefore samples **every room on every thermostat**, whatever the switches say:

- once a minute while a cycle or fan run is open, and for 20 minutes after it ends;
- every 5 minutes otherwise.

Each sample stores the room's raw sensor average and its temperature offset at the time, the outside temperature, whether the vent was open, the thermostat's mode, and what the room was doing (idle, calling, served, fan only, just after a cycle, or left out of a running cycle). Storing the offset beside the raw reading means that correcting an offset later does not make old samples wrong. A room with no fresh sensor reading is not sampled; an implausible outside reading is stored as empty and the sample is kept.

Samples follow **Metrics retention** (**Logs → Retention**, default 365 days, `0` keeps everything), the same window as cycle history; see [Retention](./observability.md#retention). Lowering it shortens what the learner can use.

### Idle drift and fan circulation

Idle drift is measured over stretches of at least 20 minutes in which the thermostat has no cycle and no fan purge, and which start at least 20 minutes after the last one ended (the carry-over and the purge's leak are not the room's own drift). Fan circulation runs and the minutes after them do count. Before this rule (issue #838), a circulation run every 10 or 15 idle minutes left no such stretch at all, so idle drift stayed at its default of 0 for every room. The rule is applied when the model is refitted, so samples recorded before it are used too.

If your thermostat cycles so often that it is never quiet for 20 minutes, idle drift stays at 0 and the Rooms page says so. A room is then left out of another room's cycle on leak alone, and is brought back if it does not move as predicted.

## Without an outside sensor

Adaptive control works without an outside temperature sensor (the house-wide picker at the top of the **Thermostats** page), with less to go on:

- **Early close** uses estimates that ignore outside temperature (the medians of what was learned).
- **Leave out or ride along** falls back to the fixed rules: a near-target room rides along.

The same applies for any tick where the outside sensor has no plausible reading.

## Temperature offset

A room's **temperature offset** is a sensor correction: if a sensor reads 1 °F high, set the offset to −1. It is not a way to make a vent close early. Adaptive control works from the corrected reading and handles drift after the vent closes itself, so an offset used for drift would be counted twice. The **Rooms** page warns when the offset is larger than 2 °F. See [Rooms & zones](./rooms-and-zones.md#what-a-room-carries).
