// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The building blocks the Logs page's Events and Cycles tabs share (the
// round-2 Logs redesign): a strip of per-day counts to pick a day from, a
// sticky header that keeps the day in view while its rows scroll past, and a
// filter sheet that shows how many rows carry each value. Everything here is
// house-local (#729): a "day" is a calendar day in the house's zone.
import { useEffect, useId, useRef } from "react";
import { createPortal } from "react-dom";
import type { TimeZoneContextValue } from "../contexts";
import { addDays } from "../time";
import {
  dayTitle,
  fmtCount,
  noonOf,
  pickedValues,
  type FilterGroup,
  type Picked,
  type PickedFilters,
} from "../logDays";

// ---------------------------------------------------------------------------
// Day strip
// ---------------------------------------------------------------------------

export interface StripDay {
  date: string;
  /** Rows that match the current filters. */
  total: number;
  /** Of those, warnings + errors (drawn as the bar's orange cap). */
  alert?: number;
  /** Rows that day before filtering. */
  all: number;
}

export function DayStrip({
  tz,
  days,
  selected,
  today,
  noun,
  onSelect,
  onOlder,
  onNewer,
}: {
  tz: TimeZoneContextValue;
  days: StripDay[];
  selected: string;
  today: string;
  noun: string;
  onSelect: (day: string) => void;
  /** Show the 14 days before the strip; omitted at the oldest retained day. */
  onOlder?: () => void;
  /** Show the 14 days after the strip; omitted once the strip reaches today. */
  onNewer?: () => void;
}) {
  const max = Math.max(1, ...days.map((d) => d.all));
  const selectedRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    // Keep the picked day in view on a phone, where the strip scrolls.
    selectedRef.current?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [selected, days.length]);

  return (
    <div className="log-strip" role="group" aria-label={`${noun} per day`}>
      {onOlder && (
        <button
          type="button"
          className="log-strip-page"
          aria-label="Older days"
          title="Older days"
          onClick={onOlder}
        >
          ‹
        </button>
      )}
      {days.map((d) => {
        const isSel = d.date === selected;
        const noon = noonOf(tz, d.date);
        const weekday = d.date === today ? "Today" : tz.format(noon, "date", { weekday: "short" });
        const date = tz.format(noon, "date", { month: "short", day: "numeric" });
        const pct = (n: number) => `${Math.round((n / max) * 100)}%`;
        const alert = Math.min(d.alert ?? 0, d.total);
        return (
          <button
            key={d.date}
            ref={isSel ? selectedRef : undefined}
            type="button"
            className={`log-strip-day${isSel ? " selected" : ""}`}
            aria-pressed={isSel}
            aria-label={`${weekday} ${date}: ${fmtCount(d.total)} ${noun}`}
            title={d.total !== d.all ? `${fmtCount(d.total)} of ${fmtCount(d.all)}` : undefined}
            onClick={() => onSelect(d.date)}
          >
            <span className="log-strip-count">{d.total ? fmtCount(d.total) : "–"}</span>
            <span className="log-strip-bar" aria-hidden="true">
              {alert > 0 && <span className="log-strip-alert" style={{ height: pct(alert) }} />}
              <span className="log-strip-fill" style={{ height: pct(d.total - alert) }} />
            </span>
            <span className="log-strip-weekday">{weekday}</span>
            <span className="log-strip-date">{date}</span>
          </button>
        );
      })}
      {onNewer && (
        <button
          type="button"
          className="log-strip-page"
          aria-label="Newer days"
          title="Newer days"
          onClick={onNewer}
        >
          ›
        </button>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Sticky day header
// ---------------------------------------------------------------------------

export function DayHeader({
  tz,
  day,
  today,
  first,
  count,
  onStep,
}: {
  tz: TimeZoneContextValue;
  day: string;
  today: string;
  /** The oldest day the tab may browse (its retention) — no stepping past it. */
  first: string;
  /** "99 shown of 1,383" and the like; empty while unknown. */
  count: string;
  onStep: (day: string) => void;
}) {
  const title = dayTitle(tz, day, today);
  return (
    <div className="log-day-header">
      <button
        type="button"
        className="log-day-step"
        aria-label="Previous day"
        disabled={day <= first}
        onClick={() => onStep(addDays(day, -1))}
      >
        ‹
      </button>
      <div className="log-day-title">
        <h2>{title}</h2>
        {count && <span className="text-sm text-muted">{count}</span>}
      </div>
      <button
        type="button"
        className="log-day-step"
        aria-label="Next day"
        disabled={day >= today}
        onClick={() => onStep(addDays(day, 1))}
      >
        ›
      </button>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Filters
// ---------------------------------------------------------------------------

/** The row of active filters under the search box, each removable. */
export function ActiveFilterChips({
  filters,
  groups,
  onRemove,
}: {
  filters: PickedFilters;
  groups: FilterGroup[];
  onRemove: (key: string, picked: Picked) => void;
}) {
  const chips = groups.flatMap((g) =>
    (filters[g.key] ?? []).map((p) => ({ key: g.key, group: g.title, picked: p }))
  );
  if (chips.length === 0) return null;
  return (
    <div className="log-active-chips">
      {chips.map(({ key, group, picked }) => (
        <button
          key={`${key}:${picked.value}`}
          type="button"
          className="log-chip on"
          aria-label={`Remove filter ${group}: ${picked.label}`}
          onClick={() => onRemove(key, picked)}
        >
          {picked.label} <span aria-hidden="true">×</span>
        </button>
      ))}
    </div>
  );
}

export function FilterSheet({
  title,
  groups,
  filters,
  onToggle,
  onReset,
  onClose,
  children,
}: {
  title: string;
  groups: FilterGroup[];
  filters: PickedFilters;
  onToggle: (key: string, picked: Picked) => void;
  onReset: () => void;
  onClose: () => void;
  /** Extra controls under the groups (e.g. "Fold repeated rows"). */
  children?: React.ReactNode;
}) {
  const headingId = useId();
  return createPortal(
    <div
      className="modal-backdrop log-sheet-backdrop"
      onClick={(e) => e.target === e.currentTarget && onClose()}
    >
      <div className="log-sheet" role="dialog" aria-modal="true" aria-labelledby={headingId}>
        <div className="log-sheet-head">
          <h2 id={headingId}>{title}</h2>
          <button type="button" className="btn btn-sm btn-secondary" onClick={onReset}>
            Reset
          </button>
        </div>
        <div className="log-sheet-body">
          {groups.map((g) => {
            const picked = new Set(pickedValues(filters, g.key));
            return (
              <fieldset key={g.key} className="log-sheet-group">
                <legend>{g.title}</legend>
                <div className="log-sheet-options">
                  {g.options.length === 0 && (
                    <span className="text-sm text-muted">None on this day</span>
                  )}
                  {g.options.map((o) => {
                    const on = picked.has(o.value);
                    return (
                      <button
                        key={o.value}
                        type="button"
                        className={`log-chip${on ? " on" : ""}${o.count === 0 ? " empty" : ""}`}
                        aria-pressed={on}
                        onClick={() => onToggle(g.key, o)}
                      >
                        {o.label} <span className="log-chip-count">{fmtCount(o.count)}</span>
                      </button>
                    );
                  })}
                </div>
              </fieldset>
            );
          })}
          {children}
        </div>
        <div className="log-sheet-foot">
          <button type="button" className="btn btn-primary" onClick={onClose}>
            Done
          </button>
        </div>
      </div>
    </div>,
    document.body
  );
}
