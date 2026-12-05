// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Pure helpers behind the Logs page's day browser (components/LogDayBrowser):
// day naming in the house zone, count labels, and picked-filter bookkeeping.
import type { TimeZoneContextValue } from "./contexts";
import { addDays } from "./time";
import type { LogFacetValue } from "./api";

/** Noon of a house-local day, the instant that names that day unambiguously. */
export function noonOf(tz: TimeZoneContextValue, day: string): string {
  return tz.fromInput(`${day}T12:00`)?.iso ?? day;
}

/** "Thursday, Dec 3", prefixed "Today · " / "Yesterday · " for the last two days. */
export function dayTitle(tz: TimeZoneContextValue, day: string, today: string): string {
  const name = tz.format(noonOf(tz, day), "date", {
    weekday: "long",
    month: "short",
    day: "numeric",
  });
  if (day === today) return `Today · ${name}`;
  if (day === addDays(today, -1)) return `Yesterday · ${name}`;
  return name;
}

const NUMBER = new Intl.NumberFormat("en-US");
export const fmtCount = (n: number) => NUMBER.format(n);

/** "1,383 events" or, with a filter on, "99 shown of 1,383". */
export function countLabel(
  day: { total: number; all: number } | undefined,
  filtered: boolean,
  noun: string
) {
  if (!day) return "";
  if (!filtered) return `${fmtCount(day.all)} ${noun}`;
  return `${fmtCount(day.total)} shown of ${fmtCount(day.all)}`;
}

/** A picked filter value; the label is kept so its chip can name it. */
export interface Picked {
  value: string;
  label: string;
}

export type PickedFilters = Record<string, Picked[]>;

export interface FilterGroup {
  key: string;
  title: string;
  /** Every value to offer, with that day's count (0 = none that day). */
  options: LogFacetValue[];
}

export function togglePicked(filters: PickedFilters, key: string, opt: Picked): PickedFilters {
  const cur = filters[key] ?? [];
  const next = cur.some((p) => p.value === opt.value)
    ? cur.filter((p) => p.value !== opt.value)
    : [...cur, { value: opt.value, label: opt.label }];
  return { ...filters, [key]: next };
}

export const pickedValues = (filters: PickedFilters, key: string) =>
  (filters[key] ?? []).map((p) => p.value);

export const pickedCount = (filters: PickedFilters) =>
  Object.values(filters).reduce((n, list) => n + list.length, 0);

/**
 * Merge the values a tab always offers (levels, categories, modes, …) with the
 * day's facet counts and anything already picked, so a picked value never
 * vanishes from the sheet just because the day has none of it.
 */
export function mergeOptions(
  fixed: { value: string; label: string }[],
  facets: LogFacetValue[] | undefined,
  picked: Picked[] | undefined
): LogFacetValue[] {
  const counts = new Map((facets ?? []).map((f) => [f.value, f]));
  const out: LogFacetValue[] = fixed.map((f) => ({ ...f, count: counts.get(f.value)?.count ?? 0 }));
  const seen = new Set(out.map((o) => o.value));
  const add = (f: LogFacetValue) => {
    if (seen.has(f.value)) return;
    out.push(f);
    seen.add(f.value);
  };
  (facets ?? []).forEach(add);
  (picked ?? []).forEach((p) => add({ ...p, count: 0 }));
  return out;
}
