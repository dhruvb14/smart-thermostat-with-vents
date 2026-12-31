// SPDX-License-Identifier: AGPL-3.0-or-later
import { useEffect, useRef, useState } from "react";
import { confirmHttps, getHttpsStatus, isIngress, setHttps, type HttpsStatus } from "../api";
import { Frozen } from "../ci";
import { formatCountdown } from "../countdown";
import Time from "./Time";

/** The backend's own defaults (backend/tls.py), used until the GET lands. */
export const DEFAULT_CERTFILE = "/ssl/fullchain.pem";
export const DEFAULT_KEYFILE = "/ssl/privkey.pem";
/** How often the card re-reads the setting while a trial runs. */
const TRIAL_POLL_MS = 5000;

/**
 * Where the browser should go to reach Plenum's own HTTPS web UI, or null when
 * that cannot be known (ingress with the web UI port unpublished).
 *
 * Under ingress the page's host is Home Assistant's, which is also the add-on
 * host, but its port is HA's; the published port comes from the Supervisor.
 * On a direct page the browser is already on Plenum's port.
 */
// eslint-disable-next-line react-refresh/only-export-components
export function httpsAddress(
  status: Pick<HttpsStatus, "web_host_port">,
  loc: { hostname: string; port: string },
  ingress: boolean
): string | null {
  const port = status.web_host_port ?? (ingress ? null : loc.port || null);
  if (ingress && port === null) return null;
  return `https://${loc.hostname}${port === null ? "" : `:${port}`}/`;
}

/**
 * HTTPS for the web UI and MCP ports (Issue #817), on the Settings page.
 *
 * Turning HTTPS on starts a 5-minute trial: unless Keep HTTPS is pressed from
 * Plenum's HTTPS address before the deadline, Plenum rolls both ports back to
 * HTTP. The deadline is stored by the backend, so a restart cannot skip it.
 */
export default function HttpsCard() {
  // Gated on the mount fetch so a late resolve cannot overwrite typing, seeded
  // with the backend's defaults (CLAUDE.md pitfall #9).
  const [status, setStatus] = useState<HttpsStatus | null>(null);
  const [certfile, setCertfile] = useState(DEFAULT_CERTFILE);
  const [keyfile, setKeyfile] = useState(DEFAULT_KEYFILE);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; msg: string } | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [unreachable, setUnreachable] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  // Bumped when the answer to Turn on, Turn off, Switch or Keep HTTPS lands. A
  // trial poll sent before that answers for the old state, so it is dropped.
  // The poll effect's cleanup flag alone does not cover this: React runs that
  // cleanup after the re-render, and an answer arriving in between used to
  // put a finished trial back on screen.
  const actionCount = useRef(0);

  const adopt = (s: HttpsStatus) => {
    setStatus(s);
    setCertfile(s.certfile);
    setKeyfile(s.keyfile);
  };

  useEffect(() => {
    let cancelled = false;
    getHttpsStatus()
      .then((s) => {
        if (cancelled) return;
        adopt(s);
        setLoading(false);
      })
      .catch(() => {
        if (cancelled) return;
        setLoadFailed(true);
        setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const trialUntil = status?.trial_until ?? null;

  // While a trial runs: tick the countdown and re-read the setting, so a
  // rollback or a confirm from another tab shows up here.
  useEffect(() => {
    if (!trialUntil) return;
    // A poll still in flight when the trial ends (Keep HTTPS, Turn off) or the
    // card unmounts must not write its stale answer back.
    let cancelled = false;
    const tick = setInterval(() => setNow(Date.now()), 1000);
    const poll = setInterval(() => {
      const sentAfter = actionCount.current;
      const stale = () => cancelled || actionCount.current !== sentAfter;
      getHttpsStatus()
        .then((s) => {
          if (stale()) return;
          setUnreachable(false);
          setStatus(s);
        })
        .catch(() => {
          if (!stale()) setUnreachable(true);
        });
    }, TRIAL_POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(tick);
      clearInterval(poll);
    };
  }, [trialUntil]);

  const submit = async (enabled: boolean) => {
    setSaving(true);
    setMessage(null);
    try {
      const s = await setHttps(enabled, certfile, keyfile);
      actionCount.current += 1;
      adopt(s);
      setLoadFailed(false);
      setUnreachable(false);
      setMessage({ ok: true, msg: enabled ? "HTTPS is on — confirm it below" : "Saved" });
    } catch (err) {
      setMessage({ ok: false, msg: (err as Error).message });
    } finally {
      setSaving(false);
    }
  };

  const keep = async () => {
    setSaving(true);
    setMessage(null);
    try {
      const s = await confirmHttps();
      actionCount.current += 1;
      adopt(s);
      setMessage({ ok: true, msg: "HTTPS kept" });
    } catch (err) {
      setMessage({ ok: false, msg: (err as Error).message });
    } finally {
      setSaving(false);
    }
  };

  const enabled = status?.enabled ?? false;
  const pathsChanged =
    status !== null && (certfile !== status.certfile || keyfile !== status.keyfile);
  const address = status ? httpsAddress(status, window.location, isIngress) : null;
  const certificate = status?.certificate ?? null;
  const certNames = certificate
    ? (certificate.names.length ? certificate.names : [certificate.subject]).filter(Boolean)
    : [];
  const remaining = trialUntil
    ? Math.max(0, Math.round((new Date(trialUntil).getTime() - now) / 1000))
    : 0;

  let stateLabel = "Serving HTTP";
  let dot = "var(--red)";
  if (trialUntil) {
    stateLabel = "HTTPS on trial — waiting for Keep HTTPS";
    dot = "var(--orange)";
  } else if (status?.serving_https) {
    stateLabel = "Serving HTTPS";
    dot = "var(--green)";
  }

  return (
    <div className="card" style={{ marginBottom: "1rem" }} data-testid="https-card">
      <div className="card-title">HTTPS</div>

      <div className="form-hint" style={{ marginBottom: ".75rem" }}>
        Serve Plenum&apos;s own ports over HTTPS with a certificate you already have, such as the
        one Home Assistant&apos;s Let&apos;s Encrypt add-on writes. This switches{" "}
        <strong>both</strong> the web UI port (<code>8099</code>) and the MCP server port (
        <code>9099</code>) to the same certificate. They always switch together: the MCP server
        cannot stay on HTTP while the web UI uses HTTPS. The Home Assistant sidebar panel is not
        affected and keeps working either way.
      </div>

      {loading ? (
        <div className="loading" style={{ padding: ".5rem 0" }}>
          <div className="spinner" /> Loading HTTPS setting…
        </div>
      ) : (
        <>
          {loadFailed && (
            <div
              className="badge badge-orange"
              style={{ display: "block", marginBottom: ".75rem" }}
            >
              {`Could not load the HTTPS setting. The paths below are Plenum's defaults (${DEFAULT_CERTFILE} and ${DEFAULT_KEYFILE}), not necessarily what is saved.`}
            </div>
          )}

          <div className="mcp-server-status">
            <span className="system-toggle-dot" style={{ background: dot }} />
            <span className="mcp-server-state">{stateLabel}</span>
          </div>

          {status?.last_error && (
            <div className="badge badge-red" style={{ display: "block", margin: ".75rem 0" }}>
              {status.last_error}
            </div>
          )}

          {trialUntil && (
            <div className="https-trial" data-testid="https-trial">
              <p>
                {
                  "You have 5 minutes to check that HTTPS works. Open Plenum at its HTTPS address, check it, and press "
                }
                <strong>Keep HTTPS</strong>
                {
                  " there. If nobody does, Plenum switches the web UI and MCP ports back to HTTP on its own, even if the add-on restarts in between."
                }
              </p>
              <p>
                Rolls back at <Time value={trialUntil} kind="time" /> (
                <Frozen>{formatCountdown(remaining)}</Frozen> left).
              </p>
              {address ? (
                <p>
                  HTTPS address:{" "}
                  <a href={address} target="_blank" rel="noreferrer">
                    {address}
                  </a>
                </p>
              ) : (
                <p className="text-muted">
                  The web UI port is not published, so there is no HTTPS address to open. Set a host
                  port for <code>8099/tcp</code> in the add-on&apos;s Network settings, or turn
                  HTTPS off.
                </p>
              )}
              {status?.request_secure ? (
                <button className="btn btn-primary" onClick={keep} disabled={saving}>
                  Keep HTTPS
                </button>
              ) : (
                <p className="text-muted">
                  This page was not loaded over HTTPS, so Keep HTTPS is not offered here: it only
                  counts from the HTTPS address, because that is what proves HTTPS works.
                </p>
              )}
              {unreachable && (
                <p className="text-muted">
                  This page can no longer reach Plenum at its old address. Open the HTTPS address to
                  continue.
                </p>
              )}
            </div>
          )}

          <div className="form-group" style={{ marginTop: ".75rem" }}>
            <label className="form-label" htmlFor="https-certfile">
              Certificate file
            </label>
            <input
              id="https-certfile"
              className="form-control"
              type="text"
              value={certfile}
              disabled={saving}
              onChange={(e) => setCertfile(e.target.value)}
            />
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor="https-keyfile">
              Private key file
            </label>
            <input
              id="https-keyfile"
              className="form-control"
              type="text"
              value={keyfile}
              disabled={saving}
              onChange={(e) => setKeyfile(e.target.value)}
            />
          </div>

          <dl className="mcp-setup https-setup">
            <dt>Home Assistant OS / Supervised</dt>
            <dd>
              The Let&apos;s Encrypt add-on writes <code>/ssl/fullchain.pem</code> and{" "}
              <code>/ssl/privkey.pem</code>, which are the defaults here. Plenum can read anything
              under <code>/ssl</code> and <code>/share</code>. Publish <code>8099/tcp</code> (and{" "}
              <code>9099/tcp</code> for MCP) in the add-on&apos;s Network settings to reach them.
            </dd>
            <dt>Docker (standalone)</dt>
            <dd>
              Mount the folder holding the certificate into the container, e.g.{" "}
              <code>-v /etc/letsencrypt/live/example.com:/ssl:ro</code>, and enter the paths as the
              container sees them.
            </dd>
            <dt>Renewals</dt>
            <dd>
              Plenum checks the files every few minutes and loads a renewed certificate without a
              restart.
            </dd>
          </dl>

          {certificate && (
            <div style={{ margin: ".75rem 0", fontSize: ".9rem" }} data-testid="https-certificate">
              <div>
                {status?.serving_https
                  ? "Serving the certificate"
                  : "Found a certificate at this path"}
                {certNames.length > 0 && (
                  <>
                    {" for "}
                    <strong>{certNames.join(", ")}</strong>
                  </>
                )}
                , {certificate.expired ? "expired" : "expires"}{" "}
                <Time value={certificate.not_after} kind="date" />.
              </div>
              {certificate.expired && (
                <div className="badge badge-red" style={{ display: "block", marginTop: ".5rem" }}>
                  This certificate has expired. Browsers and MCP clients refuse it until it is
                  renewed.
                </div>
              )}
              {certificate.expires_soon && (
                <div
                  className="badge badge-orange"
                  style={{ display: "block", marginTop: ".5rem" }}
                >
                  This certificate expires within 14 days. Check that its renewal is working.
                </div>
              )}
            </div>
          )}

          {status?.external_url_insecure && (
            <div className="badge badge-orange" style={{ display: "block", margin: ".75rem 0" }}>
              The add-on&apos;s plenum_external_url option still starts with http://. Change it to
              https:// so single sign-on sends you back to the HTTPS address.
            </div>
          )}

          <div
            style={{
              display: "flex",
              gap: ".75rem",
              flexWrap: "wrap",
              alignItems: "center",
              marginTop: "1rem",
            }}
          >
            {enabled ? (
              <>
                <button
                  className="btn btn-secondary"
                  onClick={() => void submit(false)}
                  disabled={saving}
                >
                  Turn off HTTPS
                </button>
                {pathsChanged && (
                  <button
                    className="btn btn-primary"
                    onClick={() => setConfirmOpen(true)}
                    disabled={saving}
                  >
                    Switch to these files
                  </button>
                )}
              </>
            ) : (
              <>
                <button
                  className="btn btn-primary"
                  onClick={() => setConfirmOpen(true)}
                  disabled={saving}
                >
                  Turn on HTTPS
                </button>
                {pathsChanged && (
                  <button
                    className="btn btn-secondary"
                    onClick={() => void submit(false)}
                    disabled={saving}
                  >
                    Save paths
                  </button>
                )}
              </>
            )}
            {message && (
              <span className={`badge ${message.ok ? "badge-green" : "badge-red"}`}>
                {message.msg}
              </span>
            )}
          </div>
        </>
      )}

      {confirmOpen && (
        <div
          className="modal-backdrop"
          onClick={(e) => e.target === e.currentTarget && setConfirmOpen(false)}
        >
          <div className="modal">
            <div className="modal-title">
              {enabled ? "Switch to these files?" : "Turn on HTTPS?"}
            </div>
            <p>
              {enabled
                ? "Plenum restarts the web UI port and the MCP server port with the certificate in these files. Anything connected to either port is disconnected."
                : "Plenum switches the web UI port and the MCP server port to HTTPS together, using this certificate. Anything connected to either port over HTTP is disconnected."}
            </p>
            <p>
              You then have <strong>5 minutes</strong> to open Plenum at its HTTPS address and press{" "}
              <strong>Keep HTTPS</strong> there. If nobody does, Plenum switches both ports back to
              HTTP on its own.
            </p>
            {address === null && (
              <div
                className="badge badge-orange"
                style={{ display: "block", marginTop: ".75rem" }}
                data-testid="https-confirm-no-address"
              >
                The web UI port (8099/tcp) is not published, so there will be no HTTPS address to
                open and press Keep HTTPS, and HTTPS will roll back after 5 minutes. Set a host port
                for 8099/tcp in the add-on&apos;s Network settings first.
              </div>
            )}
            <div className="modal-footer">
              <button className="btn btn-secondary" onClick={() => setConfirmOpen(false)}>
                Cancel
              </button>
              <button
                className="btn btn-primary"
                onClick={() => {
                  setConfirmOpen(false);
                  void submit(true);
                }}
              >
                {enabled ? "Switch to these files" : "Turn on HTTPS"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
