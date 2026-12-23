# Backup & restore

All of Plenum's configuration — rooms, vents, schedules, thermostat settings, cycle history, event logs — lives in a single SQLite file (`app.db`) in the add-on's data directory.

## Download a backup

The **Settings** page has a **Download backup** button that serves a consistent snapshot of the database. Behind the scenes it uses SQLite's online-backup API so the file includes any unflushed WAL writes — copying `app.db` directly off the filesystem can miss recent changes.

The downloaded file is named `app.db`. Stash it somewhere safe before any risky config change.

## Restore from a backup

The **Settings** page also has a **Restore** button that accepts an `app.db` file upload. On restore:

1. The file is validated (SQLite magic bytes must match).
2. Any running cycle is aborted, and any [fan run](./fan-circulation.md) ends with the fan put back and its held vents re-opened, so nothing is left holding the thermostat or the vents.
3. The current DB is swapped for the uploaded one (see [How the swap is done](#how-the-swap-is-done)).
4. The database connection is reopened in place and the engines are rebuilt from the uploaded data — the scheduler keeps running, so you don't need to restart the add-on. A fan run left open in the backup is handled like one found after a restart.

### How the swap is done

The live database runs in SQLite's WAL mode, so recent writes sit in `app.db-wal` beside the main file until SQLite folds them in. A restore therefore settles the old database before the uploaded file goes anywhere near it:

1. The engine tick is held off until the restore finishes. Any running cycle is aborted and any fan run is ended, both against the old database.
2. The old connection is checkpointed (`PRAGMA wal_checkpoint(TRUNCATE)`) and closed.
3. Any `app.db-wal` / `app.db-shm` left beside `app.db` is deleted.
4. The uploaded file, which was written to a temporary file in the same folder as `app.db`, is renamed over `app.db` in one step, and a new connection is opened.

If the rename fails, the old database is reopened and the restore reports an error, so the add-on keeps running on the data it had.

Versions before this fix swapped the file first and closed the connection afterwards. The old database's `app.db-wal` then survived the swap, and SQLite replayed it onto the restored file: on a busy system the restored database came out as a mix of the two and failed with `database disk image is malformed` ([#781](https://github.com/dhruvb14/smart-thermostat-with-vents/issues/781)). If a restore on an older version left you with that error, restore the same backup again on this version.

Nothing else may hold `app.db` open during a restore. In the add-on nothing does; if you run the stdio MCP server (`python -m backend.mcp_server`) against the same data directory, stop it first.

## Access control

Both endpoints sit behind the same trust model as the rest of the API: over
[HA ingress](./auth.md) they're always reachable; on the direct port (8099)
they need a logged-in session once **`require_auth`** is on (the default).
MCP clients need a **destructive**-scoped token — `/api/backup` (it streams
the whole DB) and `/api/restore` sit in the highest scope tier alongside
`/api/restart` and token management itself. See
[Authentication & the trust model](./auth.md) for the full scope matrix.

## Finding the data directory

The database location depends on how Plenum is installed.

**HA OS / Supervised**

The on-disk path is not `/addon_configs` (that Samba share holds add-on *configuration* files). The data lives under the Supervisor's data tree. To find the exact path, run from the HAOS SSH terminal:

```bash
docker inspect $(docker ps -q --filter name=plenum) --format '{{ json .Mounts }}' | python3 -m json.tool
```

Look for the entry where `"Destination": "/data"` — the `"Source"` field is the host path, typically:

```
/mnt/data/supervisor/addons/data/<repo_id>_plenum/
```

Confirm the database is there:

```bash
ls -lh /mnt/data/supervisor/addons/data/<repo_id>_plenum/
```

**Docker**

The database is at whatever host path you bound to `/data` with `-v /path/to/data:/data`. If you did not specify a `-v` mount, the file exists only inside the ephemeral container layer and is lost on restart.

---

## Upgrading from ≤0.6.x

Older installs stored the database as `flair.db`. On first boot after upgrade, Plenum automatically renames `flair.db` → `app.db` (along with any `-wal` / `-shm` sidecars) before opening any connection. The rename is idempotent — re-running startup after migration is a no-op.

No manual steps are needed. See [CHANGELOG](../smart_vent/CHANGELOG.md) for the full entry.
