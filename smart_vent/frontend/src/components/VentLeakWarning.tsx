// SPDX-License-Identifier: AGPL-3.0-or-later
import { useEffect, useState } from "react";
import { getVentLeaks, type VentLeakMode } from "../api";
import { useUnit } from "../contexts";

type Warned = VentLeakMode & { max_past_target_f: number };

/**
 * Leaky-vent warning on a room's page (Issue #806).
 *
 * A cycle keeps running until its calling room reaches target, and Plenum
 * never ends or slows it to protect another room. A room whose vent is already
 * closed still gets air past a leaky vent, so it can end up well past its own
 * target. When that happens often enough (the backend decides: at least
 * `min_events` cycles and `min_rate` of the room's closed-vent cycles in the
 * last `window_days` days), this names it, once per cycle type, so the user
 * can fix the cause. It renders nothing otherwise, and clears by itself once
 * the rate falls back under the threshold.
 */
export default function VentLeakWarning({ roomId }: { roomId: string }) {
  const { toDisplayDelta, unitLabel } = useUnit();
  const [warnings, setWarnings] = useState<Warned[]>([]);
  const [days, setDays] = useState(0);
  const [band, setBand] = useState(0);

  useEffect(() => {
    // StrictMode runs this twice; only the live run may write state.
    let cancelled = false;
    getVentLeaks(roomId)
      .then((r) => {
        if (cancelled) return;
        // A warning always comes with its worst reading; one without it
        // would have nothing true to say, so it is not shown.
        setWarnings(r.modes.filter((m): m is Warned => m.warning && m.max_past_target_f !== null));
        setDays(r.window_days);
        setBand(r.deadband_f);
      })
      .catch(() => {
        // Informational only: the room page works without it.
      });
    return () => {
      cancelled = true;
    };
  }, [roomId]);

  const delta = (f: number) => `${toDisplayDelta(f)}${unitLabel}`;

  return (
    <>
      {warnings.map((w) => {
        const heating = w.mode === "heating";
        // One template literal, so the sentence stays one text node.
        const text =
          `in ${w.leak_cycles} of the ${w.closed_cycles} ${w.mode} cycles in the last ${days} days ` +
          `where this room's vent was closed, the room still ${heating ? "rose" : "fell"} more than ` +
          `${delta(band)} ${heating ? "above" : "below"} target (up to ${delta(w.max_past_target_f)}). ` +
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
          </div>
        );
      })}
    </>
  );
}
