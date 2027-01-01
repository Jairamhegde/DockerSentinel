# DockerSentinelV2: Current Project Context

## Session handoff — remote monitoring

Milestones 1 and 2 are implemented. The CLI registers SSH machines with
`sentinel host add/list/test/remove`. Diagnoses, actions, events and snapshots
use a stable host ID. Existing data belongs to `local`. Use
`sentinel history --host NAME` to select a machine.

### Milestone 3 — 28 December 2026

Repeat `--host` to monitor registered SSH destinations concurrently. Each
worker reads Docker events through its own SSH socket forward and retries
independently. SSH monitoring is read-only. See the [README demo](README.md#ssh-monitoring).

**Live laptop results** (user terminal output, one Docker Engine):

- Ticket #1 appeared under `ubuntu-laptop` with empty local history.
- Ticket #2 arrived while `offline-demo` refused SSH connections on port 22222.
- Ticket #3 at 09:15:17 confirmed the updated diagnosis for an automatically
  removed container. Sentinel explained that logs were unavailable and advised
  repeating without `--rm`. The unreachable destination continued retrying.

**Recorded checks:** 91 host and diagnosis tests passed after the log fix.
An earlier full suite run reported 586 passes and 78 failures in API, webhook
and storage tests in the restricted environment. A full rerun on Ubuntu is pending.

**Reconnect build:** The watcher reports recovery only after the Docker
event stream opens. A simulated reconnect, crash and second outage passed
in the 16-test host suite. See the README reconnect demo for the live check.

**Live reconnect passed:** The user brought port 22222 online without
restarting Sentinel. It reported recovery, captured ticket #4 for
`reconnect-demo` under `offline-demo`, and detected the second outage when
the forward closed. Both endpoints reached the laptop Engine.

## GUI machine selection — 29 December 2026

Home and Recovery reports have a machine selector. The local API resolves
registered IDs, opens a temporary SSH socket forward for remote container
lists and filters saved diagnoses and actions by machine. The remote view
refreshes every 10 seconds and displays connection failures. The user confirmed
the live selection and history checks. The GUI server can now run SSH event
watchers directly.

## SSH recovery and remote monitoring

The user verified live machine selection, container listing and host-specific
reports. Home now provides per-machine monitoring and optional automatic restart
as well as confirmed manual restart. Sessions belong to the GUI server.
See [the GUI guide](docs/GUI.md#remote-recovery) for policies and demo commands.
Remote workers also check failed starts periodically and promote snapshots
within the selected host. The event log supports the machine picker.

Live tests on ubuntu-laptop used disposable Alpine containers, isolated history
and an event stream restricted to the test container. The SSH GUI API verified
manual and automatic recovery, failed restart detection and one attempt after a
repeat crash. Chrome exercised the packaged manual restart, monitoring controls
and recovery history.

**Final checks:** 688 Python tests passed with loopback access, 37 of them in
the host suite. Both frontend tests passed and the Vite bundle was rebuilt.
The Chrome smoke test passed on the rebuilt GUI. Disposable test containers
were removed. SSH logged an agent warning for the old key but authenticated.

**Resume here:** Run the monitoring and recovery demos on independent Docker
Engines. Only loopback SSH was available for the live checks. The temporary
rootless Engine could not start because newuidmap was unavailable. The Ubuntu
laptop and offline-demo share an Engine and cannot validate independent routing.

## Project purpose and architecture

DockerSentinel monitors Docker containers, diagnoses failures and stores tickets in SQLite. The local watcher supports optional recovery and notifications. The CLI also supports concurrent SSH event streams through `sentinel/remote.py`, with registrations managed by `sentinel/hosts.py`.

Typical workflow: the `Watcher` starts event, scanner, and memory workers; monitoring code gathers container inspection, logs, and image evidence; diagnosis rules classify the issue and compare it with stored snapshots; the store deduplicates and saves the ticket; the recovery engine selects a supported response when recovery is enabled; notifications are emitted and webhook delivery is queued. `--no-recover` provides monitor-only operation.

## Technology stack and dependencies

- Python 3.9+; runtime dependency: Docker SDK for Python (`docker>=7.0`).
- Docker Engine API; SQLite via Python standard library.
- Optional Ansible with `community.docker` for recovery playbooks.
- Frontend: React 19, Vite 7, Node’s built-in test runner, and bundled Figtree/IBM Plex Mono fonts.
- Development dependency: pytest. GitHub Actions runs the Python suite on Ubuntu with Python 3.12.

## Modules and responsibilities

- `sentinel/cli.py`, `__main__.py`: CLI commands and local Docker connection.
- `watcher.py`, `config.py`, `envfile.py`: supervised monitoring workers and settings.
- `monitoring/`: Docker evidence collection, container run tracking, memory checks, and naming.
- `diagnosis/`: failure rules, settings comparisons, dependency analysis, Dockerfile views, and secret redaction.
- `recovery/`: recovery policy/engine, Ansible automation and playbooks, health repairs, Dockerfile lint/fix, image suggestions/matching, Compose operations, pre-deploy checks, and source fixes/archives.
- `storage/store.py`: SQLite migrations, diagnoses, snapshots, actions, events, notifications outbox, corrections, image suggestions, backup, pruning, and truncation.
- `notifications/`: alert selection, desktop notifications, webhook delivery, notifier, and retry outbox.
- `interface/`: HTTP API, ticket formatting, demo, and packaged static frontend.
- `frontend/src/`: React app, API/token helpers, shared components, page views, formatting logic, and styles.
- `tests/`: Python unit tests for API, watcher, storage, diagnosis, recovery, notifications, and configuration. `frontend/src/format.test.js` tests frontend formatting helpers.
- `docs/`, `demos/`, `demo-app/`, `live_test.py`: project documentation, demo fixtures, and live testing utility.

## Diagnosis and recovery

The collector uses Docker inspection and logs to gather evidence. Rules classify conditions such as crashes, OOM, unhealthy state, restart loops, and start failures. Tracker records run snapshots and treats a sufficiently stable healthy run as a rollback candidate. Environment values are fingerprinted rather than stored as plain text. Findings compare the failing container with the latest good snapshot for its application identity.

The recovery engine selects only supported actions. Existing playbooks cover restart, memory increase, rollback, and pull retry; other modules handle command repair, health-related fixes, source corrections, image-name suggestions, and pre-deploy checks. Ansible is invoked locally (`localhost`, local connection) with variables passed through a temporary JSON file. Some changes are suggestions or require explicit user action. Exact behavior and boundaries are documented in `sentinel/WHAT_IT_HANDLES.md` and `docs/DETAILS.md`.

## Database

SQLite is stored at `~/.docker-sentinel/sentinel.db` on Linux/macOS or `%LOCALAPPDATA%\DockerSentinel\sentinel.db` on Windows; `SENTINEL_DB` can override the path. Use `sentinel db check` for the installed schema version. Tables are:

- `diagnoses`: failure tickets and JSON findings/logs; unique by container ID, finish time, and trigger.
- `snapshots`: per-run JSON settings, status, and application key; container ID is unique.
- `actions`: recovery attempts and outcomes.
- `events`: rolling activity log, capped by code at 20,000 rows.
- `corrections`: source command fixes/suggestions.
- `outbox`: webhook payload and retry state.
- `image_suggestions`: candidate images and test results.

Migrations are append-only in `MIGRATIONS`; the version is held in `PRAGMA user_version`. SQLite WAL and a busy timeout support concurrent local threads. The config JSON file is stored beside the DB; webhook secrets are kept out of the public settings view. Retention is opt-in by default.

## Frontend and backend

`sentinel/interface/api.py` implements JSON routes and serves `sentinel/interface/static/`. The server binds to `127.0.0.1` and API calls require the generated startup token. The React/Vite source is under `frontend/`; `npm run build` emits the packaged UI into the Python static directory. The UI includes container monitoring, reports, events, source fixes/checks, pre-deploy checks, and settings/database tools. It communicates through `frontend/src/api.js` and passes the token through the API helper.

## Automated tests and recorded results

Python tests are named `tests/test_*.py` and use pytest. Frontend helper tests use Node’s built-in test runner (`npm test` in `frontend/`). The documented Python command is `python -m pytest`; the frontend build command is `npm run build`. CI workflow `.github/workflows/tests.yml` installs development requirements and the package, then runs `python -m pytest` on Ubuntu/Python 3.12 for pushes and pull requests.

See the session handoff above for recorded test results.

## Current limitations

- README describes the project as alpha and reports testing on Linux (Fedora); package classifiers identify Linux. Windows data-path handling exists, but that is not proof of full Windows support.
- Desktop pop-ups use Linux `notify-send`; Ansible setup and Docker group guidance are Linux-oriented.
- The GUI/API is loopback-only and uses a per-start access token; it is not a multi-user or remote-access service and does not implement the proposed account roles/HTTPS architecture.
- The CLI accepts multiple SSH hosts per watch command. The GUI monitors the local endpoint.
- Recovery requires optional Ansible and its Docker collection. Recovery changes containers when enabled; monitor-only mode is available.
- Logs and diagnostic evidence are persisted, so file permissions and redaction remain important.
- A pre-deploy image test establishes that a container starts under test conditions, not that application behavior is correct (as documented in `docs/DETAILS.md`).

## Repository map

```text
sentinel/                 Python package and runtime
  monitoring/             collection and run tracking
  diagnosis/              rules, comparisons, redaction
  recovery/               recovery, source checks/fixes, playbooks
  notifications/          desktop/webhook alerts and outbox
  storage/                SQLite persistence
  interface/              API, ticket output, demo, packaged UI
frontend/                 React/Vite interface source and tests
tests/                    Python automated tests
docs/                     GUI, database, detail, and demo documentation
demos/                    failure scenario Dockerfiles/apps
demo-app/                 demonstration application
.github/workflows/        test and publishing workflows
```
