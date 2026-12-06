# Database schema

DockerSentinel keeps everything in one embedded **SQLite** file. There is no database server to install or run.

| | |
|---|---|
| File | `~/.docker-sentinel/sentinel.db`, on Windows `%LOCALAPPDATA%\\DockerSentinel\\sentinel.db` (change with `SENTINEL_DB`) |
| Settings file | `config.json` in the same folder: alert tokens and limits saved from the interface (owner-readable only, **not** in the database) |
| Code | `sentinel/storage/store.py` (schema, migrations, prune, truncate, backup) |
| Schema version | stored in `PRAGMA user_version` (currently **3**) |
| Retention | forever by default; removed only by `sentinel db prune` / `truncate`, or if `SENTINEL_RETENTION_DAYS` is set |

## Overview

Three groups of tables, with **no foreign keys** between them (see [Design decisions](#design-decisions)):

```
 Monitoring data                              Alert recipients
 ───────────────                              ────────────────
 diagnoses   one row per failure (ticket)     users         Telegram users (admin-approved phones)
 snapshots   one row per container run        subscribers   people who signed up on the web page
 actions     what recovery did (history)      settings      small key/value store (bot state)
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

Values that change on every run (container ID, IP, hostname, creation time) are left out. **Environment values are stored only as a SHA-256 fingerprint (`hash:…`), never in clear text**, because they may be passwords. Two runs differ in `env.X` only if the value really changed.

- **Index:** `idx_snapshots_app (app_key, status, taken_at)` for "latest good snapshot of this app", looked up on every failure.

### `actions` — recovery history

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK AUTOINCREMENT | |
| `at` | TEXT NOT NULL | When it happened (ISO 8601). Used by `prune`. |
| `container` | TEXT NOT NULL | Container name. |
| `action` | TEXT NOT NULL | `restart`, `raise_memory`, `rollback`, `retry_pull`, or `incident` for an outcome that is not a playbook. |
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
| `source` | TEXT NOT NULL | Which part wrote it: `watcher`, `docker`, `recovery`, `notify`, `bot`, `api` … |
| `message` | TEXT NOT NULL | One line, at most 2000 characters. |

This is the one **rolling** table: only the newest `MAX_EVENTS` (20 000) lines are kept, so a noisy container can never fill the disk. Tickets, snapshots and actions are never capped. Written by the `Watcher` (`watcher.py`).

### `users` — Telegram alert recipients

| Column | Type | Notes |
|---|---|---|
| `phone` | TEXT PK | Normalized with country code, e.g. `+919876543210`. Added by an admin first. |
| `name` | TEXT NOT NULL | |
| `role` | TEXT NOT NULL | `admin` or `member`. |
| `status` | TEXT NOT NULL | `invited` (number allowed, not registered) → `active` → `stopped` (sent /stop or blocked the bot). |
| `chat_id` | INTEGER UNIQUE | Telegram chat, set when the person shares their number with the bot. |
| `telegram_name` | TEXT NOT NULL DEFAULT '' | |
| `alert_types` | TEXT NOT NULL | **JSON** list of the alert kinds they want (`failed`, `failed_again`, `recovered`, `cannot_recover`, `memory_leak`). |
| `containers` | TEXT | **JSON** list of container names, or NULL for all containers. |
| `muted_until` | TEXT | No messages before this time. |
| `added_at` | TEXT NOT NULL | |
| `registered_at` | TEXT | |

Unknown phone numbers are refused, so strangers who find the bot get nothing.

### `subscribers` — web sign-up

| Column | Type | Notes |
|---|---|---|
| `id` | INTEGER PK AUTOINCREMENT | |
| `name` | TEXT NOT NULL | |
| `email` | TEXT NOT NULL **UNIQUE** | Stored lower-case; signing up again updates the same row. |
| `want_telegram` | INTEGER NOT NULL | 0/1. |
| `token` | TEXT NOT NULL **UNIQUE** | `sub_…` random code the person sends to the bot to link their Telegram. |
| `chat_id` | INTEGER UNIQUE | Set once linked. |
| `active` | INTEGER NOT NULL DEFAULT 1 | 0 after unsubscribing / `/stop`. |
| `created_at` | TEXT NOT NULL | |

### `settings` — key/value store

| Column | Type | Notes |
|---|---|---|
| `key` | TEXT PK | |
| `value` | TEXT NOT NULL | |

Currently holds `telegram_offset` (the last Telegram update the bot processed, so messages are not handled twice after a restart).

## Design decisions

- **SQLite, not a server.** Sentinel is a local developer tool: one file, zero processes, almost no memory. WAL mode lets the watcher, web page, bot and recovery workers write at the same time.
- **No foreign keys.** `diagnoses` and `snapshots` are linked only by meaning (`container_id`, `app_key`). Containers are removed all the time (`--rm`), so a snapshot must outlive its container, and old tickets must survive pruning of snapshots.
- **JSON in TEXT columns** (`findings`, `data`, `alert_types`, `containers`). These are only ever read and written whole, never queried by field, so a normalized child table would add joins without any benefit. The settings comparison is done in Python (`diagnosis/changes.py`).
- **Timestamps are ISO 8601 text.** They sort correctly as plain strings, which is what `ORDER BY` and the retention cutoff rely on.
- **Dedupe in the database.** The `UNIQUE` constraints (`diagnoses`, `snapshots.container_id`, `subscribers.email/token`, `users.chat_id`) enforce what the code assumes, even with concurrent writers.
- **Secrets.** Raw environment values never reach the database (fingerprints only). Subscriber tokens are stored, so the file is created readable by its owner only (`chmod 600`), and so are backups.

## Versioning (migrations)

`MIGRATIONS` in `store.py` is an ordered list of SQL statement lists. The number applied is kept in `PRAGMA user_version`.

| Version | Change |
|---|---|
| 1 | All tables above. |
| 2 | Indexes `idx_snapshots_app` and `idx_diagnoses_detected`. |
| 3 | Tables `actions` and `events` (recovery history and activity log) for the graphical interface. |

On every connection Sentinel applies any missing migrations, each in its own transaction (a failure rolls back and leaves the last complete version). Before upgrading a database that already has data it saves `<file>.before-v<N>`. **Never edit a released migration: add a new entry at the end.**

## Housekeeping

```bash
sentinel db check              # path, size, schema version, journal mode, integrity, row counts
sentinel db backup [file]      # consistent copy, safe while 'watch' runs
sentinel db prune --days N     # delete older data; the newest good snapshot of each app is always kept
sentinel db truncate --all     # clear tickets + snapshots (asks first, saves a backup)
```

`prune` never removes the newest `good` snapshot of an app, however old, because a rollback needs it. `truncate` leaves `users`, `subscribers` and `settings` alone unless `--everything` is given. Clearing tickets also clears `actions` and `events`, which belong to them. `prune --days N` also removes `actions` and `events` older than N days.
