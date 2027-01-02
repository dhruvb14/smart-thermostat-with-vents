// SPDX-License-Identifier: AGPL-3.0-or-later
import { useCallback, useEffect, useRef, useState } from "react";
import { dismissUpdate, getUpdateCheck, type UpdateCheck } from "../api";
import { notifyStateChanged, onStateChanged } from "../stateEvents";
import { productName } from "../updateCheck";

/**
 * "A newer Plenum is available" notice (Issue #828).
 *
 * Rendered once in ``App.tsx`` above the page. It asks the backend once on
 * mount (the backend reaches GitHub only when asked, and caches the answer),
 * and again when the Settings Version card checks or a dismissal happens. It
 * shows nothing when there is no update, when the check could not reach
 * GitHub, on a dev/CI build, or when this version was dismissed — a newer
 * release than the dismissed one brings it back.
 */
export default function UpdateBanner() {
  const [check, setCheck] = useState<UpdateCheck | null>(null);
  const [dismissing, setDismissing] = useState(false);
  const latestRequest = useRef(0);

  const load = useCallback(() => {
    // Only the newest response may land, so a slow one cannot bring back a
    // banner that was just dismissed.
    const request = ++latestRequest.current;
    getUpdateCheck()
      .then((c) => {
        if (request === latestRequest.current) setCheck(c);
      })
      .catch(() => {});
  }, []);

  useEffect(() => load(), [load]);
  useEffect(() => onStateChanged("update-check", load), [load]);

  if (!check || check.status !== "ok" || !check.update_available || check.dismissed) return null;
  const latest = check.latest_version as string;

  const handleDismiss = () => {
    setDismissing(true);
    dismissUpdate(latest)
      .then((updated) => {
        setCheck(updated);
        notifyStateChanged("update-check");
      })
      .catch(() => {})
      .finally(() => setDismissing(false));
  };

  return (
    <div
      className="card"
      role="status"
      data-testid="update-banner"
      style={{ borderLeft: "3px solid var(--blue)", marginBottom: "1rem" }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "baseline",
          justifyContent: "space-between",
          gap: ".5rem",
          flexWrap: "wrap",
        }}
      >
        <strong>{`⬆ ${productName(check)} ${latest} is available`}</strong>
        <button className="btn btn-secondary" onClick={handleDismiss} disabled={dismissing}>
          Dismiss
        </button>
      </div>
      <div className="text-sm" style={{ marginTop: ".5rem", color: "var(--gray-700)" }}>
        {`You're running ${check.current_version}. Update it from the add-on's page in Home Assistant (Settings → Add-ons).`}
      </div>
    </div>
  );
}
