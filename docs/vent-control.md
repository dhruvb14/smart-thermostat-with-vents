# Vent control methods

Every vent stores how Plenum should actually open and close it. The right method depends on which services the vent's Home Assistant integration exposes.

## The four methods

| Method | How "open" is sent | How "close" is sent | When to use |
|---|---|---|---|
| **`open_close`** (default) | `cover.open_cover` | `cover.close_cover` | Standard covers that support the basic open/close service pair. This is what most HA cover integrations implement. |
| **`set_position`** | `cover.set_cover_position` with `position=100` | `cover.set_cover_position` with `position=0` | Vents that expose a position attribute (0–100) but don't implement the open/close shortcuts. |
| **`set_tilt_position`** | `cover.set_cover_tilt_position` with `tilt_position=100` | `cover.set_cover_tilt_position` with `tilt_position=0` | Flair vents via the [RobertD502 HACS integration](https://github.com/RobertD502/home-assistant-flair) and any other cover that reports **`current_tilt_position`** instead of `current_position`. |
| **`toggle`** | `cover.toggle` | `cover.toggle` | Stateful vents that flip between open and closed on the same service call. Use only if neither pair of services above works. |

## Picking the right method

In the UI, the vent row has a **Test** button that lets you trial a method before saving. If a vent opens but the UI keeps showing it as closed, the attribute you're reading doesn't match — try `set_tilt_position` for Flair vents, or `set_position` for standard position-based covers.

## How Plenum reads vent state

Plenum judges whether a vent is passing air using the attribute that matches its own configured `control_method` — it does not check both position attributes on every vent. A `set_tilt_position` vent is read from `current_tilt_position`; a `set_position` vent is read from `current_position`; `open_close` and `toggle` vents have no position attribute to read and fall back to HA's plain cover `state` (`open`/`closed`). If the matching attribute is present but the value can't be read, or the control method doesn't use one, Plenum also falls back to `state`. That's why `set_tilt_position` is the right choice for Flair — the integration reports tilt, not position, and picking the wrong method means Plenum is reading an attribute the vent never updates.

## Vents between cycles

While no cycle runs, every vent in the zone is open, so the air handler always has a full duct path. With a **reconciliation interval** set, the idle pass re-opens any vent it finds closed and logs it under `reconcile`.

The one exception is a [fan run](./fan-circulation.md#comfort-protection). A fan purge or circulation run may hold a room's vents closed so the moving air does not push that room past its target. The idle pass leaves those vents alone, and the run re-opens them when it ends. A hold never drops the zone below the [airflow floor](./safety.md#airflow-floor--dead-head-protection), and **Max vent closed** bounds it.

## Leaky vents

A cycle runs until its calling room reaches target. Plenum closes each other room's vent when that room reaches its own target, but a vent that does not seal, or a register Plenum does not control, still lets air in. Such a room keeps heating (or cooling) with its vent shut and can end well past its target. On a cold night an overheated room then wants cooling, and the [outdoor cooling lockout](./safety.md#outdoor-temperature-cooling-lockout) blocks it.

Plenum does **not** end or slow a cycle to protect that room: the calling room always reaches its target. Instead, the room's page (**Rooms → Configure sensors & vents**) shows a **Leaky vent** warning when this happens often, separately for heating and for cooling:

> ⚠ **Leaky vent (heating):** in 7 of the 18 heating cycles in the last 14 days where this room's vent was closed, the room still rose more than 2°F above target (up to 4.5°F). Air is getting past the closed vent. Check the vent seal and look for registers Plenum doesn't control.

How it is counted, over the last **14 days** of finished cycles:

- A **closed-vent cycle** is a cycle the room took part in where Plenum closed its vent on reaching target, for the part of the cycle until the vent opened again (the minimum-runtime hold or a drift reopen) or the cycle ended. Rooms that were only opened to absorb air during the [minimum-runtime hold](./overflow-conditioning.md) do not count.
- A **leak** is a closed-vent cycle where a per-minute reading of the room (with its **temperature offset** applied, as the engine reads it) went more than the room's **deadband** past target while the vent was closed: above target in heating, below it in cooling. The deadband is the room's own override if set, otherwise the thermostat's.
- The warning shows when there are at least **5** leaks **and** they are at least **25%** of the room's closed-vent cycles of that type. It clears by itself once that is no longer true.

**After a fix**, press **I fixed it, start counting again** on the warning and confirm. Heating and cooling cycles from before that moment stop counting for this room, so the warning clears at once. Until the restart is 14 days old, a note shows the new count as it builds (for example *Leak count restarted 1/1/2027, 6:15 PM. Since then, 0 of 3 heating and 0 of 0 cooling cycles with this room's vent closed went more than 2°F past target*), so you can see whether the fix worked. If the room keeps leaking, the warning comes back under the same rule. The API is `POST /api/rooms/{room_id}/vent-leaks/reset`; the GET reports the restart as `counting_since`.

The thresholds are fixed for now. Only readings taken while the cycle runs are counted, so a room that keeps drifting after the cycle ends may leak more than the count shows. The same numbers are available from `GET /api/rooms/{room_id}/vent-leaks` and its MCP tool.

The warning points at the hardware. To have Plenum allow for a leak it cannot fix, turn on [adaptive vent control](./adaptive-vents.md): it learns each room's leak and carry-over and closes the vent early by that much (never more than 3°F).

## What happens on failure

If a single vent fails to open or close, Plenum logs the error with the entity ID and control method and moves on. A misconfigured method on one vent does not abort the cycle or affect other vents in the room. The event always says why: the error's own text, or, when the error has none, a stand-in such as `timed out with no answer`. Its details carry `error` and `error_type` (for example `TimeoutError`). When Home Assistant takes longer than 10 s to answer a vent command (a cloud vent's API is often the slow part), the reason reads `Home Assistant did not answer within 10 s`.
