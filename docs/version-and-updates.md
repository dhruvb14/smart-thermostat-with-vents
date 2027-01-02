# Version and update check

Plenum reports which version is running, and can tell you when a newer one is
published for your add-on (Issue #828).

## Where the version comes from

The add-on image carries its `config.yaml` at `/app/config.yaml`; the backend
reads its `version:` line once at startup. The beta build rewrites that line to
the beta version before building, so the same file is right for **Plenum** and
**Plenum (Beta)**. A local checkout with no `config.yaml` beside `backend/`
reports `dev`; the E2E stack's image reports `CI`.

## Where you can see it

| Where | What |
|---|---|
| Web UI footer | The version baked into the frontend bundle (unchanged). |
| Settings → **Version** | The running backend's version, its channel, what the last update check found, and **Check now**. |
| `GET /api/system/status` | `version` field. Needs a login on the direct port, like every other `/api/` route. |
| MCP | The `initialize` handshake's `serverInfo.version`, and the `get_system_status` tool. |

`GET /api/healthz` stays `{"ok": true}`. It needs no login, so it does not reveal
the version.

## Update check

`GET /api/system/update-check` compares the running version with the newest one
published for its channel, by reading the `version:` line of the channel's
`config.yaml` on GitHub:

| Running version | Compared with |
|---|---|
| A release, e.g. `0.45.0` | `smart_vent/config.yaml` on `main` (changes only when a release merges) |
| A beta, e.g. `0.45.0-beta.16` | `smart_vent_beta/config.yaml` on `main` (bumped on every merge) |
| `dev` or `CI` | Nothing. The answer is `status: "not_applicable"`. |

```json
{
  "current_version": "0.45.0",
  "channel": "stable",
  "latest_version": "0.46.0",
  "update_available": true,
  "checked_at": "2027-01-02T03:00:00+00:00",
  "status": "ok",
  "dismissed_version": null,
  "dismissed": false
}
```

- **Only when asked.** Plenum never polls GitHub on a timer. The web UI asks once
  when it loads, and the Settings page asks when it opens. MCP and HA
  automations can call the endpoint too.
- **Cached.** A successful answer is kept in memory for 6 hours, and a failed one
  for 15 minutes. `?refresh=true` (the **Check now** button) skips the cache.
- **No internet.** When GitHub can't be reached, the response says
  `status: "unavailable"` with no further detail, the reason goes to the add-on
  log, and the UI shows no banner. Nothing else in Plenum depends on the check.
- **Comparison.** `MAJOR.MINOR.PATCH` is compared numerically, then the beta
  counter; a release sorts after its own betas. `update_available` is true only
  when GitHub's version is strictly newer.
- **Beta timing.** The beta `config.yaml` is bumped when a PR merges, a few
  minutes before its image finishes building, so the banner can appear slightly
  before Home Assistant offers the update.

## The banner

When an update is available, a banner at the top of every page names the new
version and the running one. **Dismiss** calls
`POST /api/system/update-check/dismiss` with `{"version": "0.46.0"}`, which
stores the version in the `update_dismissed_version` system setting. The
dismissal is kept on the backend, so it applies on every browser and device, and
it lasts until a version newer than the dismissed one is published. The Settings
Version card still shows the update after a dismissal.
