// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * The Thermostats page's fan settings (Issue #779): keep the fan running for a
 * few minutes after a cycle, and circulate the air when the fan has sat idle.
 * The defaults, bounds and Save-time validation live in `../fan`.
 *
 * Every value here is a whole number, a house-local "HH:MM", a bool or a fan
 * mode name, except the lockout fan cooling's minimum drop (Issue #805): a
 * temperature delta the form holds in display units. All are sent exactly as
 * typed; the backend converts the drop at its write boundary.
 */

import {
  useEffect,
  useState,
  type ChangeEvent,
  type CSSProperties,
  type Dispatch,
  type SetStateAction,
} from "react";
import { getEntityStates, type EntityState, type ThermostatConfig } from "../api";
import { useUnit } from "../contexts";
import {
  FAN_CIRCULATION_MAX_MIN,
  FAN_DEFAULT_IDLE_MIN,
  FAN_DEFAULT_MAX_HUMIDITY,
  FAN_IDLE_MAX_MIN,
  FAN_IDLE_MIN_MIN,
  FAN_LOCKOUT_BACKOFF_MAX_MIN,
  FAN_LOCKOUT_DEFAULT_BACKOFF_MIN,
  FAN_LOCKOUT_DEFAULT_MIN_DROP_F,
  FAN_LOCKOUT_RISE_F,
  FAN_LOCKOUT_DEFAULT_TRIAL_MIN,
  FAN_LOCKOUT_DEFAULT_CHECK_MIN,
  FAN_LOCKOUT_TRIAL_MAX_MIN,
  FAN_LOCKOUT_TRIAL_MIN_MIN,
  FAN_LOCKOUT_CHECK_MAX_MIN,
  FAN_LOCKOUT_CHECK_MIN_MIN,
  FAN_PURGE_MAX_MIN,
  fanFeatureOn,
} from "../fan";
import Alert from "./Alert";
import { MoreHint } from "./CollapsibleSection";
import EntityPicker from "./EntityPicker";
import { ZoneHint } from "./Time";

// Each label is a bottom-justified column, so when one caption wraps to two
// lines the inputs in the row still line up (the Welcome home pattern).
const FIELD_STYLE: CSSProperties = {
  flex: "1 1 140px",
  display: "flex",
  flexDirection: "column",
  justifyContent: "flex-end",
};
const ROW_STYLE: CSSProperties = {
  display: "flex",
  gap: ".75rem",
  marginTop: ".5rem",
  flexWrap: "wrap",
  alignItems: "flex-end",
};
const SUBHEAD_STYLE: CSSProperties = { fontWeight: 600, marginTop: ".75rem" };

type MinutesField =
  | "fan_purge_heat_min"
  | "fan_purge_cool_min"
  | "fan_circulation_min"
  | "fan_circulation_idle_min"
  | "fan_lockout_cooling_check_min"
  | "fan_lockout_cooling_trial_min"
  | "fan_lockout_cooling_backoff_min";

/** A cleared number input parses to NaN; show it as empty rather than "NaN". */
const shown = (value: number) => (Number.isNaN(value) ? "" : value);

/** What the live thermostat reports about its fan. */
interface FanFacts {
  modes: string[];
  humidity: number | null;
  /** ecobee's own "Fan Min On Time" (minutes an hour), where the integration shows it. */
  fanMinOnTime: number | null;
}

/** A finite number, or null. */
const finite = (raw: unknown) => (typeof raw === "number" && Number.isFinite(raw) ? raw : null);

/** Entities a fan run can turn on and off instead of the thermostat's fan
 * mode. A module constant: EntityPicker refetches when its domains change. */
const FAN_SWITCH_DOMAINS = ["switch", "fan", "input_boolean"];

/**
 * One picked entity's live state, read whenever the pick changes: null while
 * nothing is picked or the read is in flight, `state: null` when Home
 * Assistant has none. It fills a hint, never a form value, so a late read
 * cannot clobber anything typed.
 */
function useLiveState(entityId: string | null) {
  const [read, setRead] = useState<{ id: string; state: EntityState | null } | null>(null);
  useEffect(() => {
    if (entityId === null) return;
    // <StrictMode> runs setup → cleanup → setup; `cancelled` drops the loser.
    let cancelled = false;
    getEntityStates([entityId])
      .then((states) => {
        if (!cancelled) setRead({ id: entityId, state: states[entityId] ?? null });
      })
      .catch(() => {
        if (!cancelled) setRead({ id: entityId, state: null });
      });
    return () => {
      cancelled = true;
    };
  }, [entityId]);
  // A read for an earlier pick is not shown against the current one.
  return read !== null && read.id === entityId ? read : null;
}

export default function FanSettings({
  entityId,
  form,
  setForm,
  lockoutSectionId,
}: {
  entityId: string;
  form: ThermostatConfig;
  setForm: Dispatch<SetStateAction<ThermostatConfig>>;
  /** DOM id of the section that holds the cooling lockout, for a link. */
  lockoutSectionId?: string;
}) {
  const { unitLabel, toDisplayDelta } = useUnit();
  // Read once on mount. The facts fill the fan-mode options and the notice
  // below, never a form value, so a late or failed read cannot overwrite
  // anything typed — there is no form value for it to clobber.
  const [facts, setFacts] = useState<FanFacts | null>(null);
  const [factsFailed, setFactsFailed] = useState(false);
  useEffect(() => {
    // <StrictMode> (main.tsx) runs setup → cleanup → setup; without
    // `cancelled` the first read could land after the second.
    let cancelled = false;
    getEntityStates([entityId])
      .then((states) => {
        if (cancelled) return;
        const attrs = states[entityId]?.attributes ?? {};
        const raw = attrs.fan_modes;
        setFacts({
          modes: Array.isArray(raw)
            ? raw.filter((m): m is string => typeof m === "string" && m !== "")
            : [],
          humidity: finite(attrs.current_humidity),
          fanMinOnTime: finite(attrs.fan_min_on_time),
        });
      })
      .catch(() => {
        if (!cancelled) setFactsFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [entityId]);

  // The picked humidity sensor and fan switch, with their live state for the
  // hints below them.
  const sensorId = form.fan_humidity_entity_id ?? null;
  const sensorRead = useLiveState(sensorId);
  const sensorValue = sensorRead === null ? null : finite(sensorRead.state?.numeric);
  const switchId = form.fan_entity_id ?? null;
  const switchRead = useLiveState(switchId);
  const switchState = switchRead?.state?.state ?? null;

  const id = (suffix: string) => `thermo-${entityId}-fan-${suffix}`;
  const minutes = (key: MinutesField, fallback: number) => ({
    value: shown(form[key] ?? fallback),
    onChange: (e: ChangeEvent<HTMLInputElement>) => {
      const value = parseFloat(e.target.value);
      setForm((f) => ({ ...f, [key]: value }));
    },
  });

  const coolingRunOn = (form.fan_purge_cool_min ?? 0) > 0;
  const lockoutFanOn = form.fan_lockout_cooling_enabled ?? false;
  // The form holds the drop in display units; an older backend sends none.
  const lockoutDrop =
    form.fan_lockout_cooling_min_drop ?? toDisplayDelta(FAN_LOCKOUT_DEFAULT_MIN_DROP_F);
  const circulationOn = (form.fan_circulation_min ?? 0) > 0;
  // undefined only comes from an older backend that has no such column.
  const humidityLimit =
    form.fan_purge_max_humidity === undefined
      ? FAN_DEFAULT_MAX_HUMIDITY
      : form.fan_purge_max_humidity;
  const quietStart = form.fan_circulation_quiet_start ?? null;
  const quietEnd = form.fan_circulation_quiet_end ?? null;

  const onMode = form.fan_on_mode ?? null;
  const modes = facts?.modes ?? [];
  const detected = modes.find((m) => m.toLowerCase() === "on") ?? null;
  // A saved mode the thermostat does not report (or could not be read) stays
  // selectable, so the picker never shows a choice the form does not hold.
  const options = onMode !== null && !modes.includes(onMode) ? [...modes, onMode] : modes;

  // Every notice is about the thermostat's fan modes, so none applies while
  // a fan switch runs the fan instead.
  let notice = "";
  if (switchId === null) {
    if (factsFailed) {
      notice =
        "Couldn't read this thermostat's fan modes from Home Assistant, so the fan mode list only shows the saved choice.";
    } else if (facts !== null && modes.length === 0) {
      notice =
        "Home Assistant reports no fan modes for this thermostat, so Plenum cannot run its fan through it. Pick a switch that runs the fan below, or these settings do nothing.";
    } else if (facts !== null && onMode !== null && !modes.includes(onMode)) {
      notice = `This thermostat does not report the fan mode "${onMode}", so fan runs wait until it does. Pick another mode below.`;
    } else if (facts !== null && onMode === null && detected === null) {
      notice = `This thermostat has no fan mode called "on" (it reports ${modes.join(", ")}). Pick the mode that runs its fan below.`;
    }
  }

  return (
    <div className="form-group" style={{ maxWidth: 560 }} data-testid="fan-settings-group">
      {notice &&
        (fanFeatureOn(form) ? (
          <Alert variant="warning" testId="fan-notice">
            {notice}
          </Alert>
        ) : (
          <div className="form-hint" data-testid="fan-notice">
            {notice}
          </div>
        ))}

      <div className="text-sm" style={SUBHEAD_STYLE}>
        After a cycle
      </div>
      <div style={ROW_STYLE}>
        <label style={FIELD_STYLE}>
          <span className="form-hint" style={{ display: "block" }}>
            Run the fan after heating (min)
          </span>
          <input
            id={id("heat")}
            className="form-control"
            type="number"
            min={0}
            max={FAN_PURGE_MAX_MIN}
            step={1}
            {...minutes("fan_purge_heat_min", 0)}
          />
        </label>
        <label style={FIELD_STYLE}>
          <span className="form-hint" style={{ display: "block" }}>
            Run the fan after cooling (min)
          </span>
          <input
            id={id("cool")}
            className="form-control"
            type="number"
            min={0}
            max={FAN_PURGE_MAX_MIN}
            step={1}
            {...minutes("fan_purge_cool_min", 0)}
          />
        </label>
        <label style={FIELD_STYLE}>
          <span className="form-hint" style={{ display: "block" }}>
            Not after cooling at or above humidity (%)
          </span>
          <input
            id={id("humidity")}
            className="form-control"
            type="number"
            min={1}
            max={100}
            step={1}
            placeholder="No limit"
            value={humidityLimit === null ? "" : shown(humidityLimit)}
            disabled={!coolingRunOn}
            onChange={(e) => {
              const raw = e.target.value;
              setForm((f) => ({
                ...f,
                fan_purge_max_humidity: raw === "" ? null : parseFloat(raw),
              }));
            }}
          />
        </label>
      </div>
      <div className="form-hint">
        When a heating or cooling cycle ends, keep the fan running for this long to move the heat or
        cold still in the furnace, coil and ducts into the house. 0 = off.
      </div>
      <MoreHint>
        A room the extra air would push past its target has its vents held closed for the rest of
        the run, as far as the airflow floor allows; if a room at the edge of its comfort band
        cannot be held, the run stops early. Running the fan after cooling also blows the water left
        on the coil back into the house, so that run is skipped, or stopped, once indoor humidity
        reaches the limit. Leave the limit blank for none.
      </MoreHint>
      {sensorId === null && facts?.humidity != null && (
        <div className="form-hint" data-testid="fan-humidity-now">
          {`This thermostat reads ${Math.round(facts.humidity)}% indoor humidity right now.`}
        </div>
      )}
      {coolingRunOn &&
        humidityLimit !== null &&
        sensorId === null &&
        facts !== null &&
        facts.humidity === null && (
          <Alert variant="warning" testId="fan-humidity-missing">
            {`This thermostat reports no humidity, so the ${humidityLimit}% limit does nothing and the fan runs after cooling whatever the humidity. Pick a humidity sensor below to use the limit.`}
          </Alert>
        )}
      <div style={{ ...ROW_STYLE, maxWidth: 420 }}>
        <div style={{ flex: "1 1 280px" }}>
          <label htmlFor={id("humidity-sensor")} className="form-hint" style={{ display: "block" }}>
            Read humidity from
          </label>
          {sensorId === null ? (
            <EntityPicker
              id={id("humidity-sensor")}
              domain="sensor"
              deviceClass="humidity"
              placeholder="The thermostat (search for a sensor)"
              disabled={!coolingRunOn}
              onSelect={(picked) => setForm((f) => ({ ...f, fan_humidity_entity_id: picked }))}
            />
          ) : (
            <div style={{ display: "flex", gap: ".5rem", alignItems: "center", flexWrap: "wrap" }}>
              <code id={id("humidity-sensor")} data-testid="fan-humidity-sensor">
                {sensorId}
              </code>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => setForm((f) => ({ ...f, fan_humidity_entity_id: null }))}
              >
                Use the thermostat
              </button>
            </div>
          )}
        </div>
      </div>
      {sensorRead !== null && (
        <div className="form-hint" data-testid="fan-humidity-sensor-now">
          {sensorValue === null
            ? `Home Assistant has no reading from ${sensorRead.id} right now. The fan does not run after cooling until it reports.`
            : `${sensorRead.id} reads ${Math.round(sensorValue)}% right now.`}
        </div>
      )}
      <div className="form-hint">
        The limit reads the thermostat&rsquo;s own humidity unless you pick a sensor.
      </div>
      <MoreHint>
        Pick one if the thermostat reports none, or if you have one at the main return, which reads
        the whole house&rsquo;s air. If a picked sensor stops reporting, the fan does not run after
        cooling until it reports again.
      </MoreHint>

      <div className="text-sm" style={SUBHEAD_STYLE}>
        Air circulation
      </div>
      {facts?.fanMinOnTime != null && facts.fanMinOnTime > 0 && (
        <div className="form-hint" data-testid="fan-min-on-time">
          {`This thermostat already runs its fan ${Math.round(facts.fanMinOnTime)} minutes an hour on its own (its Fan Min On Time setting). Plenum counts those runs as fan time, so circulation here rarely starts; set one of the two to 0 so it is clear which one runs the fan.`}
        </div>
      )}
      <div style={ROW_STYLE}>
        <label style={FIELD_STYLE}>
          <span className="form-hint" style={{ display: "block" }}>
            Circulate for (min)
          </span>
          <input
            id={id("circulation")}
            className="form-control"
            type="number"
            min={0}
            max={FAN_CIRCULATION_MAX_MIN}
            step={1}
            {...minutes("fan_circulation_min", 0)}
          />
        </label>
        <label style={FIELD_STYLE}>
          <span className="form-hint" style={{ display: "block" }}>
            Once the fan has been idle for (min)
          </span>
          <input
            id={id("idle")}
            className="form-control"
            type="number"
            min={FAN_IDLE_MIN_MIN}
            max={FAN_IDLE_MAX_MIN}
            step={5}
            disabled={!circulationOn}
            {...minutes("fan_circulation_idle_min", FAN_DEFAULT_IDLE_MIN)}
          />
        </label>
      </div>
      <div style={ROW_STYLE}>
        <label style={FIELD_STYLE}>
          <span className="form-hint" style={{ display: "block" }}>
            Quiet hours from
          </span>
          <input
            id={id("quiet-start")}
            className="form-control"
            type="time"
            value={quietStart ?? ""}
            disabled={!circulationOn}
            onChange={(e) =>
              setForm((f) => ({ ...f, fan_circulation_quiet_start: e.target.value || null }))
            }
          />
        </label>
        <label style={FIELD_STYLE}>
          <span className="form-hint" style={{ display: "block" }}>
            to
          </span>
          <input
            id={id("quiet-end")}
            className="form-control"
            type="time"
            value={quietEnd ?? ""}
            disabled={!circulationOn}
            onChange={(e) =>
              setForm((f) => ({ ...f, fan_circulation_quiet_end: e.target.value || null }))
            }
          />
        </label>
        <ZoneHint />
        {(quietStart !== null || quietEnd !== null) && (
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={!circulationOn}
            onClick={() =>
              setForm((f) => ({
                ...f,
                fan_circulation_quiet_start: null,
                fan_circulation_quiet_end: null,
              }))
            }
          >
            No quiet hours
          </button>
        )}
      </div>
      <label
        style={{
          display: "flex",
          alignItems: "center",
          gap: ".5rem",
          cursor: "pointer",
          marginTop: ".5rem",
        }}
      >
        <input
          id={id("vacation")}
          type="checkbox"
          checked={form.fan_circulation_in_vacation ?? false}
          disabled={!circulationOn}
          onChange={(e) =>
            setForm((f) => ({ ...f, fan_circulation_in_vacation: e.target.checked }))
          }
        />
        <span>Also circulate during vacation</span>
      </label>
      <div className="form-hint">
        When neither a cycle nor the fan has run for the idle time, run the fan on its own for this
        long to even out the rooms and keep the air moving. 0 = off.
      </div>
      <MoreHint>
        It never runs during quiet hours (house time; overnight windows such as 22:00 to 07:00
        work), while the thermostat is off, or during vacation unless ticked. Rooms the mixing would
        push past their target are held closed the same way.
      </MoreHint>

      <div className="text-sm" style={SUBHEAD_STYLE}>
        When it is too cold outside to run the AC
      </div>
      <label
        style={{
          display: "flex",
          alignItems: "center",
          gap: ".5rem",
          cursor: "pointer",
          marginTop: ".5rem",
        }}
      >
        <input
          id={id("lockout")}
          type="checkbox"
          checked={lockoutFanOn}
          onChange={(e) =>
            setForm((f) => ({ ...f, fan_lockout_cooling_enabled: e.target.checked }))
          }
        />
        <span>Cool with the fan while the cold keeps the AC locked out</span>
      </label>
      {lockoutFanOn && form.cooling_lockout_below_f == null && (
        <Alert variant="warning" testId="fan-lockout-no-lockout">
          {
            "The cooling lockout is off for this thermostat, so it never stops the AC and the fan never runs in its place. Set it under Equipment protection."
          }
        </Alert>
      )}
      <div style={ROW_STYLE}>
        <label style={FIELD_STYLE}>
          <span className="form-hint" style={{ display: "block" }}>
            Give it this long to start cooling (min)
          </span>
          <input
            id={id("lockout-trial")}
            className="form-control"
            type="number"
            min={FAN_LOCKOUT_TRIAL_MIN_MIN}
            max={FAN_LOCKOUT_TRIAL_MAX_MIN}
            step={1}
            disabled={!lockoutFanOn}
            {...minutes("fan_lockout_cooling_trial_min", FAN_LOCKOUT_DEFAULT_TRIAL_MIN)}
          />
        </label>
        <label style={FIELD_STYLE}>
          <span className="form-hint" style={{ display: "block" }}>
            {`Rooms must drop at least (${unitLabel})`}
          </span>
          <input
            id={id("lockout-drop")}
            className="form-control"
            type="number"
            min={0.1}
            step={0.1}
            disabled={!lockoutFanOn}
            value={shown(lockoutDrop)}
            onChange={(e) => {
              const value = parseFloat(e.target.value);
              setForm((f) => ({ ...f, fan_lockout_cooling_min_drop: value }));
            }}
          />
        </label>
      </div>
      <div style={ROW_STYLE}>
        <label style={FIELD_STYLE}>
          <span className="form-hint" style={{ display: "block" }}>
            After that, stop once they have not dropped for (min)
          </span>
          <input
            id={id("lockout-check")}
            className="form-control"
            type="number"
            min={FAN_LOCKOUT_CHECK_MIN_MIN}
            max={FAN_LOCKOUT_CHECK_MAX_MIN}
            step={1}
            disabled={!lockoutFanOn}
            {...minutes("fan_lockout_cooling_check_min", FAN_LOCKOUT_DEFAULT_CHECK_MIN)}
          />
        </label>
        <label style={FIELD_STYLE}>
          <span className="form-hint" style={{ display: "block" }}>
            If it did not cool, wait (min)
          </span>
          <input
            id={id("lockout-backoff")}
            className="form-control"
            type="number"
            min={0}
            max={FAN_LOCKOUT_BACKOFF_MAX_MIN}
            step={5}
            disabled={!lockoutFanOn}
            {...minutes("fan_lockout_cooling_backoff_min", FAN_LOCKOUT_DEFAULT_BACKOFF_MIN)}
          />
        </label>
      </div>
      <div className="form-hint">
        When the cooling lockout refuses to run the AC because it is too cold outside, run the fan
        on its own instead, like a short cooling cycle, to bring the warm rooms down with cooler air
        from the rest of the house and the ducts.
      </div>
      <MoreHint>
        {`The run gets the first time above to start cooling: by then the rooms that asked for cooling must have dropped by at least the amount shown, or the fan stops and waits before it tries again. A run that is cooling keeps going past that time, with no limit, for as long as any of those rooms keeps reaching a new low; once none has dropped for the second time, they have leveled out and the fan stops. A sensor flicking one step up and back does not count as a drop. It also stops at once when one of those rooms warms ${shown(toDisplayDelta(FAN_LOCKOUT_RISE_F))}${unitLabel} above the lowest it read (and then waits), when the rooms reach their target, or when it is warm enough outside for the AC again, so the AC can start straight away. Rooms already at their target are held closed the same way as above. Quiet hours do not apply: this runs in place of a cooling cycle. Each run's temperatures and rates are in the log.`}
        {lockoutSectionId && (
          <>
            {" "}
            <a href={`#${lockoutSectionId}`}>Cooling lockout setting</a>
          </>
        )}
      </MoreHint>

      <div className="text-sm" style={SUBHEAD_STYLE}>
        What runs the fan
      </div>
      <div style={ROW_STYLE}>
        <label style={{ ...FIELD_STYLE, maxWidth: 280 }}>
          <span className="form-hint" style={{ display: "block" }}>
            Mode that runs the fan
          </span>
          <select
            id={id("mode")}
            className="form-control"
            value={onMode ?? ""}
            disabled={switchId !== null}
            onChange={(e) => setForm((f) => ({ ...f, fan_on_mode: e.target.value || null }))}
          >
            <option value="">{`Auto-detect (${detected ?? "on"})`}</option>
            {options.map((m) => (
              <option key={m} value={m}>
                {modes.includes(m) ? m : `${m} (not reported)`}
              </option>
            ))}
          </select>
        </label>
        <div style={{ ...FIELD_STYLE, flex: "1 1 240px" }}>
          <label htmlFor={id("switch")} className="form-hint" style={{ display: "block" }}>
            Or a switch that runs the fan
          </label>
          {switchId === null ? (
            <EntityPicker
              id={id("switch")}
              domain={FAN_SWITCH_DOMAINS}
              placeholder="None (search to pick a switch)"
              onSelect={(picked) => setForm((f) => ({ ...f, fan_entity_id: picked }))}
            />
          ) : (
            <div style={{ display: "flex", gap: ".5rem", alignItems: "center", flexWrap: "wrap" }}>
              <code id={id("switch")} data-testid="fan-switch">
                {switchId}
              </code>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => setForm((f) => ({ ...f, fan_entity_id: null }))}
              >
                Use the fan mode
              </button>
            </div>
          )}
        </div>
      </div>
      {switchRead !== null && (
        <div className="form-hint" data-testid="fan-switch-now">
          {switchState === "on" || switchState === "off"
            ? `${switchRead.id} is ${switchState} right now.`
            : `Home Assistant has no state for ${switchRead.id} right now, so fan runs wait until it reports.`}
        </div>
      )}
      <div className="form-hint">
        Plenum switches the thermostat&rsquo;s fan to this mode for each run, then back to the mode
        it found, usually auto.
      </div>
      <MoreHint>
        If Home Assistant cannot set this thermostat&rsquo;s fan, or something else runs the blower
        (a relay on the fan wire, or a helper an automation follows), pick that switch instead: each
        run turns it on and, at the end, off. Pick the switch for the furnace or air handler blower,
        not a ceiling fan. If you change the fan yourself during a run, Plenum leaves your choice
        alone. A cycle starting always ends the run first.
      </MoreHint>
    </div>
  );
}
