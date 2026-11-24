# DockSentinel – Project Context for Claude Code

## What this project is
DockSentinel is an MCA461P minor project (RV College of Engineering, Dept. of MCA).
Team: Amith M, Jairam Hegde (JK). Guide: Dr. Andhe Dharani.
Repo: github.com/amithm18/DockerSentinel. Development OS: Ubuntu Linux.

**One-line pitch:** a standalone, plug-in reliability tool that takes any supported
repository from code to a running Kubernetes deployment, then detects, diagnoses and
safely recovers its runtime failures, explaining every failure in plain English.

**Positioning (the research gap):**
- Kubernetes self-heals but restarts blindly (`CrashLoopBackOff`) and never explains *why*.
- Datadog-style platforms explain partly but only alert, and they are paid.
- k8sgpt explains but does not fix; Robusta automates but needs custom playbooks.
- Dockerfile-generation research (Repo2Run, Shipwright) covers build time only.
- DockSentinel = generation + diagnosis + cause-specific, **verified** recovery with safe
  rollback, aimed at small teams and beginners.

## The team's level and how to work with us
The team knows Docker basics and is **new to Kubernetes and Ansible**.
- Explain each step in plain words; introduce Kubernetes/Ansible concepts as they appear.
- Prefer simple, readable code over clever code. Comment the why, not the what.
- Ask before running `sudo`, pushing to GitHub, or deleting anything.
- Work on feature branches (`feature/<name>`), commit in small steps, never push without permission.
- After each module: run `pytest -q`, show a short "what we built / how to demo it" summary.
- Never put secrets (Telegram token, passwords) in code or Git. Secrets come from
  environment variables (`~/.docksentinel.env`, outside the repo) or Kubernetes Secrets.

## Current status (as of 25 Nov 2026)
- **MVP done** on branch `day1-k8s-lab`: controller in `controller/` (21+ tests passing)
  diagnoses and recovers OOM (raise memory), bad image and bad release (rollback to last
  good revision), detects memory leak, reports missing Secret. Live-tested on the kind cluster.
- **Telegram alerts done and tested** (bot created via BotFather; token/chat ID in
  `~/.docksentinel.env`; in-cluster via Secret `docksentinel-telegram`, keys `token`, `chat_id`).
  Startup message made phone-friendly on branch `feature/telegram-startup-msg` (merge it).
- Faculty review (3 Nov): idea approved; direction is **Ansible + Kubernetes**.
  Faculty question to answer: "verification is 30 s — what if the app breaks after a minute?"
  → answered by the probation feature below.
- Local cluster: kind cluster `docksentinel`, kube context `kind-docksentinel`.
  (A stale minikube context once caused "No route to host 192.168.49.2" — check
  `kubectl config current-context` first.)
- The earlier plain-Docker prototype (`sentinel/`, `demo-app/`, top-level `pyproject.toml`,
  `plan.md`) is kept for history; do not delete it without asking.

## Build plan for the status review (do in this order)
Goal: show the project as nearly complete — every part of the architecture working at
least in a basic, demoable form. Keep each module small and working; polish later.

1. **Housekeeping (15 min):** merge `feature/telegram-startup-msg`; move old prototype
   files into `legacy/` (ask first); rewrite top-level `README.md` for the Kubernetes version
   (what it is, architecture, folder layout, quick start).
2. **Probation feature** (`controller/`): verification time stays configurable
   (`--verify-seconds`, default 30). Add `--probation-minutes` (default 10). If the same
   Deployment fails again within probation after a recovery: link the new incident to the
   previous one (`previous_incident_id`), mark the previous outcome `unstable` in SQLite,
   and do not keep that revision as last good. Show it in `docksentinel incidents`. Tests.
3. **In-cluster run:** build the controller image, `kind load`, apply
   `controller/deploy/install.yaml`, confirm it heals the demo apps from inside the cluster
   (`--in-cluster`). Fix anything that breaks.
4. **Ansible + k3s** (`ansible/`): inventory, playbook `site.yml` with roles:
   `k3s` (install k3s, fetch kubeconfig), `docksentinel` (import image, create Telegram
   Secret from local env vars, apply install.yaml), `demo` (deploy demo apps).
   Target: a local VM via Multipass (Ubuntu 24.04, 2 CPU, 4 GB); the same playbook later
   works on a cloud VM. README with exact commands.
5. **FastAPI dashboard** (`controller/docksentinel/dashboard/`): `docksentinel dashboard`
   command; reads the SQLite store; pages: incident list (cause, action, status,
   recovery time), incident detail (diagnosis, logs), summary cards (total incidents,
   success rate, mean recovery time) and one Chart.js chart. Plain HTML + Jinja2, no build step.
6. **Repo analyzer/generator CLI** (`cli/`, command `docksentinel init <repo>`):
   Node.js first (Python if time). Analyzer → profile (stack, version, start command,
   port, env vars). Jinja2 templates → `Dockerfile`, `.dockerignore`, `k8s/deployment.yaml`
   (with label `docksentinel.io/enabled: "true"`, probes, requests/limits),
   `k8s/service.yaml`, `.github/workflows/build.yml`. Refuses to overwrite. Test on a sample app.
7. **Evaluation script** (`eval/`): inject each failure scenario N times with DockSentinel
   on and off (plain Kubernetes); record time to recovery, success, correct diagnosis;
   output a CSV and a summary table. Real measured numbers only — these go into the paper.
8. **Reusable GitHub Action** (`action/`) — after the review if no time.

## Architecture

### Part 1 – Repo side (one-time setup, works on any supported repo)
- **Analyzer:** reads the repo (`package.json`, lockfiles, `requirements.txt`/`pyproject.toml`,
  regexes for `listen(PORT)` and `process.env.X`, `.env.example`) → a profile:
  stack, version, install/build/start commands, port, env vars, DB dependency.
- **Generator:** fills **Jinja2 templates** (not an LLM) → `Dockerfile`, `.dockerignore`,
  `k8s/deployment.yaml`, `k8s/service.yaml`, `.github/workflows/build.yml`.
  Runs **once** (`docksentinel init`), refuses to overwrite existing files; a separate
  `update` command shows a diff instead of overwriting.
  Templates bake in best practices: non-root user, readiness probe, resource
  requests/limits, pinned base image, no `:latest`.
- **CI/CD:** GitHub Actions builds on every push, tags the image with the commit SHA,
  pushes to Docker Hub/GHCR, then deploys (`kubectl apply` or Ansible).

### Part 2 – Cluster side (installed once per cluster, independent of any repo)
A **Kubernetes controller** in Python, running as a Deployment in namespace `docksentinel`,
with a ServiceAccount + least-privilege RBAC. It talks only to the Kubernetes API.
Apps opt in with label `docksentinel.io/enabled: "true"`.

Runtime loop (continuous — watching never stops):
1. **Watch** pods.
2. **Collect** for a failing pod: reason, exit code, restart count, owning Deployment and
   revision, last 100 log lines.
3. **Diagnose** with YAML rules (`rules.yaml`, first match wins) → cause + plain-English message.
4. **Decide**: opted in, safe, retries left? (max 3 actions per Deployment per hour,
   60 s cooldown; otherwise report only).
5. **Recover** with a cause-specific action.
6. **Verify**: healthy for `--verify-seconds` (default 30). On success, record the revision
   as "last good". Then **probation** (default 10 min): an early repeat failure marks the
   recovery `unstable`.
7. **Log and alert**: SQLite, dashboard, Telegram.

### Diagnosis → action table
| Kubernetes signal | Cause | Action |
|---|---|---|
| `OOMKilled`, exit 137 | Memory limit too low | Double memory limit (cap 1 GiB) |
| Repeated `OOMKilled` after 2 raises | Memory leak | Stop, report "needs code fix" |
| `CrashLoopBackOff` on a new revision | Bad release | Roll back to last good revision |
| `ImagePullBackOff` / `ErrImagePull` | Bad image tag | Roll back, report the tag |
| `CreateContainerConfigError` | Missing Secret/ConfigMap | Report only (name the object) |
| Logs contain `ECONNREFUSED` to DB | Dependency down | Report only |
| anything else | Unknown | Report with logs |

Rollback = patch the Deployment's pod template with the template of the ReplicaSet of
the last good revision (what `kubectl rollout undo` does). Only roll back to a verified revision.
**Never auto-fix:** code bugs, missing env/Secrets, bad config.

### LLM use
Not in the core (rules and templates are deterministic, offline, explainable). An LLM may
be an optional advisory extra later; it never takes actions.

## Folder layout (target)
```
controller/   the Kubernetes controller (docksentinel package, tests, demo, deploy/install.yaml)
ansible/      k3s install + controller deployment playbooks
cli/          repo analyzer/generator (docksentinel init) + Jinja2 templates
eval/         evaluation scripts and results (CSV)
action/       reusable GitHub Action (later)
k8s-lab/      Day 1 failure lab and evidence (test fixtures)
legacy/       old plain-Docker prototype
```

## Scope
**In:** single-service Node.js and Python apps, Kubernetes (kind locally, k3s via Ansible),
the failure types above, dashboard, Telegram alerts, evaluation.
**Out:** multi-service repos, multi-cluster production setups, fixing application code, Docker Swarm.
**Known limitations:** rules cover known failure types only; needs cluster-wide read access;
not a replacement for full observability platforms.

## Tech stack
Python 3.11+, `kubernetes` client, PyYAML, Jinja2, SQLite, FastAPI + Chart.js, Telegram Bot
API. kind locally; k3s + Ansible on a Multipass/cloud VM; GitHub Actions. Lab apps:
Node.js 22 (`node:22-alpine`), `postgres:16-alpine`.

## Evaluation (for the report and paper)
Inject 6–8 failure types; compare DockSentinel vs plain Kubernetes. Metrics: mean time to
recovery, recovery success rate, diagnosis accuracy (target > 85%), stable-after-probation
rate, controller memory (< 100 MB), idle CPU. Never invent numbers.

## Demo commands
```bash
source ~/.docksentinel.env
kubectl config use-context kind-docksentinel
cd controller && source .venv/bin/activate
./demo/demo.sh reset && rm -f docksentinel.db
docksentinel watch -n demo          # terminal 1
./demo/demo.sh break oom            # terminal 2: also bad-image, crash-release, missing-secret, leak
docksentinel incidents
```
