# DockerSentinel

[![unit test](https://github.com/Jairamhegde/DockerSentinel/actions/workflows/tests.yml/badge.svg)](https://github.com/Jairamhegde/DockerSentinel/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A lightweight tool that runs on your own machine and watches your Docker containers. When one fails, it tells you **what went wrong** and **what changed since it last worked**, recovers it with **Ansible**, and alerts you on **Telegram**.

> **Status: alpha.** Tested on Linux (Fedora). By default `sentinel watch` **changes containers** to recover them; use `--no-recover` to only diagnose and notify.

## What it does

Docker only says `Exited (1) 3 seconds ago`. Sentinel answers the real question:

```
╭─ #5  CRASHED ─────────────────────────────────────────────── 02:03:50 ─╮
│ demo-app  ·  exit 1                                                    │
│ ✖ PROBLEM   It worked at 02:03. Since then 1 setting changed:          │
│               • Dockerfile step REMOVED:  COPY config.txt .            │
│ ✔ SOLUTION  Add 'COPY config.txt .' back to your Dockerfile, rebuild.  │
│ LAST LOGS   Error: config.txt not found                                │
╰────────────────────────────────────────────────────────────────────────╯
```

1. **Detects** failures: crashes, out-of-memory kills, failed starts, unhealthy checks, crash loops, memory leaks.
2. **Diagnoses** them: explains how it failed and ranks what changed (env vars, ports, mounts, command, Dockerfile steps) since the last good run.
3. **Recovers** (Ansible): restart, raise the memory limit, or roll back to the last good image. Cases that need a human are only reported.
4. **Notifies** registered users on Telegram; each user picks alert types and containers, and can mute.

## Install

**Requirements:** Python 3.9+, Docker running, and your user in the `docker` group (Linux: `sudo usermod -aG docker $USER`, then log in again). For automatic recovery also install Ansible and its Docker collection:

```bash
sudo apt install ansible            # or: sudo dnf install ansible
ansible-galaxy collection install community.docker
```

**Install Sentinel:**

```bash
pipx install docker-sentinel        # or: pip install docker-sentinel
```

**From source:**

```bash
git clone https://github.com/Jairamhegde/DockerSentinel.git && cd DockerSentinel
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
```

## Usage

```bash
sentinel demo                  # 10-second demo with a fake app, no setup needed
sentinel watch                 # watch, diagnose, recover, notify (main mode)
sentinel watch --no-recover    # diagnose and notify only; never touches containers
sentinel check                 # check all containers once
sentinel history -n 10         # last 10 saved tickets
sentinel gui                   # graphical interface in your browser (no terminal commands needed afterwards)
```

### Graphical interface

`sentinel gui` starts a small local web page and opens it in your browser (it prints a private link; only your computer can reach it). From there you can start or stop monitoring (monitor-only or automatic recovery), see containers, problems with their fix, the recovery history and the activity log, manage Telegram users, change settings (alert tokens, limits) and back up or clean the database. Monitoring keeps running while the page is closed, as long as the `sentinel gui` window is open. More: [docs/GUI.md](docs/GUI.md).

| Command | Purpose |
|---|---|
| `sentinel users add +91... --name N [--admin]` / `list` / `remove <phone>` | Manage who may receive Telegram alerts |
| `sentinel notify-test` | Check the Telegram setup and send a test message |
| `sentinel web` | Local sign-up page (http://localhost:8080) |
| `sentinel gui [--start] [--no-recover] [--port N] [--no-browser]` | The graphical interface |
| `sentinel try-image IMAGE --container NAME [--replace]` | Test a new image next to the running container before using it ([details](sentinel/WHAT_IT_HANDLES.md)) |
| `sentinel db check` / `backup` / `prune --days N` / `truncate --all` | Look after the database ([docs/database.md](docs/database.md)) |

Tickets are stored in `~/.docker-sentinel/sentinel.db` (Windows: `%LOCALAPPDATA%\\DockerSentinel`) and kept until you remove them.

### Telegram alerts (optional)

1. Create a bot with **@BotFather** and `export SENTINEL_TELEGRAM_TOKEN="123456:ABC..."`.
2. Allow numbers: `sentinel users add +91 98765 43210 --name Jairam --admin`.
3. Run `sentinel watch`. Each user opens the printed bot link, presses **Start**, shares their phone number, then uses `/alerts`, `/containers`, `/mute 2h`.

Without a token, alerts are printed in the terminal only.

**What it handles:** which failures it fixes by itself and which it only reports: [sentinel/WHAT_IT_HANDLES.md](sentinel/WHAT_IT_HANDLES.md).

## Tech stack

Python 3.9+ (standard library plus the `docker` SDK) · Docker Engine API · Ansible (`community.docker`) · SQLite · Telegram Bot API · pytest and GitHub Actions for tests and releases.

## Architecture

```
 Docker events + 5 s scan ──► collector.py   gathers evidence (inspect, logs, image history)
                                   │
                              tracker.py     snapshots each run: "good" or "bad"
                                   │
                    rules.py + changes.py    HOW it failed + WHAT changed vs last good run
                                   │
                    store.py (SQLite) + ticket.py     saves and prints the ticket
                                   │
                              engine.py      picks one fix from the root cause
                                   │
                            automation.py ──► Ansible playbooks (restart / raise_memory / rollback)
                                   │
                              notifier.py ──► Telegram        (bot.py, users.py, memory.py)
```

```
sentinel/
  cli.py  envfile.py      the `sentinel` command, .env settings
  watcher.py  config.py   the start/stop-able monitoring engine, settings saved from the interface
  monitoring/             collector, tracker, memory
  diagnosis/              rules, changes
  recovery/               engine, automation, playbooks/
  notifications/          notifier, mailer, webhook, bot
  accounts/               users, subscribers
  storage/                store (SQLite)
  interface/              ticket, web, demo, api (+ static/: the built interface)
frontend/                 source of the interface (React + Vite); see frontend/README.md
```

Sentinel is a normal Docker client: it doesn't sit between you and Docker, so Docker keeps working if Sentinel stops. Env var **values are never stored**, only SHA-256 fingerprints.

More detail (algorithm, recovery table, alerts, live tests): [docs/DETAILS.md](docs/DETAILS.md) · demo walkthrough: [docs/DEMO.md](docs/DEMO.md) · database schema: [docs/database.md](docs/database.md).

## Development

```bash
pip install -r requirements-dev.txt && pip install -e .
python -m pytest
cd frontend && npm install && npm test && npm run build   # only when changing the interface
```

## License

[MIT](LICENSE)
