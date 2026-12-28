# DockerSentinelV2: Current Project Context

## Session handoff — remote monitoring

Milestones 1 and 2 are implemented. The CLI registers SSH machines with
`sentinel host add/list/test/remove`. Diagnoses, actions, events and snapshots
use a stable host ID. Existing data belongs to `local`. Use
`sentinel history --host NAME` to select a machine.

Milestone 3 is in progress. `sentinel watch --host ubuntu-laptop` monitors one
Docker event stream over SSH with recovery disabled. The laptop demo uses
127.0.0.1 and the same Docker Engine as local. Load the demo key with
`ssh-add ~/.ssh/sentinel_demo` if needed. Stop other watchers for this demo.
In a second terminal run:

```bash
docker run --rm --name office-demo alpine:3.21 sh -c 'sleep 5; echo "Demo failure"; exit 1'
sentinel history --host ubuntu-laptop
sentinel history --host local
```

The user verified ticket #1 for office-demo under ubuntu-laptop and empty
local history. The old key produced an agent warning but login succeeded.
The 11 host tests passed. The sandbox suite reported 584 passes and 78 failures
in API, webhook and storage tests with socket and filesystem restrictions.

Repeat --host to run independent SSH event watchers. A simulated outage
test covers one unreachable machine alongside a healthy watcher. Removed
containers now report unavailable logs for generic exit codes 1 and 2.
Next: validate simultaneous monitoring and reconnection on independent Docker
Engines, then extend remote monitoring to periodic checks. Remote recovery and
dashboard integration are later milestones.

## Project purpose and architecture

DockerSentinel is an alpha, local Docker monitoring and recovery tool. The Python application connects to one Docker Engine, detects container problems, diagnoses likely causes, compares current settings with a prior healthy run, records tickets in SQLite, optionally attempts selected recovery actions, and sends notifications. A local HTTP server exposes a JSON API and serves the browser interface.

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

SQLite is stored at `~/.docker-sentinel/sentinel.db` on Linux/macOS or `%LOCALAPPDATA%\DockerSentinel\sentinel.db` on Windows; `SENTINEL_DB` can override the path. The source currently defines schema migration version 7 (the database guide’s “currently 6” statement is stale relative to `store.py`). Tables are:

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

The repository documents commands and CI configuration, but this context document does not claim a test pass or coverage percentage: no test run was performed for this document, and no prior run output was found in the checked-in source/docs.

## Current limitations

- README describes the project as alpha and reports testing on Linux (Fedora); package classifiers identify Linux. Windows data-path handling exists, but that is not proof of full Windows support.
- Desktop pop-ups use Linux `notify-send`; Ansible setup and Docker group guidance are Linux-oriented.
- The GUI/API is loopback-only and uses a per-start access token; it is not a multi-user or remote-access service and does not implement the proposed account roles/HTTPS architecture.
- Each CLI watcher monitors one endpoint. The GUI monitors the local endpoint.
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
