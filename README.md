# DockerSentinel

[![unit test](https://github.com/Jairamhegde/DockerSentinel/actions/workflows/tests.yml/badge.svg)](https://github.com/Jairamhegde/DockerSentinel/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A lightweight tool that runs on your own machine and watches your Docker containers. When one fails, it tells you **what went wrong** and **what changed since it last worked**, recovers it with **Ansible**, and alerts you with a **desktop pop-up** and, if you want, a **webhook**.

> **Status: alpha.** Tested on Linux (Fedora). By default `sentinel watch` **changes containers** to recover them; use `--no-recover` to only diagnose and notify.

## Quick start

You need Python 3.9+, and Docker running with your user in the `docker` group (Linux: `sudo usermod -aG docker $USER`, then log in again).

```bash
pipx install docker-sentinel      # or: pip install docker-sentinel
sentinel gui                      # opens the interface in your browser
```

1. Run `sentinel gui` and keep that terminal open. It opens your browser with a private link (only your computer can reach it). Always use that link: the plain address does not work.
2. On the **Home** page choose **Monitor only** (diagnose and alert, never change a container) or **Monitor + recover** (also fixes safe failures), and click **Start**.
3. Click any container to see what went wrong, what changed since it last worked, and the recovery report.
4. To catch a wrong image name before you build (`FROM pyhon:3`), use **Source fixes → Check my image names**, or `sentinel build` / `sentinel check-source` in the terminal. Sentinel finds the nearest real images, tests them in a sandbox and lets you choose.
5. If Sentinel fixed a broken start command, **Source fixes** shows the line in your Dockerfile to change, and can change and rebuild it for you.
6. Before deploying a new image, open **Pre-deploy check** and test it.

No `.env` file and no virtual environment are needed for this. Monitoring stops when you close the `sentinel gui` terminal.

**Just want to see it work?** Run `sentinel demo`. It uses a fake app and takes about 10 seconds.

**Alerts:** desktop pop-ups work on Linux with no setup. To also send alerts to Slack, Discord or your own service, paste a webhook address in **Settings**.

**Want automatic recovery?** Also install Ansible: `sudo apt install ansible` (or `sudo dnf install ansible`), then `ansible-galaxy collection install community.docker`.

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
3. **Recovers** (Ansible): restart, raise the memory limit, pull the image again, roll back to the last good image, or put back a start command that worked before (tested on a copy first; a spelling guess is only reported). A wrong image name or tag in your Dockerfile gets suggestions you choose from (`sentinel build`). Other cases that need a human are only reported.
4. **Notifies** you: a desktop pop-up (Linux) and an optional webhook, queued so nothing is lost in a restart.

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
sentinel watch --host office --host lab  # independent SSH event streams, monitor only
sentinel watch --no-recover    # diagnose and notify only; never touches containers
sentinel check                 # check all containers once
sentinel history -n 10         # last 10 local tickets
sentinel history --host office-server  # saved tickets for a registered machine
sentinel gui                   # graphical interface in your browser (no terminal commands needed afterwards)
```

### SSH monitoring

Register a machine once. Use a verified SSH host key, a key available to your
SSH agent and an account with access to the remote Docker socket. The watcher
forwards a private Unix socket over SSH. Remote monitoring diagnoses Docker
events and saves tickets. In `python -m sentinel gui`, choose a registered
machine on Home. Select **Monitor only** to collect tickets or **Monitor +
auto-restart** to allow one restart per eligible crashed container during
that session. **Restart** starts a selected exited container after confirmation.
Check the outcome in Recovery reports and select the same machine in Event log.
See [remote recovery](docs/GUI.md#remote-recovery) for the demo and limits.

From the project folder with the virtual environment active, run:

```bash
python -m sentinel host add ubuntu-laptop 127.0.0.1 --user "$USER"
python -m sentinel host test ubuntu-laptop
python -m sentinel host add offline-demo 127.0.0.1 --port 22222 --user "$USER"
python -m sentinel watch --host ubuntu-laptop --host offline-demo
```

Skip existing registrations listed by `python -m sentinel host list`. For this
single-laptop demo, port 22222 should be unused. Stop other watchers of the
same Docker Engine. Wait for the laptop to connect and the second destination
to report unreachable. In another terminal run:

```bash
docker run --rm --name office-demo alpine:3.21 sh -c 'sleep 5; echo "Demo failure"; exit 1'
```

The deliberate exit should produce an `ubuntu-laptop` ticket while the other
watcher retries. Docker may remove the container before logs are available.
Omit `--rm` to retain it for inspection. After the ticket appears, press Ctrl+C
in the watcher terminal and compare the histories there:

```bash
python -m sentinel history --host ubuntu-laptop
python -m sentinel history --host offline-demo
python -m sentinel history --host local
```

Only the laptop history should gain a ticket. Both addresses point to this
computer. This demonstrates outage isolation with one working Docker Engine.

#### Reconnect demo on Ubuntu

Use the existing `offline-demo` registration on port 22222. Watch it alone
for this test because the SSH forward below reaches the same Docker Engine
as `ubuntu-laptop`. In terminal 1 start the watcher and wait for the outage:

```bash
python -m sentinel watch --host offline-demo
```

In terminal 2 forward a loopback-only port to your existing SSH server.
Leave this command running. A successful forward normally stays quiet.

```bash
ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:22222:127.0.0.1:22 "$USER@127.0.0.1"
```

In terminal 3 verify the host key for the new port against the laptop's
fingerprint before accepting it. Then trigger a failure after terminal 1
prints the back-online and watching messages. Retries start at 30 seconds
and double to a maximum of five minutes.

```bash
sudo ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
ssh -p 22222 "$USER@127.0.0.1" 'echo connected'
docker run --rm --name reconnect-demo alpine:3.21 sh -c 'sleep 5; exit 1'
python -m sentinel history --host offline-demo
```

After the ticket appears, press Ctrl+C in terminal 2. Expect a new outage
warning in terminal 1. Stop the watcher there with Ctrl+C. The temporary
forward ends with terminal 2's SSH command.

#### Verify two independent Docker Engines

Use a second Linux VM or server with SSH socket forwarding, Docker access and
a verified host key. Register it as `lab` using the SSH monitoring instructions.
Stop other Sentinel watchers during this check. Run `docker pull alpine:3.21`
on each machine first. From the checkout with the virtual environment active:

```bash
python -m sentinel host test lab
python -m demos.two_engines ubuntu-laptop lab
python -m demos.recovery ubuntu-laptop lab  # restart on lab and verify isolation
```

The demo checks both Engine IDs before creating containers. The laptop and
its port 22222 forward share an ID, so that pair will be rejected. Once both
watchers subscribe, the demo runs a disposable container with the same random
name on each engine. The first exits with code 1 and the second with code 2.
A pass requires two tickets with the correct machine IDs and exit codes.
The watcher stops automatically and the tickets remain in history.

### Graphical interface

`sentinel gui` starts a small local web page and opens it in your browser (it prints a private link; only your computer can reach it). From there you can start or stop monitoring (monitor only or automatic recovery), see every container and its problems and fixes, read a full recovery report for each problem, fix a broken start command in your source, test a new image before deploying it, set up alerts (desktop, webhook), and back up or clean the database. Monitoring keeps running while the page is closed, as long as the `sentinel gui` window is open. More: [docs/GUI.md](docs/GUI.md).

| Command | Purpose |
|---|---|
| `sentinel notify-test` | Send a test pop-up and a test webhook message |
| `sentinel gui [--start] [--no-recover] [--port N] [--no-browser]` | The graphical interface |
| `sentinel build [docker build options] FOLDER` | `docker build` that offers a fix when an image in the Dockerfile does not exist (for example `FROM pyhon`) |
| `sentinel compose up\|build\|create\|pull [options]` | `docker compose` that offers the nearest real images for a missing one and explains a failure by service |
| `sentinel check-source [FOLDER]` | Check the image names in your Dockerfile and compose files before building |
| `sentinel try-image IMAGE --container NAME [--replace]` | Test a new image next to the running container before using it ([details](sentinel/WHAT_IT_HANDLES.md)) |
| `sentinel db check` / `backup` / `prune --days N` / `truncate --all` | Look after the database ([docs/database.md](docs/database.md)) |

Tickets are stored in `~/.docker-sentinel/sentinel.db` (Windows: `%LOCALAPPDATA%\\DockerSentinel`) and kept until you remove them.

### Alerts

- **Desktop pop-ups** (Linux, needs `notify-send`): on by default. Turn them off in **Settings** or with `SENTINEL_DESKTOP=0`.
- **Webhook:** set the address in **Settings** or with `WEBHOOK_URL`. Alerts are saved in the database first, retried for up to 24 hours when the receiver is unreachable, and each carries an `id` (delivery is at least once).

Upgrading from 0.5: desktop pop-ups and the webhook are now the only alert channels. The `sentinel users` and `sentinel web` commands were removed, and saved alert recipients are deleted from the database.

### Fixing a broken start command

When a start command cannot run (a spelling mistake or a wrong file name), Sentinel tries a fix on a throwaway copy of the container first:

- **The command from the last good run** is applied automatically if the copy works.
- **A guess** from a similar name (`slep` → `sleep`, `ap.py` → `app.py`) is only reported.

The **Source fixes** page then shows the wrong line in your Dockerfile or compose file. **Apply and rebuild** changes that line, builds a new image, tests it and replaces the container, keeping a backup of the file and the old container.

**What it handles:** which failures it fixes by itself and which it only reports: [sentinel/WHAT_IT_HANDLES.md](sentinel/WHAT_IT_HANDLES.md).

## Tech stack

Python 3.9+ (standard library plus the `docker` SDK) · Docker Engine API · Ansible (`community.docker`) · SQLite · pytest and GitHub Actions for tests and releases.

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
                            automation.py ──► Ansible playbooks (restart / raise_memory / rollback / pull_retry)
                                   │
                              notifier.py ──► desktop pop-up, webhook   (desktop.py, outbox.py)
```

```
sentinel/
  cli.py  envfile.py      the `sentinel` command, .env settings
  watcher.py  config.py   the start/stop-able monitoring engine, settings saved from the interface
  monitoring/             collector, tracker, memory
  diagnosis/              rules, changes, redact
  recovery/               engine, automation, repairs, sourcefix, preflight, archive, playbooks/
  notifications/          notifier, desktop, webhook, outbox, alerts
  storage/                store (SQLite)
  interface/              ticket, demo, api (+ static/: the built interface)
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
