// SPDX-License-Identifier: AGPL-3.0-or-later
import { useCallback, useEffect, useRef, useState } from "react";
import { getUpdateCheck, type UpdateCheck } from "../api";
import { useTimeZone } from "../contexts";
import { notifyStateChanged, onStateChanged } from "../stateEvents";
import { productName } from "../updateCheck";

/** The line under the version that says what the last check found. */
function checkSummary(check: UpdateCheck): string {
  if (check.status === "not_applicable") {
    return "This is a development build, so Plenum does not check GitHub for updates.";
  }
  if (check.status === "unavailable") {
    return "Could not reach GitHub to check for a newer version. Plenum keeps running normally; try again later.";
  }
  if (!check.update_available) return "This is the latest version.";
  const dismissed = check.dismissed ? " You dismissed the banner for this version." : "";
  return `${productName(check)} ${check.latest_version} is available. Update it from the add-on's page in Home Assistant.${dismissed}`;
}

/**
 * Settings → Version (Issue #828): the running backend's version, what the
 * last GitHub check found, and a "Check now" button that skips the backend's
 * cache. It also lets someone who dismissed the banner still see the update.
 */
export default function VersionCard() {
  const tz = useTimeZone();
  const [check, setCheck] = useState<UpdateCheck | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [checking, setChecking] = useState(false);
  const latestRequest = useRef(0);

  const load = useCallback((refresh: boolean) => {
    const request = ++latestRequest.current;
    return getUpdateCheck(refresh)
      .then((c) => {
        if (request !== latestRequest.current) return;
        setCheck(c);
        setLoadFailed(false);
      })
      .catch(() => {
        if (request === latestRequest.current) setLoadFailed(true);
      });
  }, []);

  useEffect(() => {
    void load(false);
  }, [load]);
  useEffect(() => onStateChanged("update-check", () => void load(false)), [load]);

  const checkNow = () => {
    setChecking(true);
    void load(true).finally(() => {
      setChecking(false);
      notifyStateChanged("update-check");
    });
  };

  let body: React.ReactNode;
  if (check) {
    body = (
      <>
        <div>
          <strong>{check.current_version}</strong>
          {check.channel && <span className="text-muted">{` (${check.channel})`}</span>}
        </div>
        <div className="text-sm" style={{ marginTop: ".25rem" }} data-testid="version-summary">
          {checkSummary(check)}
        </div>
        {check.checked_at && (
          <div className="text-sm text-muted" title={tz.tooltip(check.checked_at)}>
            {`Checked ${tz.format(check.checked_at)}`}
          </div>
        )}
      </>
    );
  } else if (loadFailed) {
    body = <span className="badge badge-red">Could not load the running version.</span>;
  } else {
    body = <span className="text-muted">Loading…</span>;
  }

  return (
    <div className="card" style={{ marginBottom: "1rem" }} data-testid="version-card">
      <div
        className="card-title"
        style={{
          marginBottom: ".25rem",
          display: "flex",
          justifyContent: "space-between",
          alignItems: "baseline",
          gap: ".5rem",
        }}
      >
        Version
        <button
          className="btn btn-secondary"
          onClick={checkNow}
          disabled={checking || check?.status === "not_applicable"}
        >
          {checking ? "Checking…" : "Check now"}
        </button>
      </div>
      <div style={{ marginBottom: ".5rem" }}>{body}</div>
      <div className="form-hint">
        Plenum asks GitHub for the newest published version only when asked: when the app or this
        page opens, or when you press Check now. It keeps the answer for 6 hours. When a newer
        version is out, a banner appears at the top of every page until you dismiss it; it comes
        back for the next version.
      </div>
    </div>
  );
}
