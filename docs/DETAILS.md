# DockerSentinel: how it works

DockerSentinel runs on your own computer and watches your Docker containers. When one fails, it tells you **what went wrong** and **what changed since it last worked**, **recovers it with Ansible** when that is safe, and **alerts you** (desktop pop-up, optional webhook).

- Needs no server or account. The only things sent online are webhook alerts (if you set an address) and the Docker Hub lookups described in [Image suggestions](#image-suggestions).
- One external Python library (`docker`). Recovery uses Ansible.
- Related docs: [GUI.md](GUI.md) (interface) · [database.md](database.md) (storage) · [DEMO.md](DEMO.md) (demo runbook) · [WHAT_IT_HANDLES.md](../sentinel/WHAT_IT_HANDLES.md) (what is fixed automatically and what needs a person).

```
 1. you start Sentinel         sentinel watch   (or sentinel gui)
 2. a container fails          Docker event, or the 5-second scan for containers that never started
 3. diagnosis                  HOW it failed (rules) + WHAT changed since the last good run (changes)
 4. decision                   restart / raise memory / pull again / roll back / fix command /
                               suggest image / needs a human
 5. Ansible runs the fix       sentinel/recovery/playbooks/*.yml
 6. result is checked          running fine for 30 s = recovered
 7. you are alerted            failed · recovered · failed again · cannot recover · memory leak
```

`sentinel watch --no-recover` only diagnoses and notifies. It never changes, pulls or starts anything.

---

## Features

### 1. Diagnosis: how it failed

Rules (`diagnosis/rules.py`) read the exit code, Docker's error and the last 30 log lines.

| Situation | Detected from |
|---|---|
| Out of memory | `OOMKilled`, or an `oom` event |
| Command not found | exit code 127, "executable file not found" |
| Missing or invalid environment variable | log and error text |
| Image cannot be pulled (wrong name, missing tag, login, CPU type, rate limit, network) | the registry's error text |
| Port already in use | "port is already allocated" |
| Missing file, permission, library | "no such file", "permission denied", "ModuleNotFoundError" |
| Cannot reach a database or API | "connection refused" |
| Crash loop, failing health check | restart count above 3, `unhealthy` event |

`docker stop`, `kill` and `rm -f` by the user are not reported as crashes.

### 2. What changed since it last worked

Every run is saved as a snapshot (marked **good** after running fine for 30 s, **bad** if it crashed). A failing run is compared with the last good one:

1. **Flatten** `docker inspect` into `key = value` pairs (env, ports, mounts, command, Dockerfile steps with file fingerprints).
2. **Compare**: each difference is *removed*, *changed* or *added*.
3. **Rank**: a removed env var or Dockerfile step scores highest, then changed files or mounts, command or memory, ports. Evidence in the logs adds points (`config.txt not found` + removed `COPY config.txt .`).
4. **Remove rebuild noise**: when a Dockerfile step changes, Docker rebuilds every later step, so only the first change counts.
5. **Explain**: the top change becomes the headline of the ticket, with a fix.

The same app is recognised across new container IDs by Compose project and service, else container name, else image name. Env var **values are never stored**, only a SHA-256 fingerprint.

### 3. Automatic recovery

`recovery/engine.py` picks one action. Playbooks run locally (`connection: local`, `community.docker`); values are passed in a private temporary file that is deleted afterwards.

| Root cause | Action |
|---|---|
| Killed for memory, container has a limit | Raise the limit by 1.5x (at most twice) |
| A new build broke it | **Roll back** to the last good image with the same env, ports, volumes and limits; the failed container is kept for inspection |
| Temporary problem (service not ready, health check, nothing changed) | Restart (at most twice) |
| Image pull failed for a temporary reason (network, rate limit) | Pull again, 3 tries 15 s apart (at most twice) |
| Start command cannot run, an older one worked | Test it on a copy, then re-create the container with it |
| Image name or tag does not exist | **Suggest nearby images** (see below). Nothing is applied. |
| Env var changed, port taken, guessed fix, missing file or library, crash loop, 3 attempts used | **Alert a human** |

After an action Sentinel waits for 30 s of healthy running, then reports "recovered". A failure within 10 minutes is "failed again" and the next action is tried; after 3 attempts it gives up. A container that crashes more than 5 times in 60 minutes is no longer repaired. The count and the attempts belong to one image and start command: after a rebuild or a new command, both start fresh.

Before a rollback, Sentinel compares the build steps and start command with the last good run (the base image is left out; the contents of copied files are not compared). At 60% or less (`SENTINEL_ROLLBACK_MATCH`) it is a different app and is only reported. If the log reports a missing or invalid environment variable, a rollback needs more than 80% (`SENTINEL_ROLLBACK_MATCH_ENV`); otherwise it is only reported. The report names the variable either way.

When the log names a missing variable or file, the report offers a one-click fix that adds an `ENV` or `COPY` line to your Dockerfile (backup kept, rebuilt and tested first, put back on failure). A variable's value is then stored in plain text in the Dockerfile and image, so do not use it for real secrets you share or commit.

### 4. Start-command repair and Source fixes

A misspelled program or file name is compared with known programs, or with the files in that folder of the container, using `difflib`. Each proposal runs on a 10-second throwaway copy. A command from the last good run is applied if the copy works; a guess is only reported, and its copy gets no network.

On the **Source fixes** page, **Apply and rebuild** changes the wrong line in your Dockerfile or compose file, builds, tests and replaces the container. The file is backed up first and put back if the build or test fails.

### 5. Image suggestions: a wrong image name or tag

`FROM pyhon:3.13.0-alpine` makes `docker build` stop before any container exists, so the container watcher never sees it. Sentinel therefore looks at the source files, and you choose. **It never applies a guess by itself.**

| How you use it | What it does |
|---|---|
| `sentinel build -t myapp .` | Runs `docker build` with your options. If it fails because an image does not exist, Sentinel checks the names in your Dockerfile, shows the nearest real images, and after you pick one changes the line and builds again (at most 3 builds). Any other build failure is left alone. |
| `sentinel check-source [folder]` | The same check without building, on the `FROM` lines of the Dockerfile and the `image:` lines of compose files. |
| Source fixes page, **Check my image names** | The same check from the interface, with a button per suggested image. |
| Container watcher (fallback) | If a container exists whose image cannot be pulled, the same suggestions are sent as an alert and listed on the Source fixes page. This is rare: `docker run` and `docker compose up` create no container when a pull fails. |

How the nearest images are found:

1. **Name**: `docker search` is run with several spellings (`pyhon`, `pyho`), because it only finds names that contain the word. A list of popular official images is compared too. Names are scored with `difflib` (`pyhon` → `python` = 91%). A name without a namespace means an official image, so a stranger's `someone/pyhon` is never offered.
2. **Tag**: the requested tag is kept if it exists on the real image. Otherwise the nearest existing tag is used: the same major and minor version first, the same suffix (`-alpine`), the newest one not above the wanted one (`1.25.99` → `1.25.5`).
3. **Sandbox test**: the best two images are pulled and started for 10 seconds, with no ports, no volumes, one CPU, 512 MB, few processes and `no-new-privileges`. **Official** images get a network; **all others get none**, because they are a stranger's code. A container's own command and environment are copied only when one exists (the watcher fallback). Use `--no-test` to list names without pulling anything.
4. **You choose**: only the one line changes (a backup is kept), and nothing is built or started by the check itself.

| Result | What happens |
|---|---|
| Name match 70% or more | Offered normally. Weak extra images are hidden. |
| Name match 50–69% | Offered with "nearest name, not the actual match" |
| Under 50%, no network, or another registry (`ghcr.io`, private) | "No similar image found, use another image" |
| An image already on this machine, or a compose service with its own `build:` | Not checked against the registry |

A tag change to another major version is flagged. A passed test shows that the image **starts**, not that your app works with it. Only the image name is sent to Docker Hub (search and tag list). In `--no-recover` mode the watcher lists names but pulls and tests nothing.

### 6. Docker Compose projects

Sentinel reads a compose project the way Compose does (`docker compose config`, so variables, several files, `extends` and profiles are resolved; environment values are dropped at once and never stored). If the Compose plugin is missing, only the image names written directly in the files are checked, and a note says so.

| What | How |
|---|---|
| **Image names** | `sentinel check-source` and the Source fixes card also check the `FROM` lines of every service's build context (`api/Dockerfile`, `Dockerfile.dev`) and images that come from a variable (`image: ${WEB_IMAGE}`). A name from a variable cannot be edited safely, so Sentinel says which service it is and what to set. |
| **Build and start failures** | `sentinel compose up\|build\|create\|pull ...` runs `docker compose` with your options. A missing image gets the nearest-image offer and a second run; any other failure is explained by service: the failing step (`service 'api' failed at step 'RUN exit 3'`) or the dependency that did not start. |
| **Dependency failures while running** | When a container fails and a service it `depends_on` is down (exited, unhealthy, restarting), that service is the root cause (`web` needs `api` needs `db`). Sentinel does not restart the dependent container, because that cannot help. One alert names the cause and the commands: `docker compose logs db`, then `docker compose restart api`. |

Restart, memory raise and pull retry keep a compose container as it is. A rollback re-creates it with its Compose labels but does not keep the failed copy.

### 7. Alerts

| Message | When |
|---|---|
| failed | every new failure, with the cause and the action taken |
| recovered | healthy for 30 s after the action |
| failed again | it fails again within 10 minutes |
| cannot be recovered | a human must act (includes image suggestions from the watcher) |
| possible memory leak | memory rises steadily for about 5 minutes and is above 70% of the limit |

Alerts go to the terminal, a desktop pop-up (Linux `notify-send`; `SENTINEL_DESKTOP=0` turns it off) and, if `WEBHOOK_URL` is set, a webhook. Webhook messages are JSON (`text`, `source`, `kind`, `title`, `container`, `lines`, `time`, `id`), saved in the database first, retried for 24 hours, and password-like values are hidden. Memory leaks are only reported, not restarted.

### 8. Pre-deploy check

`sentinel try-image IMAGE --container NAME [--replace]` starts a new image next to the running container (no ports, no volumes) and replaces the old one only if the test passes. The old container is kept and the way back is printed.

---

## Code layout

One folder per job. Dependencies only go forward in this order (`cli.py` may use any).

```
monitoring/   collector (Docker events, evidence) · tracker (snapshots) · memory (leaks) · naming
diagnosis/    rules (how it failed) · changes (what changed) · dependencies (compose root cause) · redact (hide secrets)
storage/      store (SQLite)
interface/    ticket (terminal ticket) · api (local web server for the GUI) · demo
recovery/     engine (decides, follows incidents) · automation (Ansible) · playbooks/
              repairs, sourcefix (start command, source edits) · preflight (test copies)
              imagematch (pure matching) · imagesearch (Docker Hub lookups, sandbox test)
              sourcecheck (image names in Dockerfile and compose files) · composemodel · composerun · archive
notifications/ notifier · desktop · webhook · outbox (retry queue) · alerts
top level     cli · watcher (monitoring engine shared by CLI and GUI) · config · envfile
```

Pure logic (`rules`, `changes`, `repairs`, `imagematch`, `recovery.decide()`, the Ansible variable builders) has no Docker or network code, so the tests run fast and offline.

---

## Install and use

Needs Python 3.9+, Docker, and Ansible with `community.docker` for automatic recovery (`sudo apt install ansible`). On Linux, add yourself to the `docker` group.

```bash
python3 -m venv sentinelenv && source sentinelenv/bin/activate
pip install -e .
sentinel demo        # 10-second demonstration, no setup
```

| Command | What it does |
|---|---|
| `sentinel watch [--no-recover]` | Main mode: tickets, recovery, alerts |
| `sentinel gui` | The interface in your browser ([GUI.md](GUI.md)) |
| `sentinel check` / `history -n 10` | Check once now / show saved tickets |
| `sentinel build [docker build options] FOLDER` | `docker build`, plus a fix offer when an image in the Dockerfile does not exist |
| `sentinel check-source [FOLDER] [--no-test]` | Check the image names in your Dockerfile and compose files (build contexts included) |
| `sentinel compose up\|build\|create\|pull [options]` | `docker compose` that offers the nearest real images and explains a failure by service |
| `sentinel try-image IMAGE --container NAME [--replace]` | Test a new image before it replaces the running one |
| `sentinel notify-test` | Send a test pop-up and webhook message |
| `sentinel db check` / `backup` / `prune` / `truncate` | Look after the database ([database.md](database.md)) |

Tests: `python3 -m unittest discover -s tests`. Live test with real containers and Ansible: `python3 live_test.py` (`--list` shows the scenarios). Demo runbook: [DEMO.md](DEMO.md).

## Settings (environment variables, or the interface's Settings page)

| Variable | Default | Meaning |
|---|---|---|
| `SENTINEL_DB` | `~/.docker-sentinel/sentinel.db` | Database file. Under `sudo`, systemd or Docker, set it explicitly (`HOME` differs). |
| `SENTINEL_RETENTION_DAYS` | 0 | 0 keeps data forever. Above 0, older data is deleted daily. |
| `SENTINEL_ALERT_KINDS` | all | Comma list of `failed`, `failed_again`, `recovered`, `cannot_recover`, `memory_leak`, or `none` |
| `SENTINEL_STABLE_SECONDS` | 30 | Healthy time before a run counts as good or a recovery as successful |
| `SENTINEL_INCIDENT_MINUTES` | 10 | Failures within this time are one incident |
| `SENTINEL_CRASH_THRESHOLD` / `_PERIOD_MINUTES` | 5 / 60 | More crashes than this in the period stops repairs and alerts at once |
| `WEBHOOK_URL` | unset | Webhook address. A secret: never logged or stored in the database. |
| `SENTINEL_DESKTOP` | on | `0` turns desktop pop-ups off |

## Troubleshooting

| Problem | Fix |
|---|---|
| `Could not connect to Docker` | `sudo systemctl start docker`; on Linux check the `docker` group |
| `sentinel: command not found` | Activate the virtual environment |
| `Cannot connect ... sentinel.sock` | `unset DOCKER_HOST` |
| `Ansible is NOT installed` or `couldn't resolve module ... community.docker` | `sudo apt install ansible`, then `ansible-galaxy collection install community.docker` |
| No alerts | `sentinel notify-test` (pop-ups need `notify-send`, the webhook needs `WEBHOOK_URL`) |
| No "what changed" in a ticket | The first run did not stay up for 30 s while `watch` ran, or the container name differed |

## Limits

- The first run of an app has nothing to compare with, so only the base rules apply.
- It sees settings and build steps, not your code: it can say "`app.sh` changed", not which line.
- Containers started with `--rm` may be gone before their logs are read.
- Rollback needs the last good image to still exist locally. Rare `docker run` options (devices, capabilities, extra hosts) are not copied.
- Source fixes change only a start command or image name written on one line. A name built from a variable is left alone.
- Image suggestions search Docker Hub only. A private or other registry gets a "no similar image" message, and a pulled but unchosen image stays on disk (`docker rmi` it). `sentinel build` checks only a file named `Dockerfile`, and never a name built from a variable (`FROM ${BASE}`).
- In the watcher fallback, pulling and testing candidate images runs on the recovery worker, so other recoveries wait for it (usually under a minute).
- Compose containers are recovered one by one; Compose itself is not re-run, and a rolled-back compose container loses its failed copy. After a dependency is fixed, you restart the dependent service yourself. `sentinel compose` wraps only `up`, `build`, `create` and `pull`. Alerts are sent only while monitoring runs.

## Roadmap

Reconnect when Docker restarts · severity routing for webhooks · a heartbeat for a stopped Sentinel · restarting a service after its dependency recovers · digest pinning of a chosen image · optional vulnerability scan of a chosen image.
