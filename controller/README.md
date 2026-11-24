# DockSentinel controller (MVP)

A Kubernetes controller that **detects** failing pods, **diagnoses** the root cause
with explainable YAML rules, **recovers** safely with a cause-specific action,
**verifies** that the fix holds, and **records** every incident.

```
watch pods ─▶ collect ─▶ diagnose (rules.yaml) ─▶ decide ─▶ act ─▶ verify ─▶ store + alert
```

| Failure | Kubernetes says | DockSentinel does |
|---|---|---|
| Memory limit too low | `OOMKilled` (exit 137) | Doubles the memory limit (cap 1Gi), verifies |
| Memory leak | `OOMKilled` again after 2 raises | Stops and reports "likely memory leak" |
| Bad image tag | `ImagePullBackOff` | Rolls back to the last revision verified healthy |
| Crashing new release | `CrashLoopBackOff` on a new revision | Rolls back to the last revision verified healthy |
| Missing Secret | `CreateContainerConfigError` | Reports the missing object (never guesses) |
| Database down | logs show `ECONNREFUSED` | Reports the unreachable dependency |

Safety: opt-in label, 3 actions per Deployment per hour, rollback only to a revision
that stayed healthy, 30 s verification after every action (`--verify-seconds`), `--dry-run` mode.

**Probation:** a recovery is only trusted if the app stays up afterwards. If the same
Deployment fails again within `--probation-minutes` (default 10), the earlier recovery is
marked `unstable`, the new incident is linked to it, and that revision is never used as a
rollback target.

## Run the demo (about 10 minutes, Ubuntu + Docker + kind + kubectl)

```bash
cd controller
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -q                          # 21 tests, no cluster needed

./demo/demo.sh setup               # kind cluster + 3 demo apps
docksentinel watch -n demo         # terminal 1: leave running
```
Wait for `revision 1 verified healthy` lines (about 30 s), then in **terminal 2**:

```bash
./demo/demo.sh break oom             # watch it raise memory and recover
./demo/demo.sh break bad-image       # watch it roll back
./demo/demo.sh break crash-release   # watch it roll back
./demo/demo.sh break missing-secret  # watch it explain, not "fix"
./demo/demo.sh break leak            # watch it give up safely after 2 raises
docksentinel incidents               # history with recovery times
./demo/demo.sh reset                 # back to healthy
```

Offline diagnosis of any saved pod: `kubectl get pod X -o json > p.json && docksentinel diagnose p.json`

## Run inside the cluster
See `deploy/install.yaml` (least-privilege RBAC + Deployment).

## Layout
```
docksentinel/
  kube.py       all Kubernetes API calls (watch, read, patch)
  collector.py  pod JSON -> Incident
  rules.yaml    diagnosis rules (edit to add new failure types)
  diagnosis.py  first-match rule engine
  engine.py     decide -> act -> verify, retry limits, learning good revisions
  actions.py    memory maths, rollback template, health checks
  store.py      SQLite: incidents, good revisions
  alerts.py     console incident card + optional Telegram
  cli.py        watch | incidents | diagnose
demo/           demo apps + break/reset script
deploy/         in-cluster install (RBAC)
tests/          unit + engine tests with a fake cluster
```

Telegram alerts (optional): `export TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=...`
In the cluster, create the Secret before applying `install.yaml`:
`kubectl -n docksentinel create secret generic docksentinel-telegram --from-literal=token=... --from-literal=chat_id=...`
(the namespace must exist first: `kubectl create namespace docksentinel`).

## Run inside the cluster (Day 5 setup)

```bash
docker build -t docksentinel:0.2.0 .
kind load docker-image docksentinel:0.2.0 --name docksentinel   # kind cannot see local images otherwise
kubectl apply -f deploy/install.yaml
kubectl -n docksentinel logs -f deploy/docksentinel
```

Verified live: with the controller running as a pod (`--in-cluster`), `./demo/demo.sh break oom`
is fixed by raising memory, and `break bad-image` is fixed by a rollback to the last good revision.

## Dashboard

```bash
pip install -e ".[dashboard]"
docksentinel dashboard            # http://127.0.0.1:8080, reads docksentinel.db
```

Summary cards (incidents, success rate, mean recovery time, unstable recoveries), a chart of
incidents by cause, the incident list, and a detail page per incident (diagnosis, action,
last log lines). Read-only; plain HTML + Jinja2, Chart.js is bundled, so it works offline.
It reads the SQLite file written by `docksentinel watch` (run from the laptop). A controller
running in the cluster keeps its database inside the pod (MVP), so use `kubectl cp` to copy
`/data/docksentinel.db` out, or add a PersistentVolume later.
