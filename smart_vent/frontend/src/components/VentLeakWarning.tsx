// SPDX-License-Identifier: AGPL-3.0-or-later
import { useEffect, useState } from "react";
import { getVentLeaks, resetVentLeaks, type VentLeakMode, type VentLeaks } from "../api";
import { useTimeZone, useUnit } from "../contexts";
import ConfirmDialog from "./ConfirmDialog";

type Warned = VentLeakMode & { max_past_target_f: number };

/** A warning always comes with its worst reading; one without it has nothing true to say. */
const isWarned = (m: VentLeakMode): m is Warned => m.warning && m.max_past_target_f !== null;

/**
 * Leaky-vent warning on a room's page (Issue #806).
 *
 * A cycle keeps running until its calling room reaches target, and Plenum
 * never ends or slows it to protect another room. A room whose vent is already
 * closed still gets air past a leaky vent, so it can end up well past its own
 * target. When that happens often enough (the backend decides: at least
 * `min_events` cycles and `min_rate` of the room's closed-vent cycles in the
 * last `window_days` days), this names it, once per cycle type, so the user
 * can fix the cause.
 *
 * After a fix, "I fixed it" restarts the count from now: the warning clears at
 * once, and a note shows the new count as it builds, so the user can see
 * whether the fix worked. The note goes away once the restart is older than the
 * window. Otherwise this renders nothing.
 */
export default function VentLeakWarning({ roomId }: { roomId: string }) {
  const { toDisplayDelta, unitLabel } = useUnit();
  const tz = useTimeZone();
  const [data, setData] = useState<VentLeaks | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [resetFailed, setResetFailed] = useState(false);

  useEffect(() => {
    // Only the live run may write state: a slow answer for a room the page has
    // left, or StrictMode's first run, is dropped.
    let cancelled = false;
    getVentLeaks(roomId)
      .then((r) => {
        if (!cancelled) setData(r);
      })
      .catch(() => {
        // Informational only: the room page works without it.
      });
    return () => {
      cancelled = true;
    };
  }, [roomId]);

  const restart = async () => {
    setConfirming(false);
    setResetting(true);
    setResetFailed(false);
    try {
      setData(await resetVentLeaks(roomId));
    } catch {
      setResetFailed(true);
    } finally {
      setResetting(false);
    }
  };

  if (!data) return null;
  const delta = (f: number) => `${toDisplayDelta(f)}${unitLabel}`;
  const warnings = data.modes.filter(isWarned);
  const count = (mode: VentLeakMode["mode"]) => {
    const m = data.modes.find((x) => x.mode === mode);
    return `${m?.leak_cycles ?? 0} of ${m?.closed_cycles ?? 0} ${mode}`;
  };

  return (
    <>
      {warnings.map((w) => {
        const heating = w.mode === "heating";
        // One template literal, so the sentence stays one text node.
        const text =
          `in ${w.leak_cycles} of the ${w.closed_cycles} ${w.mode} cycles in the last ${data.window_days} days ` +
          `where this room's vent was closed, the room still ${heating ? "rose" : "fell"} more than ` +
          `${delta(data.deadband_f)} ${heating ? "above" : "below"} target (up to ${delta(w.max_past_target_f)}). ` +
          `Air is getting past the closed vent. Check the vent seal and look for registers Plenum ` +
          `doesn't control.`;
        return (
          <div
            key={w.mode}
            className="card"
            data-testid={`vent-leak-${w.mode}`}
            role="status"
            style={{
              marginBottom: "1rem",
              borderColor: "var(--orange)",
              background: "var(--orange-light)",
            }}
          >
            <p className="text-sm" style={{ color: "var(--orange-text)" }}>
              <strong>⚠ Leaky vent ({w.mode}):</strong> {text}
            </p>
            <div className="flex gap-md" style={{ marginTop: ".6rem", alignItems: "center" }}>
              <button
                className="btn btn-secondary btn-sm"
                disabled={resetting}
                onClick={() => setConfirming(true)}
              >
                I fixed it, start counting again
              </button>
              {resetFailed && (
                <span className="text-sm" role="alert" style={{ color: "var(--red)" }}>
                  Couldn't restart the count. Try again.
                </span>
              )}
            </div>
          </div>
        );
      })}
      {data.counting_since && (
        <div
          className="card"
          data-testid="vent-leak-restarted"
          style={{
            marginBottom: "1rem",
            borderColor: "var(--gray-200)",
            background: "var(--gray-50)",
          }}
        >
          <p className="text-sm text-muted" title={tz.tooltip(data.counting_since)}>
            {`ℹ Leak count restarted ${tz.format(data.counting_since)}. Since then, ` +
              `${count("heating")} and ${count("cooling")} cycles with this room's vent closed went ` +
              `more than ${delta(data.deadband_f)} past target. The warning comes back at ` +
              `${data.min_events} or more of one type, if that is also at least ` +
              `${Math.round(data.min_rate * 100)}% of them.`}
          </p>
        </div>
      )}
      {confirming && (
        <ConfirmDialog
          title="Restart the leak count?"
          message="Heating and cooling cycles before now stop counting, so the warning clears. If the room keeps going past target with its vent closed, it comes back."
          confirmLabel="Restart count"
          onConfirm={() => void restart()}
          onCancel={() => setConfirming(false)}
        />
      )}
    </>
  );
}
