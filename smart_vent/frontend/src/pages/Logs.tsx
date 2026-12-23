// SPDX-License-Identifier: AGPL-3.0-or-later
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useTimeZone, useUnit } from "../contexts";
import { addDays, zonedDayBounds } from "../time";
import Time from "../components/Time";
import { ciPinned, CI_LOGS_DAYS } from "../ci";
import ConfirmDialog from "../components/ConfirmDialog";
import Alert from "../components/Alert";
import {
  ActiveFilterChips,
  DayHeader,
  DayStrip,
  FilterSheet,
  type StripDay,
} from "../components/LogDayBrowser";
import {
  countLabel,
  mergeOptions,
  noonOf,
  pickedCount,
  pickedValues,
  togglePicked,
  type FilterGroup,
  type Picked,
  type PickedFilters,
} from "../logDays";
import {
  getLogs,
  getEventLogs,
  getEventLogSummary,
  getCycleLogSummary,
  clearEventLogs,
  getLogRetention,
  setLogRetention,
  getCycleDetail,
  getCycleTempSamples,
  connectWS,
  type CycleLog,
  type CycleLogSummary,
  type CycleDetail,
  type CycleTempSample,
  type EventLogEntry,
  type EventLogSummary,
  type LogRetentionSettings,
} from "../api";

// ---------------------------------------------------------------------------
// Shared: one house-local day at a time (round-2 Logs redesign)
// ---------------------------------------------------------------------------
//
// Both tabs show ONE day, picked from a strip of per-day counts, newest row
// first, under a header that sticks to the top while that day's rows scroll
// past. A day with thousands of rows loads a page at a time; when a day runs
// out, "Continue to <the day before>" appends the previous day under its own
// header, so scrolling on reads backwards through time without losing track
// of which day a row belongs to.

/** Rows fetched per request. */
const PAGE_SIZE = 200;
/** How many days the strip shows, today included. */
const STRIP_DAYS = 14;
// Start the next page this far before the bottom of the list scrolls into view.
const AUTO_LOAD_MARGIN = "0px 0px 800px 0px";

// Offset pagination can re-fetch rows that are already displayed once new rows
// are inserted at the head (a new event/cycle, locally via WS or in the DB),
// because the offset window slides. Merge by `id` so an overlapping page never
// produces visible duplicates (or React duplicate-key warnings). (Issue #302)
function mergeUniqueById<T extends { id?: string | number }>(
  incoming: readonly T[],
  existing: readonly T[],
  where: "front" | "back"
): T[] {
  const seen = new Set<string | number | undefined>(
    existing.map((x) => x.id).filter((id) => id != null)
  );
  // An id-less row is never in `seen`, so it is always kept.
  const fresh = incoming.filter((x) => !seen.has(x.id));
  return where === "front" ? [...fresh, ...existing] : [...existing, ...fresh];
}

interface DaySection<T> {
  day: string;
  rows: T[];
  hasMore: boolean;
  loading: boolean;
}

/**
 * The loaded days of one tab: the picked day first, then any older days the
 * user continued into. `fetchPage` must be stable for a given filter set
 * (useCallback); a new `resetKey` (day or filters changed) starts over.
 */
function useDaySections<T extends { id?: string | number }>(
  day: string,
  resetKey: string,
  fetchPage: (day: string, offset: number) => Promise<T[]>
) {
  const [sections, setSections] = useState<DaySection<T>[]>([]);
  // Bumped by every reset: a response for an older reset is dropped, so a
  // slow stale fetch can't overwrite fresher data. (Issue #302)
  const generation = useRef(0);

  const patch = (gen: number, target: string, fn: (s: DaySection<T>) => DaySection<T>) => {
    if (gen !== generation.current) return;
    setSections((prev) => prev.map((s) => (s.day === target ? fn(s) : s)));
  };

  const fetchInto = (gen: number, target: string, offset: number) =>
    fetchPage(target, offset)
      .then((rows) =>
        patch(gen, target, (s) => ({
          ...s,
          rows: mergeUniqueById(rows, s.rows, "back"),
          hasMore: rows.length === PAGE_SIZE,
          loading: false,
        }))
      )
      .catch(() => patch(gen, target, (s) => ({ ...s, hasMore: false, loading: false })));

  useEffect(() => {
    const gen = ++generation.current;
    setSections([{ day, rows: [], hasMore: false, loading: true }]);
    void fetchInto(gen, day, 0);
    // Re-running only when the day or the filters change is the point: the
    // pagination callbacks below extend the same generation.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [day, resetKey]);

  const loadMore = (target: DaySection<T>) => {
    const gen = generation.current;
    setSections((prev) => prev.map((s) => (s.day === target.day ? { ...s, loading: true } : s)));
    void fetchInto(gen, target.day, target.rows.length);
  };

  const continueTo = (older: string) => {
    const gen = generation.current;
    setSections((prev) => [...prev, { day: older, rows: [], hasMore: false, loading: true }]);
    void fetchInto(gen, older, 0);
  };

  /** Put a live row at the top of `target`'s day, unless it is already shown. */
  const prepend = (target: string, row: T) =>
    setSections((prev) =>
      prev.map((s) =>
        s.day === target && !s.rows.some((r) => r.id === row.id)
          ? { ...s, rows: [row, ...s.rows] }
          : s
      )
    );

  return { sections, loadMore, continueTo, prepend };
}

/** "Wednesday" — the name a "Continue to …" button gives the day before. */
function weekdayName(tz: ReturnType<typeof useTimeZone>, day: string): string {
  return tz.format(noonOf(tz, day), "date", { weekday: "long" });
}

/** How many days back (today included) a tab may browse, from the saved retention. */
type BrowseDays = (r: LogRetentionSettings) => number;
/** Events: everything the purge has not deleted yet. */
const eventBrowseDays: BrowseDays = (r) => r.event_log_retention_days;
/**
 * Cycles: the Cycles-tab display window, never wider than what metrics
 * retention keeps (0 = forever) — the same floor `GET /api/logs` applies.
 */
const cycleBrowseDays: BrowseDays = (r) =>
  r.metrics_retention_days
    ? Math.min(r.cycle_log_retention_days, r.metrics_retention_days)
    : r.cycle_log_retention_days;

const minDay = (a: string, b: string) => (a < b ? a : b);
const maxDay = (a: string, b: string) => (a > b ? a : b);

/**
 * The picked day, the oldest day the tab may browse, and the strip's
 * STRIP_DAYS-day window, pinned to the demo week under CI.
 *
 * The oldest day comes from the saved retention, so the page reaches back as
 * far as the data is kept — not just the 14 days the strip shows at a time.
 * (It used to stop at the strip's first day, so with 365-day retention
 * nothing older than two weeks could be opened.) The strip pages through that
 * range 14 days at a time, and follows the picked day when the header's
 * arrows step past its edge.
 */
function useDayRange(browseDays: BrowseDays) {
  const tz = useTimeZone();
  const [today] = useState(() => ciPinned(tz.today(), CI_LOGS_DAYS.end));
  // Until the saved retention arrives (or if it can't be read), the strip's
  // own window is the floor — the page's behaviour before retention-backed
  // browsing.
  const [oldest, setOldest] = useState(() =>
    ciPinned(addDays(today, 1 - STRIP_DAYS), CI_LOGS_DAYS.start)
  );
  useEffect(() => {
    let cancelled = false;
    getLogRetention()
      .then((r) => {
        if (cancelled) return;
        const days = Math.max(1, browseDays(r));
        setOldest(ciPinned(addDays(today, 1 - days), CI_LOGS_DAYS.start));
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
    // `browseDays` is a module constant and `today` never changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const [day, setDay] = useState(today);
  const [stripEnd, setStripEnd] = useState(today);
  const stripStart = maxDay(oldest, addDays(stripEnd, 1 - STRIP_DAYS));

  const pick = (d: string) => {
    setDay(d);
    if (d > stripEnd) setStripEnd(d);
    else if (d < stripStart) setStripEnd(minDay(today, addDays(d, STRIP_DAYS - 1)));
  };
  // Page the strip without changing the picked day; absent at either end.
  const older =
    stripStart > oldest
      ? () =>
          setStripEnd(
            maxDay(addDays(stripEnd, -STRIP_DAYS), minDay(today, addDays(oldest, STRIP_DAYS - 1)))
          )
      : undefined;
  const newer =
    stripEnd < today ? () => setStripEnd(minDay(today, addDays(stripEnd, STRIP_DAYS))) : undefined;

  return { tz, today, oldest, stripStart, stripEnd, day, pick, older, newer };
}

/**
 * The summary request's day range: the strip's window, stretched to cover the
 * picked day and every day the list has continued into so their headers keep
 * their counts — unless that would pass the endpoint's 92-day span, when it
 * falls back to the strip alone (those headers then show no count).
 */
const SUMMARY_MAX_DAYS = 92;
function summaryRange(
  stripStart: string,
  stripEnd: string,
  day: string,
  loadedOldest: string
): { start: string; end: string } {
  const start = minDay(stripStart, minDay(day, loadedOldest));
  const end = maxDay(stripEnd, day);
  if (start >= addDays(end, 1 - SUMMARY_MAX_DAYS)) return { start, end };
  return { start: stripStart, end: stripEnd };
}

/**
 * Call `onVisible` once when the returned ref's element scrolls within
 * `AUTO_LOAD_MARGIN` of the viewport — the infinite scroll behind a
 * section's "Load more" / "Continue to …" button. The button stays as the
 * keyboard and no-IntersectionObserver path; it unmounts while its fetch
 * runs and a fresh one (with a fresh observer) mounts when the next page is
 * in, so each page triggers at most one load.
 */
function useWhenVisible<E extends Element>(onVisible: () => void) {
  const ref = useRef<E>(null);
  const callback = useRef(onVisible);
  useEffect(() => {
    callback.current = onVisible;
  });
  useEffect(() => {
    if (typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          io.disconnect();
          callback.current();
        }
      },
      { rootMargin: AUTO_LOAD_MARGIN }
    );
    io.observe(ref.current!);
    return () => io.disconnect();
  }, []);
  return ref;
}

/** A tail button that also fires on its own when it scrolls into view. */
function AutoButton({ onClick, children }: { onClick: () => void; children: ReactNode }) {
  const ref = useWhenVisible<HTMLButtonElement>(onClick);
  return (
    <div className="log-tail">
      <button ref={ref} className="btn btn-secondary btn-sm" onClick={onClick}>
        {children}
      </button>
    </div>
  );
}

/** A section's tail: load the rest of the day, then continue into the day before. */
function SectionTail<T>({
  section,
  isLast,
  first,
  noun,
  olderLabel,
  onLoadMore,
  onContinue,
}: {
  section: DaySection<T>;
  isLast: boolean;
  first: string;
  noun: string;
  olderLabel: string;
  onLoadMore: () => void;
  onContinue: () => void;
}) {
  if (section.loading) {
    return (
      <div className="loading">
        <div className="spinner" /> Loading {noun}…
      </div>
    );
  }
  return (
    <>
      {section.rows.length === 0 && (
        <div className="empty-state">
          <p>No {noun} on this day.</p>
        </div>
      )}
      {section.hasMore && <AutoButton onClick={onLoadMore}>Load more</AutoButton>}
      {!section.hasMore && isLast && section.day > first && (
        <AutoButton onClick={onContinue}>Continue to {olderLabel} ›</AutoButton>
      )}
    </>
  );
}

/** The search box + "Filters" button + active-filter chips row. */
function FilterBar({
  search,
  onSearch,
  filters,
  groups,
  onOpen,
  onRemove,
  children,
}: {
  search?: string;
  onSearch?: (q: string) => void;
  filters: PickedFilters;
  groups: FilterGroup[];
  onOpen: () => void;
  onRemove: (key: string, picked: Picked) => void;
  children?: React.ReactNode;
}) {
  const n = pickedCount(filters);
  return (
    <div className="log-filter-bar">
      <div className="log-filter-row">
        {onSearch && (
          <input
            type="search"
            className="form-control form-control-sm log-search"
            placeholder="Search messages"
            aria-label="Search messages"
            value={search}
            onChange={(e) => onSearch(e.target.value)}
          />
        )}
        <button
          type="button"
          className={`btn btn-sm ${n ? "btn-primary" : "btn-secondary"}`}
          onClick={onOpen}
        >
          Filters{n ? ` · ${n}` : ""}
        </button>
        {children}
      </div>
      <ActiveFilterChips filters={filters} groups={groups} onRemove={onRemove} />
    </div>
  );
}

function duration(start: string, end: string | null): string {
  if (!end) return "running";
  const ms = new Date(end).getTime() - new Date(start).getTime();
  const mins = Math.round(ms / 60000);
  if (mins < 60) return `${mins}m`;
  return `${(mins / 60).toFixed(1)}h`;
}

/** A naive-UTC backend timestamp as a house-zone time (#729), or "—". */
function TimeOrDash({ iso }: { iso: string | null | undefined }) {
  if (!iso) return <>—</>;
  return <Time value={iso + "Z"} kind="time" />;
}

type OutcomeKind = "active" | "completed" | "timeout" | "aborted" | "unknown";

function outcomeOf(log: CycleLog): { kind: OutcomeKind; label: string; color: string } {
  if (!log.ended_at) return { kind: "active", label: "Active", color: "green" };
  const reason = log.ended_reason ?? "";
  if (reason === "completed") return { kind: "completed", label: "Completed", color: "blue" };
  if (reason === "timeout") return { kind: "timeout", label: "Timeout", color: "orange" };
  if (reason.startsWith("aborted"))
    return {
      kind: "aborted",
      label: reason.replace(/^aborted:\s*/, "Aborted: "),
      color: "red",
    };
  return { kind: "unknown", label: reason || "Ended", color: "gray" };
}

function triggerSummary(
  detail: Record<string, unknown> | null,
  fmt: (iso: string) => string
): string {
  if (!detail) return "";
  const source = detail.source as string | undefined;
  if (source === "schedule") {
    const start = detail.start_time as string | undefined;
    const end = detail.end_time as string | undefined;
    if (start && end) return `schedule ${start.slice(0, 5)}–${end.slice(0, 5)}`;
    return "schedule";
  }
  if (source === "override") {
    const exp = detail.expires_at as string | undefined;
    return exp ? `override, expires ${fmt(exp + "Z")}` : "override";
  }
  if (source === "presence") {
    const exp = detail.holdover_expires_at as string | undefined;
    return exp ? `presence, holdover ends ${fmt(exp + "Z")}` : "presence";
  }
  if (source === "safety") {
    return "safety protection";
  }
  return source ?? "";
}

function TempChartModal({
  cycleId,
  roomId,
  roomName,
  onClose,
}: {
  cycleId: string;
  roomId: string;
  roomName: string;
  onClose: () => void;
}) {
  const { fmtTemp } = useUnit();
  const [samples, setSamples] = useState<CycleTempSample[] | null>(null);
  const [err, setErr] = useState<string>("");

  useEffect(() => {
    getCycleTempSamples(cycleId, roomId)
      .then(setSamples)
      .catch((e) => setErr(e instanceof Error ? e.message : "Failed to load"));
  }, [cycleId, roomId]);

  const svg = useMemo(() => {
    if (!samples || samples.length === 0) return null;
    const W = 720;
    const H = 320;
    const PAD = 40;
    const t0 = new Date(samples[0].timestamp + "Z").getTime();
    const tN = new Date(samples[samples.length - 1].timestamp + "Z").getTime();
    const dt = Math.max(1, tN - t0);
    const values: number[] = [];
    for (const s of samples) {
      if (s.room_temp != null) values.push(s.room_temp);
      if (s.thermostat_temp != null) values.push(s.thermostat_temp);
      if (s.setpoint != null) values.push(s.setpoint);
    }
    if (values.length === 0) return null;
    const minV = Math.min(...values) - 1;
    const maxV = Math.max(...values) + 1;
    const dv = Math.max(0.01, maxV - minV);
    const x = (ts: string) => PAD + ((new Date(ts + "Z").getTime() - t0) / dt) * (W - 2 * PAD);
    const y = (v: number) => H - PAD - ((v - minV) / dv) * (H - 2 * PAD);

    const series = (key: "room_temp" | "thermostat_temp" | "setpoint") =>
      samples
        .filter((s) => s[key] != null)
        .map((s) => `${x(s.timestamp).toFixed(1)},${y(s[key] as number).toFixed(1)}`)
        .join(" ");

    const roomPts = series("room_temp");
    const thermoPts = series("thermostat_temp");
    const setpointPts = series("setpoint");

    return { W, H, PAD, roomPts, thermoPts, setpointPts, minV, maxV };
  }, [samples]);

  return createPortal(
    <div className="modal-backdrop" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal" style={{ width: "min(800px, 95vw)" }}>
        <div className="modal-title">Temperature — {roomName}</div>
        {err && <div className="badge badge-red">{err}</div>}
        {!err && samples === null && (
          <div className="loading">
            <div className="spinner" /> Loading samples…
          </div>
        )}
        {samples && samples.length === 0 && (
          <div className="empty-state">
            <p>No temperature samples recorded for this room in this cycle.</p>
          </div>
        )}
        {svg && (
          <>
            <svg
              width="100%"
              viewBox={`0 0 ${svg.W} ${svg.H}`}
              style={{ background: "var(--gray-50)", borderRadius: 4 }}
            >
              <line
                x1={svg.PAD}
                y1={svg.H - svg.PAD}
                x2={svg.W - svg.PAD}
                y2={svg.H - svg.PAD}
                stroke="var(--gray-400)"
              />
              <line
                x1={svg.PAD}
                y1={svg.PAD}
                x2={svg.PAD}
                y2={svg.H - svg.PAD}
                stroke="var(--gray-400)"
              />
              <text x={svg.PAD} y={svg.PAD - 8} fontSize="10" fill="var(--gray-600)">
                {fmtTemp(svg.maxV)}
              </text>
              <text x={svg.PAD} y={svg.H - svg.PAD + 16} fontSize="10" fill="var(--gray-600)">
                {fmtTemp(svg.minV)}
              </text>
              {svg.roomPts && (
                <polyline fill="none" stroke="#2563eb" strokeWidth="2" points={svg.roomPts} />
              )}
              {svg.thermoPts && (
                <polyline
                  fill="none"
                  stroke="#f97316"
                  strokeWidth="2"
                  strokeDasharray="4 3"
                  points={svg.thermoPts}
                />
              )}
              {svg.setpointPts && (
                <polyline
                  fill="none"
                  stroke="#6b7280"
                  strokeWidth="1.5"
                  strokeDasharray="2 3"
                  points={svg.setpointPts}
                />
              )}
            </svg>
            <div style={{ display: "flex", gap: "1rem", marginTop: ".5rem", fontSize: ".8rem" }}>
              <span style={{ color: "#2563eb" }}>■ Room avg</span>
              <span style={{ color: "#f97316" }}>■ Thermostat</span>
              <span style={{ color: "#6b7280" }}>■ Setpoint</span>
            </div>
          </>
        )}
        <div className="modal-footer">
          <button className="btn btn-secondary" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
    </div>,
    document.body
  );
}

function CycleCard({ log }: { log: CycleLog }) {
  const tz = useTimeZone();
  const [expanded, setExpanded] = useState(false);
  const [detail, setDetail] = useState<CycleDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [chartRoom, setChartRoom] = useState<{ id: string; name: string } | null>(null);
  const outcome = outcomeOf(log);

  useEffect(() => {
    if (expanded && !detail && !loadingDetail) {
      setLoadingDetail(true);
      getCycleDetail(log.id)
        .then(setDetail)
        .finally(() => setLoadingDetail(false));
    }
  }, [expanded, detail, loadingDetail, log.id]);

  const rooms = Object.values(log.rooms);
  const hm = { hour: "numeric", minute: "2-digit" } as const;
  const start = log.started_at + "Z";
  const span = log.ended_at
    ? `${tz.format(start, "time", hm)} – ${tz.format(log.ended_at + "Z", "time", hm)}`
    : `${tz.format(start, "time", hm)} – now`;

  return (
    <div className={`log-cycle card${expanded ? " expanded" : ""}`}>
      <button
        type="button"
        className="log-cycle-head"
        aria-expanded={expanded}
        title={tz.tooltip(start)}
        onClick={() => setExpanded((e) => !e)}
      >
        <span className="log-cycle-line">
          <span className={`badge badge-${log.mode === "cooling" ? "blue" : "orange"}`}>
            {log.mode}
          </span>
          <strong>{span}</strong>
          <span className="text-sm text-muted log-cycle-duration">
            {duration(log.started_at, log.ended_at)}
          </span>
        </span>
        <span className="log-cycle-line">
          <span className={`badge badge-${outcome.color}`}>{outcome.label}</span>
          {log.had_overflow && (
            <span
              className="badge badge-purple"
              title="Redirected surplus air into non-active rooms during a minimum-runtime hold"
            >
              overflow
            </span>
          )}
          {log.eco_active && (
            <span
              className="badge badge-green"
              title="Eco Mode relaxed at least one room's target based on the outdoor temperature"
            >
              Eco Mode
            </span>
          )}
          <span className="text-sm text-muted log-cycle-rooms">
            {rooms.length ? rooms.map((r) => r.name).join(", ") : "No rooms"} ·{" "}
            <span className="font-mono">{log.thermostat_entity_id}</span>
          </span>
          <span aria-hidden="true" className="log-cycle-caret">
            {expanded ? "▲" : "▼"}
          </span>
        </span>
      </button>
      {expanded && (
        <div className="log-cycle-body">
          <CycleExpanded
            log={log}
            detail={detail}
            loading={loadingDetail}
            onShowChart={(id, name) => setChartRoom({ id, name })}
          />
        </div>
      )}
      {chartRoom && (
        <TempChartModal
          cycleId={log.id}
          roomId={chartRoom.id}
          roomName={chartRoom.name}
          onClose={() => setChartRoom(null)}
        />
      )}
    </div>
  );
}

const CYCLE_MODES = [
  { value: "cooling", label: "Cooling" },
  { value: "heating", label: "Heating" },
];
// Mirrors db.CYCLE_OUTCOMES (backend) and `outcomeOf` above.
const CYCLE_OUTCOMES = [
  { value: "active", label: "Active" },
  { value: "completed", label: "Completed" },
  { value: "timeout", label: "Timeout" },
  { value: "aborted", label: "Aborted" },
  { value: "other", label: "Other" },
];

function fmtRuntime(seconds: number): string {
  const mins = Math.round(seconds / 60);
  if (mins < 60) return `${mins} m`;
  return `${Math.floor(mins / 60)} h ${mins % 60} m`;
}

function CyclesTab() {
  const { tz, today, oldest, stripStart, stripEnd, day, pick, older, newer } =
    useDayRange(cycleBrowseDays);
  const [filters, setFilters] = useState<PickedFilters>({});
  const [sheetOpen, setSheetOpen] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [summary, setSummary] = useState<CycleLogSummary | null>(null);

  const apiFilters = useMemo(
    () => ({
      modes: pickedValues(filters, "mode"),
      outcomes: pickedValues(filters, "outcome"),
      thermostats: pickedValues(filters, "thermostat"),
      rooms: pickedValues(filters, "room"),
    }),
    [filters]
  );
  const filterKey = JSON.stringify(apiFilters);

  const fetchPage = useCallback(
    (d: string, offset: number) =>
      getLogs({ limit: PAGE_SIZE, offset, ...zonedDayBounds(tz.zone, d), ...apiFilters }),
    [tz.zone, apiFilters]
  );
  const { sections, loadMore, continueTo } = useDaySections<CycleLog>(
    day,
    `${filterKey}|${refresh}`,
    fetchPage
  );

  const range = summaryRange(
    stripStart,
    stripEnd,
    day,
    sections.length ? sections[sections.length - 1].day : day
  );
  useEffect(() => {
    let cancelled = false;
    getCycleLogSummary({ ...range, day }, apiFilters)
      .then((s) => !cancelled && setSummary(s))
      .catch(() => !cancelled && setSummary(null));
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [day, filterKey, refresh, range.start, range.end]);

  const groups: FilterGroup[] = [
    {
      key: "mode",
      title: "Mode",
      options: mergeOptions(CYCLE_MODES, summary?.facets.mode, filters.mode),
    },
    {
      key: "outcome",
      title: "Outcome",
      options: mergeOptions(CYCLE_OUTCOMES, summary?.facets.outcome, filters.outcome),
    },
    {
      key: "thermostat",
      title: "Thermostat",
      options: mergeOptions([], summary?.facets.thermostat, filters.thermostat),
    },
    { key: "room", title: "Room", options: mergeOptions([], summary?.facets.room, filters.room) },
  ];
  const filtered = pickedCount(filters) > 0;
  const byDay = new Map((summary?.days ?? []).map((d) => [d.date, d]));
  const strip: StripDay[] = (summary?.days ?? [])
    .filter((d) => d.date >= stripStart && d.date <= stripEnd)
    .map((d) => ({
      date: d.date,
      total: d.total,
      all: d.all,
    }));
  const toggle = (key: string, p: Picked) => setFilters((f) => togglePicked(f, key, p));

  return (
    <div>
      <div className="card log-controls">
        {summary && (
          <DayStrip
            tz={tz}
            days={strip}
            selected={day}
            today={today}
            noun="cycles"
            onSelect={pick}
            onOlder={older}
            onNewer={newer}
          />
        )}
        <FilterBar
          filters={filters}
          groups={groups}
          onOpen={() => setSheetOpen(true)}
          onRemove={toggle}
        >
          <button className="btn btn-secondary btn-sm" onClick={() => setRefresh((n) => n + 1)}>
            ↻ Refresh
          </button>
        </FilterBar>
      </div>

      {sections.map((sec, i) => {
        const d = byDay.get(sec.day);
        const count = d
          ? `${countLabel(d, filtered, "cycles")}${d.run_seconds ? ` · ${fmtRuntime(d.run_seconds)} running` : ""}`
          : "";
        return (
          <section key={sec.day} className="log-day" aria-label={sec.day}>
            <DayHeader
              tz={tz}
              day={sec.day}
              today={today}
              first={oldest}
              count={count}
              onStep={pick}
            />
            {/* Rendered live even under CI: the pinned demo day makes every
                card deterministic, so the goldens exercise the real cards. */}
            <div className="log-cycles">
              {sec.rows.map((l) => (
                <CycleCard key={l.id} log={l} />
              ))}
            </div>
            <SectionTail
              section={sec}
              isLast={i === sections.length - 1}
              first={oldest}
              noun="cycles"
              olderLabel={weekdayName(tz, addDays(sec.day, -1))}
              onLoadMore={() => loadMore(sec)}
              onContinue={() => continueTo(addDays(sec.day, -1))}
            />
          </section>
        );
      })}

      {sheetOpen && (
        <FilterSheet
          title="Filter cycles"
          groups={groups}
          filters={filters}
          onToggle={toggle}
          onReset={() => setFilters({})}
          onClose={() => setSheetOpen(false)}
        />
      )}
    </div>
  );
}

function CycleExpanded({
  log,
  detail,
  loading,
  onShowChart,
}: {
  log: CycleLog;
  detail: CycleDetail | null;
  loading: boolean;
  onShowChart: (roomId: string, roomName: string) => void;
}) {
  const { fmtTemp } = useUnit();
  const tz = useTimeZone();
  const fmt = (v: number | null | undefined) => (v != null ? fmtTemp(v) : "—");
  const ventStart = log.vents_at_start ?? {};
  const ventEnd = log.vents_at_end ?? {};

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: ".75rem" }}>
      {/* Zone summary */}
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fill, minmax(180px, 1fr))",
          gap: ".5rem",
        }}
      >
        <div className="card" style={{ padding: ".6rem .75rem" }}>
          <div className="text-sm text-muted">Thermostat temp</div>
          <div style={{ fontWeight: 600 }}>
            {fmt(log.thermostat_temp_at_start)} → {fmt(log.thermostat_temp_at_end)}
          </div>
        </div>
        <div
          className="card"
          style={{ padding: ".6rem .75rem" }}
          title="Setpoint commanded to the thermostat (always a whole degree) at cycle start → end"
        >
          <div className="text-sm text-muted">Setpoint</div>
          <div style={{ fontWeight: 600 }}>
            {fmt(log.setpoint_at_start)} → {fmt(log.setpoint_at_end)}
          </div>
        </div>
        <div
          className="card"
          style={{ padding: ".6rem .75rem" }}
          title="Outdoor temperature at cycle start → end — the input Eco Mode uses to relax room targets"
        >
          <div className="text-sm text-muted">Outside temp{log.eco_active ? " 🌿" : ""}</div>
          <div style={{ fontWeight: 600 }}>
            {fmt(log.outside_temp_at_start)} → {fmt(log.outside_temp_at_end)}
          </div>
        </div>
        <div className="card" style={{ padding: ".6rem .75rem" }}>
          <div className="text-sm text-muted">Ended reason</div>
          <div style={{ fontWeight: 600 }}>
            {log.ended_reason ?? (log.ended_at ? "—" : "running")}
          </div>
        </div>
      </div>

      {loading && (
        <div className="loading">
          <div className="spinner" /> Loading detail…
        </div>
      )}

      {/* Rooms table */}
      {detail && (
        <div className="card" style={{ padding: 0 }}>
          <div
            style={{
              padding: ".5rem .75rem",
              fontWeight: 600,
              borderBottom: "1px solid var(--gray-200)",
            }}
          >
            Rooms
          </div>
          <div className="table-wrap">
            <table className="table-cards">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Trigger</th>
                  <th>Target</th>
                  <th>Start → End</th>
                  <th>Reached</th>
                  <th>Vent closed</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {detail.rooms
                  .filter((r) => r.role !== "overflow")
                  .map((r) => (
                    <tr key={r.room_id}>
                      <td data-label="Name" style={{ fontWeight: 500 }}>
                        {r.name ?? r.room_id.slice(0, 8)}
                      </td>
                      <td data-label="Trigger" className="td-stack">
                        <span className="text-sm">{r.source ?? "—"}</span>
                        {r.trigger_detail && (
                          <div className="text-sm text-muted">
                            {triggerSummary(r.trigger_detail, (iso) => tz.format(iso))}
                          </div>
                        )}
                        {r.joined_at && (
                          <div className="text-sm text-muted">
                            joined <Time value={r.joined_at + "Z"} kind="time" />
                          </div>
                        )}
                      </td>
                      <td data-label="Target">
                        {r.eco_active && r.requested_target != null ? (
                          // Eco Mode relaxed this room (Issue #404): show the
                          // requested ask and the relaxed target it ran to.
                          <span title="Eco Mode relaxed this room's target">
                            {fmtTemp(r.requested_target)} → 🌿 {fmtTemp(r.target_temp)}
                          </span>
                        ) : (
                          fmtTemp(r.target_temp)
                        )}
                      </td>
                      <td data-label="Start → End">
                        {fmt(r.temp_at_start)} → {fmt(r.temp_at_end)}
                      </td>
                      <td data-label="Reached">
                        <TimeOrDash iso={r.reached_at} />
                      </td>
                      <td data-label="Vent closed">
                        <TimeOrDash iso={r.vent_closed_at} />
                      </td>
                      <td>
                        <button
                          className="btn btn-sm btn-secondary"
                          onClick={() => onShowChart(r.room_id, r.name ?? r.room_id.slice(0, 8))}
                        >
                          View chart
                        </button>
                      </td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Overflow rooms (Issue #254) — non-active rooms the cycle redirected
          surplus conditioned air into during its minimum-runtime hold. */}
      {detail && detail.rooms.some((r) => r.role === "overflow") && (
        <div className="card" style={{ padding: 0 }}>
          <div
            style={{
              padding: ".5rem .75rem",
              fontWeight: 600,
              borderBottom: "1px solid var(--gray-200)",
              display: "flex",
              alignItems: "center",
              gap: ".5rem",
            }}
          >
            Overflow rooms
            <span className="badge badge-purple">min-runtime redirect</span>
          </div>
          <div className="table-wrap">
            <table className="table-cards">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Tier</th>
                  <th>Setpoint</th>
                  <th>Start → End</th>
                  <th>Opened</th>
                  <th>Closed</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {detail.rooms
                  .filter((r) => r.role === "overflow")
                  .map((r) => {
                    const tier = (r.trigger_detail?.tier as number | undefined) ?? null;
                    return (
                      <tr key={r.room_id}>
                        <td data-label="Name" style={{ fontWeight: 500 }}>
                          {r.name ?? r.room_id.slice(0, 8)}
                        </td>
                        <td data-label="Tier">
                          {tier != null ? (
                            <span className="badge badge-gray">tier {tier}</span>
                          ) : (
                            "—"
                          )}
                        </td>
                        <td data-label="Setpoint">{fmtTemp(r.target_temp)}</td>
                        <td data-label="Start → End">
                          {fmt(r.temp_at_start)} → {fmt(r.temp_at_end)}
                        </td>
                        <td data-label="Opened">
                          <TimeOrDash iso={r.joined_at} />
                        </td>
                        <td data-label="Closed">
                          <TimeOrDash iso={r.vent_closed_at} />
                        </td>
                        <td>
                          <button
                            className="btn btn-sm btn-secondary"
                            onClick={() => onShowChart(r.room_id, r.name ?? r.room_id.slice(0, 8))}
                          >
                            View chart
                          </button>
                        </td>
                      </tr>
                    );
                  })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Vent activity */}
      {detail && detail.vent_events.length > 0 && (
        <div className="card" style={{ padding: 0 }}>
          <div
            style={{
              padding: ".5rem .75rem",
              fontWeight: 600,
              borderBottom: "1px solid var(--gray-200)",
            }}
          >
            Vent activity ({detail.vent_events.length})
          </div>
          <div
            style={{
              maxHeight: 200,
              overflowY: "auto",
              padding: ".5rem .75rem",
              fontSize: ".8rem",
            }}
          >
            {detail.vent_events.map((ev) => (
              <div key={ev.id} style={{ display: "flex", flexWrap: "wrap", gap: ".75rem" }}>
                <span className="font-mono text-muted">
                  <TimeOrDash iso={ev.timestamp} />
                </span>
                <span style={{ minWidth: "min(160px, 45vw)" }} className="font-mono">
                  {ev.entity_id}
                </span>
                <span className="badge badge-gray">{ev.action}</span>
                {ev.reason && <span className="text-muted">{ev.reason}</span>}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Setpoint history */}
      {detail && detail.setpoint_history.length > 0 && (
        <div className="card" style={{ padding: 0 }}>
          <div
            style={{
              padding: ".5rem .75rem",
              fontWeight: 600,
              borderBottom: "1px solid var(--gray-200)",
            }}
          >
            Setpoint history ({detail.setpoint_history.length})
          </div>
          <div
            style={{
              maxHeight: 160,
              overflowY: "auto",
              padding: ".5rem .75rem",
              fontSize: ".8rem",
            }}
          >
            {detail.setpoint_history.map((sp) => (
              <div key={sp.id} style={{ display: "flex", flexWrap: "wrap", gap: ".75rem" }}>
                <span className="font-mono text-muted">
                  <TimeOrDash iso={sp.timestamp} />
                </span>
                <span style={{ fontWeight: 600 }}>{fmtTemp(sp.setpoint)}</span>
                {sp.reason && <span className="text-muted">{sp.reason}</span>}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Fallback: vent start/end maps if detail not yet loaded but snapshot present */}
      {!detail && (Object.keys(ventStart).length > 0 || Object.keys(ventEnd).length > 0) && (
        <div className="text-sm text-muted">
          Vents at start: {Object.keys(ventStart).length} • Vents at end:{" "}
          {Object.keys(ventEnd).length}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Events tab
// ---------------------------------------------------------------------------

const LEVEL_COLORS: Record<string, string> = {
  info: "var(--blue-text)",
  warning: "var(--orange-text)",
  error: "var(--red-text)",
};
const LEVEL_MARKS: Record<string, string> = { info: "●", warning: "▲", error: "■" };

// Every category the backend emits (see `emit()` in routes.py and
// `EventLogger.log` call sites), plus the "all" pass-through. Kept in
// lockstep with the backend by test_event_log_categories.py — a category
// with no chip here is one a user cannot isolate (Issue #580).
const CATEGORIES = [
  "all",
  "system",
  "api",
  "auth",
  "engine",
  "fan",
  "presence",
  "ha",
  "dev",
  "reconcile",
];
const ALL_LEVELS = ["info", "warning", "error"];
const LEVEL_OPTIONS = ALL_LEVELS.map((v) => ({ value: v, label: v[0].toUpperCase() + v.slice(1) }));
const CATEGORY_OPTIONS = CATEGORIES.filter((c) => c !== "all").map((c) => ({ value: c, label: c }));

/** What an event is about, for the right-hand column: a room, a thermostat or an entity. */
function eventSource(entry: EventLogEntry): string {
  const d = entry.details ?? {};
  const pick = (k: string) => (typeof d[k] === "string" ? (d[k] as string) : "");
  return pick("room_name") || pick("thermostat") || pick("entity_id");
}

// Two rows are "the same thing again" when they differ only in which entity
// or room they name — "Opened vent cover.a" ×5 at the start of every cycle,
// or a reconcile pass re-closing five drifted vents. Folding them into one
// row keeps the rare events visible in a day of thousands.
const ENTITY = /\b[a-z_]+\.[a-z0-9_]+\b/g;
const PARENS = /\([^)]*\)/g;
const FOLD_WINDOW_MS = 5_000;
const template = (e: EventLogEntry) =>
  `${e.level}|${e.category}|${e.message.replace(ENTITY, "*").replace(PARENS, "()")}`;
const instant = (e: EventLogEntry) => Date.parse(e.timestamp + "Z");

/** Consecutive same-template rows within a few seconds of each other → one group. */
function foldEvents(rows: EventLogEntry[]): EventLogEntry[][] {
  const out: EventLogEntry[][] = [];
  for (const row of rows) {
    const last = out[out.length - 1];
    if (
      last &&
      template(last[0]) === template(row) &&
      Math.abs(instant(last[0]) - instant(row)) <= FOLD_WINDOW_MS
    ) {
      last.push(row);
    } else {
      out.push([row]);
    }
  }
  return out;
}

function EventEntry({ entry, repeats }: { entry: EventLogEntry; repeats?: EventLogEntry[] }) {
  const [expanded, setExpanded] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const color = LEVEL_COLORS[entry.level] ?? "var(--gray-600)";
  const source = eventSource(entry);
  const more = repeats?.length ?? 0;

  return (
    <div className={`event-entry level-${entry.level}`}>
      <button
        type="button"
        className="event-main"
        aria-expanded={entry.details ? expanded : undefined}
        disabled={!entry.details}
        onClick={() => setExpanded((e) => !e)}
      >
        <span className="event-ts">
          <Time value={entry.timestamp + "Z"} kind="time" />
        </span>
        <span className="event-level" style={{ color }} aria-label={entry.level}>
          {LEVEL_MARKS[entry.level] ?? "●"}
        </span>
        <span className="event-category">{entry.category}</span>
        <span className="event-msg">{entry.message}</span>
        {source && <span className="event-source">{source}</span>}
      </button>
      {more > 0 && (
        <button type="button" className="event-repeats" onClick={() => setShowAll((s) => !s)}>
          {showAll ? "Hide" : `+${more} more like this`}
        </button>
      )}
      {expanded && entry.details && (
        <pre className="event-details">{JSON.stringify(entry.details, null, 2)}</pre>
      )}
      {showAll && repeats && (
        <div className="event-repeat-list">
          {repeats.map((r) => (
            <EventEntry key={r.id} entry={r} />
          ))}
        </div>
      )}
    </div>
  );
}

/** Does a live event belong in the list under the current filters? */
function matchesLive(
  e: EventLogEntry,
  f: { levels: string[]; categories: string[]; q: string; thermostats: string[]; rooms: string[] }
): boolean {
  if (f.levels.length && !f.levels.includes(e.level)) return false;
  if (f.categories.length && !f.categories.includes(e.category)) return false;
  if (f.q && !e.message.toLowerCase().includes(f.q.toLowerCase())) return false;
  const d = e.details ?? {};
  if (f.thermostats.length && !f.thermostats.includes(d.thermostat as string)) return false;
  // A vent or sensor event names its entity, not its room; only the backend
  // can map that, so with a room filter on a live row waits for a refresh.
  if (f.rooms.length && !f.rooms.includes(d.room_id as string)) return false;
  return true;
}

function EventsTab() {
  const { tz, today, oldest, stripStart, stripEnd, day, pick, older, newer } =
    useDayRange(eventBrowseDays);
  const [filters, setFilters] = useState<PickedFilters>({});
  const [search, setSearch] = useState("");
  const [q, setQ] = useState("");
  const [fold, setFold] = useState(true);
  const [sheetOpen, setSheetOpen] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [summary, setSummary] = useState<EventLogSummary | null>(null);
  // Under CI the feed starts paused: the pinned demo day is deterministic, but
  // websocket pushes from the live engine would add rows between the update
  // and verify passes of the golden screenshots.
  const [paused, setPaused] = useState(ciPinned(false, true));
  const [showClearModal, setShowClearModal] = useState(false);
  const [clearing, setClearing] = useState(false);

  // Search as you type, without a request per keystroke.
  useEffect(() => {
    const t = setTimeout(() => setQ(search.trim()), 300);
    return () => clearTimeout(t);
  }, [search]);

  const apiFilters = useMemo(
    () => ({
      levels: pickedValues(filters, "level"),
      categories: pickedValues(filters, "category"),
      thermostats: pickedValues(filters, "thermostat"),
      rooms: pickedValues(filters, "room"),
      q,
    }),
    [filters, q]
  );
  const filterKey = JSON.stringify(apiFilters);

  const fetchPage = useCallback(
    (d: string, offset: number) =>
      getEventLogs({ limit: PAGE_SIZE, offset, ...zonedDayBounds(tz.zone, d), ...apiFilters }),
    [tz.zone, apiFilters]
  );
  const { sections, loadMore, continueTo, prepend } = useDaySections<EventLogEntry>(
    day,
    `${filterKey}|${refresh}`,
    fetchPage
  );

  const range = summaryRange(
    stripStart,
    stripEnd,
    day,
    sections.length ? sections[sections.length - 1].day : day
  );
  useEffect(() => {
    let cancelled = false;
    getEventLogSummary({ ...range, day }, apiFilters)
      .then((s) => !cancelled && setSummary(s))
      .catch(() => !cancelled && setSummary(null));
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [day, filterKey, refresh, range.start, range.end]);

  // Live: a new event joins the top of today's list while today is shown.
  const live = useRef({ paused, apiFilters, showingToday: false });
  useEffect(() => {
    live.current = { paused, apiFilters, showingToday: sections[0]?.day === tz.today() };
  });
  useEffect(() => {
    const cleanup = connectWS((event) => {
      const cur = live.current;
      if (event.type !== "log_event" || cur.paused || !cur.showingToday) return;
      const entry = event.data as unknown as EventLogEntry;
      if (matchesLive(entry, cur.apiFilters)) prepend(tz.today(), entry);
    });
    return cleanup;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleClear = async () => {
    setClearing(true);
    try {
      await clearEventLogs();
      setRefresh((n) => n + 1);
    } finally {
      setClearing(false);
      setShowClearModal(false);
    }
  };

  const groups: FilterGroup[] = [
    {
      key: "level",
      title: "Level",
      options: mergeOptions(LEVEL_OPTIONS, summary?.facets.level, filters.level),
    },
    {
      key: "category",
      title: "Category",
      options: mergeOptions(CATEGORY_OPTIONS, summary?.facets.category, filters.category),
    },
    {
      key: "thermostat",
      title: "Thermostat",
      options: mergeOptions([], summary?.facets.thermostat, filters.thermostat),
    },
    { key: "room", title: "Room", options: mergeOptions([], summary?.facets.room, filters.room) },
  ];
  const filtered = pickedCount(filters) > 0 || q !== "";
  const byDay = new Map((summary?.days ?? []).map((d) => [d.date, d]));
  const strip: StripDay[] = (summary?.days ?? [])
    .filter((d) => d.date >= stripStart && d.date <= stripEnd)
    .map((d) => ({
      date: d.date,
      total: d.total,
      alert: d.warning + d.error,
      all: d.all,
    }));
  const toggle = (key: string, p: Picked) => setFilters((f) => togglePicked(f, key, p));

  return (
    <div>
      <div className="card log-controls">
        {summary && (
          <DayStrip
            tz={tz}
            days={strip}
            selected={day}
            today={today}
            noun="events"
            onSelect={pick}
            onOlder={older}
            onNewer={newer}
          />
        )}
        <FilterBar
          search={search}
          onSearch={setSearch}
          filters={filters}
          groups={groups}
          onOpen={() => setSheetOpen(true)}
          onRemove={toggle}
        >
          <button
            className={`btn btn-sm ${paused ? "btn-primary" : "btn-secondary"}`}
            onClick={() => setPaused((p) => !p)}
            title="New events join today's list as they happen"
          >
            {paused ? "▶ Resume" : "⏸ Pause"}
          </button>
          <button
            className="btn btn-sm btn-danger"
            onClick={() => setShowClearModal(true)}
            disabled={clearing}
          >
            Clear logs
          </button>
        </FilterBar>
      </div>

      {sections.map((sec, i) => {
        const items = fold ? foldEvents(sec.rows) : sec.rows.map((r) => [r]);
        let lastHour = "";
        return (
          <section key={sec.day} className="log-day" aria-label={sec.day}>
            <DayHeader
              tz={tz}
              day={sec.day}
              today={today}
              first={oldest}
              count={countLabel(byDay.get(sec.day), filtered, "events")}
              onStep={pick}
            />
            {/* Rendered live even under CI: the pinned demo day plus the
                paused-under-CI websocket make the list deterministic, so the
                goldens exercise the real entry rendering. */}
            <div className="card event-feed">
              {items.map(([head, ...rest]) => {
                const hour = tz.format(head.timestamp + "Z", "time", { hour: "numeric" });
                const divider = hour !== lastHour;
                lastHour = hour;
                return (
                  <div key={head.id}>
                    {divider && <div className="event-hour">{hour}</div>}
                    <EventEntry entry={head} repeats={rest.length ? rest : undefined} />
                  </div>
                );
              })}
              <SectionTail
                section={sec}
                isLast={i === sections.length - 1}
                first={oldest}
                noun="events"
                olderLabel={weekdayName(tz, addDays(sec.day, -1))}
                onLoadMore={() => loadMore(sec)}
                onContinue={() => continueTo(addDays(sec.day, -1))}
              />
            </div>
          </section>
        );
      })}

      {sheetOpen && (
        <FilterSheet
          title="Filter events"
          groups={groups}
          filters={filters}
          onToggle={toggle}
          onReset={() => setFilters({})}
          onClose={() => setSheetOpen(false)}
        >
          <label className="log-sheet-toggle">
            <input type="checkbox" checked={fold} onChange={(e) => setFold(e.target.checked)} />{" "}
            Fold repeated rows (e.g. five vents opened at once)
          </label>
        </FilterSheet>
      )}

      {showClearModal && (
        <ConfirmDialog
          title="Clear all event logs?"
          message="This will permanently delete all event log entries from the database. This action cannot be undone."
          confirmLabel="Clear all logs"
          onConfirm={handleClear}
          onCancel={() => setShowClearModal(false)}
        />
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Retention settings tab
// ---------------------------------------------------------------------------

// The backend's own defaults (`get_log_retention` in api/routes.py), i.e. what
// the GET returns when neither setting was ever written. Named rather than
// inlined so the seed and the warning copy below cannot drift apart from each
// other; the failure-path test in Logs.coverage.test.tsx pins both the seeded
// value and the whole warning sentence, so a divergence fails there. Same
// reasoning as SENSOR_STALE_DEFAULT_MIN in Thermostats.tsx.
const EVENT_LOG_RETENTION_DEFAULT_DAYS = 7;
const CYCLE_LOG_RETENTION_DEFAULT_DAYS = 30;
const METRICS_RETENTION_DEFAULT_DAYS = 365;
// Mirrors db.MAX_RETENTION_DAYS (~100 years). The backend rejects anything
// above it with a 400, because every consumer of these settings subtracts them
// from today's date and timedelta overflows a little past 739,000 days — which
// used to take the purge job, and with it the add-on's startup, down. Clamped
// here as well as declared as `max` so the form cannot compose a body the API
// will refuse.
const MAX_RETENTION_DAYS = 36500;

function RetentionSettings() {
  // Seeded with the backend's own defaults so the inputs never render from
  // `null`, and gated on the mount fetch so a late resolve cannot land on top
  // of what the operator is typing (#600). `loadFailed` below is the other half
  // of CLAUDE.md pitfall #9, which this component was missing (#605).
  const [form, setForm] = useState<LogRetentionSettings>({
    event_log_retention_days: EVENT_LOG_RETENTION_DEFAULT_DAYS,
    cycle_log_retention_days: CYCLE_LOG_RETENTION_DEFAULT_DAYS,
    metrics_retention_days: METRICS_RETENTION_DEFAULT_DAYS,
  });
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");
  // Separate from `error` on purpose, exactly as SensorStalenessCard keeps it
  // separate from `status`: `save()` clears `error`, and a warning that the
  // numbers on screen are fabricated defaults must NOT be erased by the very
  // Save it exists to warn about (#605).
  const [loadFailed, setLoadFailed] = useState(false);

  // Cancel the "Saved!" reset timer on unmount so it can't fire setSaved()
  // after the component is gone (otherwise the callback hits a torn-down
  // jsdom — "window is not defined" — in CI).
  const savedTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    // `cancelled` is not ceremony: <StrictMode> (main.tsx) runs setup → cleanup
    // → setup, so without it TWO GETs are in flight and the loser writes into a
    // form the winner already made editable — reopening exactly the race the
    // loading gate exists to close, one response later.
    let cancelled = false;
    getLogRetention()
      .then((data) => {
        if (cancelled) return;
        setForm(data);
        setLoading(false);
      })
      .catch(() => {
        if (cancelled) return;
        // Record that the seeded 7/30/365 are fabricated, not loaded. Without
        // this a form showing 7/30/365 after a failed GET is pixel-identical to
        // one showing a genuinely-default configuration, and one Save writes
        // 7/30/365 over a configured 90/365/1825 — and the metrics number is
        // the one _purge_old_logs then hard-DELETEs on, irreversibly, taking
        // all four cascading child tables with it via ON DELETE CASCADE
        // (#605, #617).
        setLoadFailed(true);
        setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    return () => {
      if (savedTimerRef.current !== null) clearTimeout(savedTimerRef.current);
    };
  }, []);

  const save = async () => {
    setSaving(true);
    setError("");
    try {
      const updated = await setLogRetention(form);
      setForm(updated);
      // The form now holds what the server holds, so the "these are defaults"
      // warning has stopped being true. Only a *successful* write clears it —
      // a rejected Save leaves the numbers fabricated (#605).
      setLoadFailed(false);
      setSaved(true);
      if (savedTimerRef.current !== null) clearTimeout(savedTimerRef.current);
      savedTimerRef.current = setTimeout(() => setSaved(false), 2000);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Save failed");
    } finally {
      setSaving(false);
    }
  };

  if (loading)
    return (
      <div className="loading">
        <div className="spinner" /> Loading settings…
      </div>
    );

  return (
    <div className="card" style={{ maxWidth: 560 }}>
      <div className="card-title" style={{ marginBottom: ".25rem" }}>
        Data Retention
      </div>
      <p className="text-sm text-muted" style={{ marginBottom: "1.5rem" }}>
        Log retention controls what you can browse; metrics retention controls how far back your
        charts can reach. The scheduler runs a purge daily and on each startup.
      </p>

      {/* Warn-only, matching SensorStalenessCard: Save stays live, so this line
          is the only thing between a failed GET and an irreversible purge. It
          names EVERY fabricated number so the operator can compare them against
          what they believe they configured, and says the write covers all three
          fields — save() posts the whole form, so editing only one still ships
          the others' defaults. It calls out metrics retention by consequence
          too (#617): that is the only one of the three whose number decides
          what gets irreversibly deleted. Phrased as a statement about the *load*
          rather than about what is on screen, so it stays true once the
          operator starts editing the inputs. Rendered only when loadFailed is
          set, so the settled tab (and its goldens) are unchanged. The shared
          <Alert> (#213) rather than a hand-rolled div or the `.badge badge-red`
          below: it carries role="alert" so the one line standing between a
          failed GET and an irreversible purge is announced, and .badge is an
          uppercasing inline-flex pill built for labels, not sentences. */}
      {loadFailed && (
        <Alert variant="warning" testId="retention-load-failed">
          {/* One expression, so this renders as a single text node — a message
              split across nodes by JSX interpolation cannot be matched by
              getByText (same note in SensorStalenessCard, Thermostats.tsx), and
              the apostrophe stays a plain ' rather than the ’ an escaped JSX
              entity needs. */}
          {`Couldn't load your saved retention settings — the numbers below started as the ${EVENT_LOG_RETENTION_DEFAULT_DAYS}-day event log, ${CYCLE_LOG_RETENTION_DEFAULT_DAYS}-day cycle history and ${METRICS_RETENTION_DEFAULT_DAYS}-day metrics defaults, not your configured values. Saving overwrites all three fields, and lowering metrics retention permanently deletes history.`}
        </Alert>
      )}

      {error && (
        <div className="badge badge-red" style={{ marginBottom: "1rem" }}>
          {error}
        </div>
      )}

      <div className="form-group">
        <label className="form-label">Event log retention (days)</label>
        <input
          className="form-control"
          type="number"
          min="1"
          max={MAX_RETENTION_DAYS}
          value={form.event_log_retention_days}
          onChange={(e) =>
            setForm((f) => ({
              ...f,
              event_log_retention_days: Math.min(
                MAX_RETENTION_DAYS,
                Math.max(1, parseInt(e.target.value) || 1)
              ),
            }))
          }
          // Disabled while the POST is in flight for the same reason the button
          // is, and for the same reason SensorStalenessCard disables its input:
          // save() adopts the server's echo with setForm(updated), so that
          // write lands on anything typed in the meantime — and the green
          // "Saved!" badge would then confirm a value the operator had just
          // replaced.
          disabled={saving}
        />
        <div className="form-hint">
          Event logs capture every engine action, vent movement, presence event, and state change.
          High volume — recommended 7 days. Older rows are deleted automatically.
        </div>
      </div>

      <div className="form-group">
        <label className="form-label">Cycle history retention (days)</label>
        <input
          className="form-control"
          type="number"
          min="1"
          max={MAX_RETENTION_DAYS}
          value={form.cycle_log_retention_days}
          onChange={(e) =>
            setForm((f) => ({
              ...f,
              cycle_log_retention_days: Math.min(
                MAX_RETENTION_DAYS,
                Math.max(1, parseInt(e.target.value) || 1)
              ),
            }))
          }
          disabled={saving}
        />
        <div className="form-hint">
          How far back the <strong>Cycles</strong> tab lists cycles. This is a display window only —
          it deletes nothing itself. Cycles older than this stay in the database and stay counted by
          every chart on the Metrics page, for as long as <strong>metrics retention</strong> below
          keeps them. That setting is also a hard cap on this one: if it is the smaller of the two,
          this list stops where it does, because the older cycles really are gone.
        </div>
      </div>

      <div className="form-group">
        <label className="form-label">Metrics retention (days)</label>
        <input
          className="form-control"
          type="number"
          min="0"
          max={MAX_RETENTION_DAYS}
          value={form.metrics_retention_days}
          onChange={(e) =>
            setForm((f) => ({
              ...f,
              // Floor of 0, not 1: 0 is a real setting here ("keep forever"),
              // which is why this field cannot reuse the siblings' Math.max(1,
              // …). An empty input reads as 0 the same way the siblings read as
              // their own minimum.
              metrics_retention_days: Math.min(
                MAX_RETENTION_DAYS,
                Math.max(0, parseInt(e.target.value) || 0)
              ),
            }))
          }
          disabled={saving}
        />
        <div className="form-hint">
          How far back the <strong>Metrics</strong> page can reach, and the only setting that
          deletes cycle records. Every chart is computed live from them, and deleting one takes its
          whole detail with it: the per-room results, the temperature samples, the setpoint history
          and the vent events. <strong>Lowering this permanently destroys history</strong> on the
          next purge; there is no undo. Use <strong>0</strong> to keep everything forever. This is
          also the setting that decides database size — the bulk is one temperature sample per
          active room per minute of run time, so the cost tracks how much your system actually runs,
          not how many cycles it logs. Maximum {MAX_RETENTION_DAYS} days.
        </div>
      </div>

      <div style={{ display: "flex", gap: ".75rem", alignItems: "center" }}>
        <button className="btn btn-primary" onClick={save} disabled={saving}>
          {saving ? "Saving…" : "Save"}
        </button>
        {saved && <span className="badge badge-green">Saved!</span>}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export default function Logs() {
  const [tab, setTab] = useState<"events" | "cycles" | "retention">("events");

  return (
    // data-testid is the visual suite's capture target (logs.spec.ts). The
    // Retention tab is a static form that grew past one viewport when metrics
    // retention was added (#617), so its golden captures this element with a
    // tall viewport rather than the page — see that spec for why fullPage is
    // the wrong tool here.
    <div data-testid="logs-page">
      <div className="page-header">
        <div>
          <div className="page-title">Logs</div>
          <div className="page-subtitle">One day at a time, in house time</div>
        </div>
        <div className="tab-bar">
          <button
            className={`tab-btn ${tab === "events" ? "active" : ""}`}
            onClick={() => setTab("events")}
          >
            Events
          </button>
          <button
            className={`tab-btn ${tab === "cycles" ? "active" : ""}`}
            onClick={() => setTab("cycles")}
          >
            Cycles
          </button>
          <button
            className={`tab-btn ${tab === "retention" ? "active" : ""}`}
            onClick={() => setTab("retention")}
          >
            Retention
          </button>
        </div>
      </div>

      {tab === "events" && <EventsTab />}
      {tab === "cycles" && <CyclesTab />}
      {tab === "retention" && <RetentionSettings />}
    </div>
  );
}
