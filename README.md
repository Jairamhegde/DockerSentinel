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
```

| Command | Purpose |
|---|---|
| `sentinel users add +91... --name N [--admin]` / `list` / `remove <phone>` | Manage who may receive Telegram alerts |
| `sentinel notify-test` | Check the Telegram setup and send a test message |
| `sentinel web` | Local sign-up page (http://localhost:8080) |

Tickets are stored in `~/.docker-sentinel/sentinel.db`.

### Telegram alerts (optional)

1. Create a bot with **@BotFather** and `export SENTINEL_TELEGRAM_TOKEN="123456:ABC..."`.
2. Allow numbers: `sentinel users add +91 98765 43210 --name Jairam --admin`.
3. Run `sentinel watch`. Each user opens the printed bot link, presses **Start**, shares their phone number, then uses `/alerts`, `/containers`, `/mute 2h`.

Without a token, alerts are printed in the terminal only.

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
                              recovery.py    picks one fix from the root cause
                                   │
                            automation.py ──► Ansible playbooks (restart / raise_memory / rollback)
                                   │
                              notifier.py ──► Telegram        (bot.py, users.py, memory.py)
```

```
sentinel/
  cli.py  envfile.py      the `sentinel` command, .env settings
  monitoring/             collector, tracker, memory
  diagnosis/              rules, changes
  recovery/               engine, automation, playbooks/
  notifications/          notifier, mailer, webhook, bot
  accounts/               users, subscribers
  storage/                store (SQLite)
  interface/              ticket, web, demo
```

Sentinel is a normal Docker client: it doesn't sit between you and Docker, so Docker keeps working if Sentinel stops. Env var **values are never stored**, only SHA-256 fingerprints.

More detail (algorithm, recovery table, alerts, live tests): [docs/DETAILS.md](docs/DETAILS.md) · demo walkthrough: [docs/DEMO.md](docs/DEMO.md).

## Development

```bash
pip install -r requirements-dev.txt && pip install -e .
python -m pytest
```

## License

[MIT](LICENSE)
