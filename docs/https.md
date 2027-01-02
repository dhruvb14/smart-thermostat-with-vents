# HTTPS on the web UI and MCP ports

Plenum can serve its own ports over HTTPS with a certificate you already have, for example the one Home Assistant's Let's Encrypt add-on writes (Issue #817). Turn it on from **Settings → HTTPS**.

- It switches **both** direct ports together, with the same certificate: the web UI port (`8099`) and the MCP server port (`9099`). The MCP server cannot stay on HTTP while the web UI uses HTTPS.
- The Home Assistant sidebar panel (ingress) is not affected. It keeps working over HTTP either way, so a bad certificate can never lock you out of Plenum on HAOS.
- It is off by default. Upgrading changes nothing until you turn it on.

## Home Assistant OS / Supervised

The Supervisor does not let an add-on mount an arbitrary folder from the host. An add-on can only map a fixed set of Home Assistant folders, so Plenum maps two of them, read-only:

| Folder in Plenum | What it is |
|---|---|
| `/ssl` | Home Assistant's SSL folder. The Let's Encrypt add-on writes `fullchain.pem` and `privkey.pem` here. |
| `/share` | Home Assistant's share folder, for a certificate kept anywhere else. |

This is the same mapping the official Let's Encrypt, Mosquitto and NGINX add-ons use (`map: ssl, share`). The Supervisor bind-mounts the host's SSL folder at `/ssl` (`DockerApp.mounts`, `source=sys_config.path_extern_ssl`); the optional `path` key only moves where it appears inside the container, never which host folder it is. See [App configuration, `map`](https://developers.home-assistant.io/docs/apps/configuration).

The Settings card is prefilled with `/ssl/fullchain.pem` and `/ssl/privkey.pem`, so with the Let's Encrypt add-on (wildcard or not) there is nothing to type. As soon as a path is saved, the card shows the certificate it found there (names and expiry), before HTTPS is turned on, so you can check the mount and path first. For a certificate elsewhere, copy it under `/share` (for example with the Samba or File editor add-on) and enter that path, such as `/share/certs/plenum/fullchain.pem`.

To reach the HTTPS ports, publish them in the Plenum add-on's **Configuration → Network** section: a host port for `8099/tcp` (web UI) and, if you use MCP, `9099/tcp`. The hostname you browse to must be one the certificate covers.

## Docker (HA Core / Container)

Mount the folder holding the certificate into the container read-only and enter the paths **as the container sees them**. Mounting it at `/ssl` keeps the defaults:

```bash
docker run -d \
  --name smart-vent \
  -p 8099:8099 -p 9099:9099 \
  -v /path/to/data:/data \
  -v /etc/letsencrypt/live/example.com:/ssl:ro \
  -e DATA_DIR=/data \
  ...
  ghcr.io/dhruvb14/plenum:latest
```

Certbot's `live/` folder holds symlinks into `archive/`. Mount the parent folder (`/etc/letsencrypt`) instead if the links do not resolve inside the container, and enter `/ssl/live/example.com/fullchain.pem`.

Plenum listens on three ports, and each needs its own number:

| Variable | Default | What it is |
|---|---|---|
| `PORT` | `8099` | Web UI and API. Switches between HTTP and HTTPS. |
| `MCP_PORT` | `9099` | MCP server. Switches with `PORT`. |
| `INGRESS_PORT` | `8098` | Internal, always HTTP: the Home Assistant sidebar on HAOS, and Plenum's own MCP and MQTT calls. Do not publish it. |

Outside an add-on, `INGRESS_PORT` listens on `127.0.0.1` only. Inside a container with `-p` mappings that is the container's own loopback, so nothing else can clash with it. With `--network host` it is the host's loopback, so if another program on the host already uses `8098`, set `-e INGRESS_PORT=` to a free port. If two of the three variables have the same number, or `INGRESS_PORT` is taken, Plenum stops at start-up and the log names the variable to change.

## The 5-minute trial

Turning HTTPS on is a trial, so a certificate that loads but does not work in your browser cannot strand you on a port you cannot open:

1. Plenum checks that the certificate and key load (both files exist, are PEM, and the key matches the certificate). If not, it refuses and changes nothing.
2. It stores a deadline 5 minutes ahead in the database, answers the request, and then switches the web UI and MCP ports to HTTPS. Anything connected to either port over HTTP is disconnected; a request still being answered gets up to 3 seconds to finish first. If the ports cannot be switched (a port that will not bind), Plenum turns HTTPS off, goes back to HTTP and says so on the card.
3. Open Plenum at its HTTPS address (the card links to it), check that it works, and press **Keep HTTPS** there. Keep HTTPS only counts from the HTTPS address itself, because that is what proves HTTPS works; it is not offered on an HTTP page or in the sidebar panel.
4. If nobody presses it before the deadline, Plenum switches both ports back to HTTP on its own and says so on the card and in the event log.

If the web UI port is not published there is no HTTPS address to open, so the confirm dialog warns before the trial starts.

The deadline is stored, not held in memory. If the add-on restarts during a trial, Plenum reads it back at start-up, before any port listens: it rolls back at once (and logs it) if the deadline has passed, and otherwise keeps HTTPS and waits out only the time that is left. A stored deadline that cannot be read counts as passed, so it can only end in HTTP.

Turning HTTPS **off** takes effect at once, with no trial.

## Renewals and broken certificates

- **Renewals.** The Let's Encrypt add-on does not renew on its own: it runs once and stops, and renews only when it is started again within 30 days of expiry, so start it on a schedule (an automation calling `hassio.addon_start`). Plenum checks the two files every 5 minutes. When they change (contents, a replaced file, or a permission fix), it loads the new certificate for new connections, with no restart and no dropped connections. A renewal that does not load (a half-written file, a key that does not match, a file Plenum may not read yet) is logged, the previous certificate stays in use, and it is tried again once the files change.
- **Broken at start-up.** If HTTPS is on but the certificate no longer loads when Plenum starts, it serves HTTP, turns the setting off, shows why on the card and logs it. Turn it on again once the files are fixed.
- The card shows the certificate's names (DNS names and IP addresses) and expiry date, with a warning from 14 days before it expires and a different one once it has expired. Plenum does not refuse an expired certificate, but browsers and MCP clients will.
- Plenum only reads a regular file of at most 1 MiB at either path, so a mistyped path (a folder, a device, a log) is reported as missing or invalid rather than read.

## Related settings

- **Sessions.** Over HTTPS the login cookie is marked `Secure`. See [Authentication](./auth.md).
- **No HSTS.** Plenum does not send `Strict-Transport-Security`, even over HTTPS. A browser applies HSTS to the whole hostname, every port included, so it would then refuse plain HTTP to Home Assistant itself on that name (and the sidebar panel with it), and to Plenum after a rollback or **Turn off HTTPS**, for as long as the header said. If you want HSTS, set it on the reverse proxy or the Home Assistant address that owns the hostname.
- **OIDC.** If you use single sign-on, set `plenum_external_url` to the `https://` address; the card warns while it still starts with `http://`.
- **Reverse proxy.** If a proxy in front of Plenum rewrites `Host`, set `plenum_external_url` to the address you open Plenum at, even without single sign-on, so the live-update WebSocket is not refused. See [Behind a reverse proxy](./auth.md#behind-a-reverse-proxy).
- **MCP clients** attach at `https://<host>:9099/mcp`. See [MCP server](./mcp.md).
- **MCP tokens.** Changing the HTTPS setting through MCP needs a `destructive` token, like restart, because it restarts the MCP server itself.

## How it works

- Ingress moved to its own internal port, `8098` (`ingress_port` in `config.yaml`), which always speaks HTTP and is never published. The Supervisor's ingress proxy only speaks HTTP, so this is what lets `8099` switch. The in-process callers (MCP tool dispatch and the MQTT bridge) use it too. As an add-on it listens on all interfaces, because the Supervisor's proxy connects over the hassio network; that is decided by the `SUPERVISOR_TOKEN` the Supervisor gives every add-on, so a failed lookup of the name `supervisor` at start-up still leaves the sidebar something to connect to (it then asks for a login until Plenum restarts, and the log says so). Outside an add-on it listens on `127.0.0.1` only. Ingress trust is unchanged: a request is trusted only if it comes from the Supervisor's address with its ingress user header, so `8098` is not a way around login.
- The setting lives in `system_settings`: `https_enabled`, `https_certfile`, `https_keyfile`, `https_trial_until` (the stored deadline) and `https_last_error`. The code is `backend/tls.py`; the listeners are `DirectListeners` in `backend/main.py`.
- API: `GET /api/settings/https`, `POST /api/settings/https` (`{"enabled": true, "certfile": …, "keyfile": …}`), and `POST /api/settings/https/confirm` (409 unless the request is over HTTPS and a trial is running).

## Troubleshooting

| The card says | What to check |
|---|---|
| The certificate file does not exist. | The path is the one inside the container. On HAOS it must be under `/ssl` or `/share`; on Docker, under a folder you mounted. |
| The private key file does not exist. | As above, for the key. Let's Encrypt's key file is `privkey.pem`. |
| Plenum cannot read the certificate or key file. | File permissions on the host. |
| The certificate or key is not a valid PEM file, or the key does not match the certificate. | Use the certificate and the key from the same issuance. `fullchain.pem` is best, because browsers then get the intermediate certificate too. |
| HTTPS was turned off because it was not confirmed within 5 minutes. | Nobody pressed Keep HTTPS from the HTTPS address in time. Make sure the host port is published and the hostname matches the certificate, then try again. |
| Plenum could not switch the web UI and MCP ports, so it turned HTTPS off and went back to HTTP. | Something else may hold the port. Check the add-on log for the error; if the web UI port does not answer at all, restart the add-on. The sidebar panel keeps working. |
