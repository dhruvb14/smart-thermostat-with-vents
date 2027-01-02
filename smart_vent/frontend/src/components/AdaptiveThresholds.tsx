// SPDX-License-Identifier: AGPL-3.0-or-later
import type { AdaptiveCycleType, AdaptiveValue, RoomAdaptive } from "../api";
import { useUnit } from "../contexts";

type Tag = AdaptiveValue["source"] | null;
interface Cell {
  text: string;
  tag: Tag;
}

const DASH = "—";

/**
 * The read-only "Thresholds in use" table on a room's edit page (Issue #808):
 * for heating and cooling, whether the room is still learning or adaptive, and
 * each value adaptive vent control uses right now, tagged "default" or
 * "learned". While a cycle type is learning the room runs today's rules, so
 * its values show "—" (nothing in use) and "default".
 *
 * Every number from the API is a °F DELTA (amount or rate), so it is shown
 * with `toDisplayDelta`, never `toDisplay`. The only absolute temperature is
 * the outside reading the idle drift was evaluated at, shown with `fmtTemp`.
 */
export default function AdaptiveThresholds({ data }: { data: RoomAdaptive }) {
  const { toDisplayDelta, fmtTemp, unitLabel } = useUnit();
  const delta = (f: number) => `${toDisplayDelta(f)}${unitLabel}`;
  const val = (v: AdaptiveValue, fmt: (n: number) => string): Cell => ({
    text: v.value === null ? DASH : fmt(v.value),
    tag: v.source,
  });

  const rows: { label: string; cell: (c: AdaptiveCycleType) => Cell }[] = [
    {
      label: "Status",
      cell: (c) =>
        c.status === "adaptive"
          ? { text: "Adaptive", tag: "learned" }
          : {
              text:
                `Learning: ${Math.floor(c.days_used)}/${c.days_needed} days, ` +
                `${c.cycles_used}/${c.cycles_needed} cycles`,
              tag: null,
            },
    },
    {
      label: "Closes vent early by (now)",
      cell: (c) => {
        const v = val(c.early_close_now_f, delta);
        if (c.status !== "adaptive") return v;
        return { ...v, text: `${v.text} (cap ${delta(c.early_close_cap_f)})` };
      },
    },
    {
      label: "Delay before room moves",
      cell: (c) => val(c.delay_min, (n) => `${Math.round(n * 10) / 10} min`),
    },
    { label: "Carry-over after close", cell: (c) => val(c.carry_over_f, delta) },
    {
      label: "Leak with vent closed (per min)",
      cell: (c) => val(c.leak_f_per_min, (n) => `${delta(n)}/min`),
    },
    {
      label: "Open rate (0 / 1 / 2+ others open)",
      cell: (c) => {
        const rates = (["0", "1", "2"] as const).map((k) => c.open_rate_f_per_min[k]);
        if (rates.every((r) => r.value === null)) return { text: DASH, tag: "default" };
        const text = rates
          // Two decimals each, so 0.10 / 0.08 line up instead of 0.1 / 0.08.
          .map((r) => (r.value === null ? DASH : toDisplayDelta(r.value).toFixed(2)))
          .join(" / ");
        return {
          text: `${text}${unitLabel}/min`,
          tag: rates.some((r) => r.source === "learned") ? "learned" : "default",
        };
      },
    },
    {
      label:
        data.outside_temp_f === null
          ? "Idle drift now (per hour)"
          : `Idle drift now (per hour, ${fmtTemp(data.outside_temp_f)} outside)`,
      cell: (c) => val(c.idle_drift_f_per_hour, (n) => `${delta(n)}/h`),
    },
    {
      label: "Near target when another room cycles",
      cell: (c) =>
        c.status === "adaptive"
          ? { text: "Left out if predicted to reach target", tag: "learned" }
          : { text: "Rides along", tag: "default" },
    },
  ];

  const types = [
    { key: "heat", title: "Heating", data: data.cycle_types.heat },
    { key: "cool", title: "Cooling", data: data.cycle_types.cool },
  ] as const;

  return (
    <div data-testid="adaptive-thresholds" style={{ marginTop: ".75rem" }}>
      <div className="text-sm" style={{ fontWeight: 600, marginBottom: ".5rem" }}>
        Thresholds in use{" "}
        <span className="text-muted" style={{ fontWeight: 400 }}>
          (read-only)
        </span>
      </div>
      <div className="table-wrap">
        <table className="table-cards" style={{ width: "100%" }}>
          <thead>
            <tr>
              <th />
              {types.map((t) => (
                <th key={t.key} style={{ textAlign: "left" }}>
                  {t.title}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.label}>
                <td className="text-sm">{row.label}</td>
                {types.map((t) => {
                  const cell = row.cell(t.data);
                  return (
                    <td key={t.key} data-label={t.title}>
                      <div style={{ display: "flex", alignItems: "center", gap: ".5rem" }}>
                        {/* Text, not an <input>, so long values wrap on a phone
                            instead of being cut off. */}
                        <div
                          className="form-control form-control-sm adaptive-value"
                          role="textbox"
                          aria-readonly="true"
                          aria-label={`${row.label} (${t.title.toLowerCase()})`}
                        >
                          {cell.text}
                        </div>
                        {cell.tag ? (
                          <span
                            className={`badge ${cell.tag === "learned" ? "badge-green" : "badge-orange"}`}
                          >
                            {cell.tag}
                          </span>
                        ) : (
                          // Keeps this row's value box as wide as the others.
                          <span className="badge badge-placeholder" aria-hidden="true">
                            default
                          </span>
                        )}
                      </div>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
