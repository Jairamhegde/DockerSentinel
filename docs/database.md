# Database schema

DockerSentinel keeps everything in one embedded **SQLite** file. There is no database server to install or run.

| | |
|---|---|
| File | `~/.docker-sentinel/sentinel.db`, on Windows `%LOCALAPPDATA%\\DockerSentinel\\sentinel.db` (change with `SENTINEL_DB`) |
| Settings file | `config.json` in the same folder: the webhook address, desktop on/off, alert kinds and limits saved from the interface (owner-readable only, **not** in the database) |
| Code | `sentinel/storage/store.py` (schema, migrations, prune, truncate, backup) |
| Schema version | stored in `PRAGMA user_version` (see sentinel db check) |
| Retention | forever by default; removed only by `sentinel db prune` / `truncate`, or if `SENTINEL_RETENTION_DAYS` is set |

## Machine identity

Diagnoses, snapshots, actions and events carry a host_id. Existing records use
`local`. Registered machines use the UUID from the hosts table. Removing a
registration preserves its records. Registering the same name again creates a
new identity. Ticket deduplication and snapshot selection use the host ID.

## Overview

Two groups of tables, with **no foreign keys** between them (see [Design decisions](#design-decisions)):

```
 Monitoring data                              Other
 ───────────────                              ─────
 diagnoses   one row per failure (ticket)     outbox        alerts for the webhook
 snapshots   one row per container run        corrections   start commands that were fixed
                                              image_suggestions  nearby images for a name that cannot be pulled
 actions     what recovery did (history)
 events      rolling activity log
```

How the monitoring tables work together when a container fails:

```
 container starts ─► snapshots: new row, status = candidate
 runs ≥ 30 s OK   ─► snapshots: status = good     (this is the rollback target)
 crashes early    ─► snapshots: status = bad
 container fails  ─► diagnoses: new ticket
                     compare its settings with  snapshots (latest "good" of the same app_key)
                     ─► "what changed since it last worked?"
```

## Tables

### `diagnoses` — one row per failure (a "ticket")

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK AUTOINCREMENT | The ticket number shown to the user (#1, #2, …). |
| `detected_at` | TEXT NOT NULL | When Sentinel noticed it, ISO 8601 local time. Used by `prune`. |
| `container_id` | TEXT NOT NULL | Docker container ID. |
| `container_name` | TEXT NOT NULL | Name at the time of failure. |
| `image` | TEXT NOT NULL | Image the container was running. |
| `trigger` | TEXT NOT NULL | What fired it: `crashed`, `unhealthy`, `restart loop`, … |
| `exit_code` | INTEGER NOT NULL | Container exit code. |
| `oom_killed` | INTEGER NOT NULL | 0/1: killed for running out of memory. |
| `error` | TEXT NOT NULL | Docker's error text, if any. |
| `finished_at` | TEXT NOT NULL | When the container stopped (from Docker). |
| `findings` | TEXT NOT NULL | **JSON** list of `{"cause", "fix", "command"}` produced by the rules. |
| `logs` | TEXT NOT NULL | Last log lines captured at failure time. |

- **Unique:** `(container_id, finished_at, trigger)`. The same failure seen twice (event + periodic scan) is stored once; `save_diagnosis` looks for an existing ticket first, so numbers stay continuous.
- **Index:** `idx_diagnoses_detected (detected_at)` for `history` and pruning.

### `snapshots` — one row per container run

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK AUTOINCREMENT | |
| `app_key` | TEXT NOT NULL | Stable name for "the same app" across runs (see below). |
| `container_id` | TEXT NOT NULL **UNIQUE** | One snapshot per container run. |
| `taken_at` | TEXT NOT NULL | When the container started (or was last restarted as a candidate). |
| `status` | TEXT NOT NULL | `candidate` → `good` or `bad`. |
| `data` | TEXT NOT NULL | **JSON** object of flattened container settings. |

**`app_key`** is built by `changes.app_key()`, first match wins:
1. `compose:<project>/<service>`, for Docker Compose services
2. `name:<container name>`, when the user chose the name
3. `image:<image without tag>`, when Docker made up a random name (it would change every run)

**`status` lifecycle** (`monitoring/tracker.py`):

| Event | Result |
|---|---|
| Container starts | new row, `candidate` (a restart of a non-good run resets it to a fresh candidate) |
| Runs `SENTINEL_STABLE_SECONDS` (default 30 s) and is healthy | `good` + the image is tagged so rollback can use it |
| Exits with 0 / 143 | `good` (finished normally or was stopped by the user) |
| Crashes before the window | `bad` |

A `good` snapshot stays `good` (a later restart does not undo that it worked), and a `candidate` is the only status that can change.

**`data`** holds flat `key → value` pairs from `docker inspect`, e.g.:

```json
{
  "image.name": "demo-app:latest",
  "image.id": "sha256:3f1c…",
  "command": "sh /app.sh",
  "restart": "no",
  "env.DEBUG": "hash:9b74c9897bac",
  "port.80/tcp": "8080",
  "mount./data": "volume app-data",
  "build: COPY config.txt /app/": "a1b2c3d4e5f6"
}
```

Keys starting with `_` (`_argv.command`, `_argv.entrypoint`) keep the exact start command so it can be put back; they are not compared.

Values that change on every run (container ID, IP, hostname, creation time) are left out. **Environment values are stored only as a SHA-256 fingerprint (`hash:…`), never in clear text**, because they may be passwords. Two runs differ in `env.X` only if the value really changed.

- **Index:** `idx_snapshots_app (app_key, status, taken_at)` for "latest good snapshot of this app", looked up on every failure.

### `actions` — recovery history

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK AUTOINCREMENT | |
| `at` | TEXT NOT NULL | When it happened (ISO 8601). Used by `prune`. |
| `container` | TEXT NOT NULL | Container name. |
| `action` | TEXT NOT NULL | `restart`, `raise_memory`, `rollback`, `retry_pull`, `fix_command`, or `incident` for an outcome that is not a playbook. |
| `attempt` | INTEGER NOT NULL DEFAULT 0 | 1, 2, 3 … within the incident (0 when not applicable). |
| `result` | TEXT NOT NULL | `ok`, `failed`, `recovered`, `gave_up`, or `suggested` (monitor-only mode: nothing was changed). |
| `detail` | TEXT NOT NULL DEFAULT '' | A short sentence, at most 1000 characters. |

Written by `RecoveryManager` (`recovery/engine.py`); shown on the interface's *Recovery history* page. **Index:** `idx_actions_at (at)`.

### `events` — activity log

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK AUTOINCREMENT | The interface asks for "lines after id N" to fetch only new ones. |
| `at` | TEXT NOT NULL | |
| `level` | TEXT NOT NULL | `info`, `warning`, `error`, `ticket` or `alert`. |
| `source` | TEXT NOT NULL | Which part wrote it: `watcher`, `docker`, `recovery`, `notify`, `api` … |
| `message` | TEXT NOT NULL | One line, at most 2000 characters. |

This is the one **rolling** table: only the newest `MAX_EVENTS` (20 000) lines are kept, so a noisy container can never fill the disk. Tickets, snapshots and actions are never capped. Written by the `Watcher` (`watcher.py`).

### `corrections` — start commands Sentinel fixed

One row per container: the wrong and the corrected command, why, whether it was applied, the kept container and the source folder chosen for it.

### `image_suggestions` — nearby images for a name that cannot be pulled

One row per container: the wrong image name, the (at most two) real images Sentinel found with their name and tag scores, official flag, stars and sandbox test result (JSON, never environment values), the status (`pending` or `applied`), the image the owner chose and the source folder.

### `outbox` — webhook queue

| Column | Type | Notes |
|---|---|---|
| `event_id` | TEXT NOT NULL **UNIQUE** | Sent as `id`, so a receiver can ignore a repeat. |
| `payload` | TEXT NOT NULL | **JSON** message, password-like values hidden. The webhook address is never stored. |
| `status` | TEXT NOT NULL | `pending`, `sent` or `failed`. |
| `attempts`, `next_try`, `error` | | Retry state. |

Only the newest 500 finished messages are kept.

## Design decisions

- **SQLite, not a server.** Sentinel is a local developer tool: one file, zero processes, almost no memory. WAL mode lets the watcher, interface and recovery workers write at the same time.
- **No foreign keys.** `diagnoses` and `snapshots` are linked only by meaning (`container_id`, `app_key`). Containers are removed all the time (`--rm`), so a snapshot must outlive its container, and old tickets must survive pruning of snapshots.
- **JSON in TEXT columns** (`findings`, `data`, `payload`). These are only ever read and written whole, never queried by field, so a normalized child table would add joins without any benefit. The settings comparison is done in Python (`diagnosis/changes.py`).
- **Timestamps are ISO 8601 text.** They sort correctly as plain strings, which is what `ORDER BY` and the retention cutoff rely on.
- **Dedupe in the database.** The `UNIQUE` constraints (`diagnoses`, `snapshots.container_id`, `outbox.event_id`) enforce what the code assumes, even with concurrent writers.
- **Secrets.** Raw environment values never reach the database (fingerprints only). Logs are stored, so the file is created readable by its owner only (`chmod 600`), and so are backups.

## Versioning (migrations)

`MIGRATIONS` in `store.py` is an ordered list of SQL statement lists. The number applied is kept in `PRAGMA user_version`.

| Version | Change |
|---|---|
| 1 | All tables above. |
| 2 | Indexes `idx_snapshots_app` and `idx_diagnoses_detected`. |
| 3 | Tables `actions` and `events` (recovery history and activity log) for the graphical interface. |
| 4 | Table `corrections`. |
| 5 | Table `outbox` (webhook queue). |
| 6 | Tables of the removed alert channels (`users`, `subscribers`, `settings`) dropped. |

On every connection Sentinel applies any missing migrations, each in its own transaction (a failure rolls back and leaves the last complete version). Before upgrading a database that already has data it saves `<file>.before-v<N>`. **Never edit a released migration: add a new entry at the end.**

## Housekeeping

```bash
sentinel db check              # path, size, schema version, journal mode, integrity, row counts
sentinel db backup [file]      # consistent copy, safe while 'watch' runs
sentinel db prune --days N     # delete older data; the newest good snapshot of each app is always kept
sentinel db truncate --all     # clear tickets + snapshots (asks first, saves a backup)
```

`prune` never removes the newest `good` snapshot of an app, however old, because a rollback needs it. Clearing tickets also clears `actions`, `events`, `corrections` and `outbox`, which belong to them. `prune --days N` also removes `actions`, `events` and `corrections` older than N days.
