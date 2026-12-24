// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * One collapsible section of the Thermostats page (Issue #786).
 *
 * The header is a real `<button aria-expanded aria-controls>` inside a heading,
 * and it always shows a one-line summary of the section's current values, so
 * a collapsed page still reads as an overview. A warning chip stays on the
 * header while collapsed, so collapsing never hides a misconfiguration.
 *
 * The panel is hidden with the `hidden` attribute, never unmounted: children
 * such as `FanSettings` run their own fetches, and remounting on every open
 * would refetch and could land a late response on top of typing (CLAUDE.md
 * pitfall #9). Opening and closing has no animation, so screenshots of either
 * state are stable.
 */
import type { ReactNode } from "react";

export function Chevron({ open }: { open: boolean }) {
  return (
    <svg
      className="tsec-chevron"
      width="14"
      height="14"
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      aria-hidden="true"
      style={{ transform: open ? "rotate(90deg)" : undefined }}
    >
      <path d="M6 3l5 5-5 5" />
    </svg>
  );
}

export default function CollapsibleSection({
  id,
  domId,
  title,
  summary,
  warning,
  edited = false,
  open,
  onToggle,
  children,
}: {
  /** The section's id in `thermostatSections.json`; drives the test id. */
  id: string;
  /** The element id, which is also the deep-link hash (`#<domId>`). */
  domId: string;
  title: string;
  summary: string;
  warning?: string | null;
  edited?: boolean;
  open: boolean;
  onToggle: () => void;
  children: ReactNode;
}) {
  const panelId = `${domId}-panel`;
  return (
    <section className="tsec" id={domId} data-testid={`thermo-section-${id}`}>
      <h3 className="tsec-heading">
        <button
          type="button"
          className="tsec-toggle"
          aria-expanded={open}
          aria-controls={panelId}
          onClick={onToggle}
        >
          <Chevron open={open} />
          <span className="tsec-title">{title}</span>
          <span className="tsec-summary">{summary}</span>
          {(warning || edited) && (
            <span className="tsec-chips">
              {warning && <span className="badge badge-orange">{warning}</span>}
              {edited && <span className="badge badge-blue">Edited</span>}
            </span>
          )}
        </button>
      </h3>
      <div id={panelId} className="tsec-panel" hidden={!open}>
        {children}
      </div>
    </section>
  );
}

/**
 * The rest of a long help text, behind a "More" disclosure. The first
 * sentence stays visible above it.
 */
export function MoreHint({ children, label = "More" }: { children: ReactNode; label?: string }) {
  return (
    <details className="form-hint more-hint">
      <summary>{label}</summary>
      <div className="more-hint-body">{children}</div>
    </details>
  );
}
