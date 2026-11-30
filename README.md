# DockSentinel

A standalone reliability tool for Kubernetes. It **detects** a failing app, **diagnoses**
the real cause in plain English, **recovers** it with a cause-specific action, and
**verifies** that the fix holds. It can also generate the Dockerfile and Kubernetes
files for a repo, so one tool covers "code → running deployment → self-healing".

MCA461P minor project, RV College of Engineering, Dept. of MCA.
Team: Amith M, Jairam Hegde. Guide: Dr. Andhe Dharani.

## Why

- Kubernetes self-heals, but it restarts blindly (`CrashLoopBackOff`) and never says *why*.
- Datadog-style platforms explain partly, but only alert, and they are paid.
- k8sgpt explains but does not fix; Robusta fixes but needs hand-written playbooks.
- Dockerfile-generation research covers build time only.

DockSentinel = generation + diagnosis + **verified** recovery with safe rollback,
aimed at small teams and beginners.

## How it works

```
Part 1 (repo side, once)       Part 2 (cluster side, always on)
  analyzer ─▶ generator          watch pods ─▶ collect ─▶ diagnose (rules.yaml)
  Dockerfile, k8s/*.yaml,          ─▶ decide ─▶ recover ─▶ verify ─▶ probation
  CI workflow                      ─▶ SQLite + Telegram (+ dashboard)
```

| Kubernetes signal | Cause | Action |
|---|---|---|
| `OOMKilled`, exit 137 | Memory limit too low | Double memory limit (cap 1 GiB) |
| `OOMKilled` again after 2 raises | Memory leak | Stop, report "needs code fix" |
| `CrashLoopBackOff` on a new revision | Bad release | Roll back to last good revision |
| `ImagePullBackOff` | Bad image tag | Roll back, report the tag |
| `CreateContainerConfigError` | Missing Secret/ConfigMap | Report only (names the object) |
| `ECONNREFUSED` in logs | Dependency down | Report only |

It never auto-fixes code bugs, missing Secrets or bad config. Apps opt in with the label
`docksentinel.io/enabled: "true"`. No LLM in the core: rules are deterministic and explainable.

## Folder layout

```
controller/   the Kubernetes controller (package, tests, demo, deploy/install.yaml)
k8s-lab/      failure lab apps + captured evidence (used as test fixtures)
ansible/      k3s install + controller deployment (in progress)
cli/          repo analyzer/generator, `docksentinel init` (in progress)
eval/         evaluation scripts and results (planned)
action/       reusable GitHub Action (planned)
sentinel/     plain-Docker prototype (Docker events, Ansible auto-recovery, Telegram bot, memory-leak detection)
tests/        tests for the Docker prototype (recovery, users/bot)
live_test.py  live end-to-end test of the Docker prototype
docs/         status notes; DOCKER_PROTOTYPE_README.md is the full guide for sentinel/
```

## Quick start (local, kind cluster)

```bash
source ~/.docksentinel.env                       # Telegram token/chat id (optional, never in Git)
kubectl config use-context kind-docksentinel
cd controller && python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]" && pytest -q
./demo/demo.sh reset && rm -f docksentinel.db
docksentinel watch -n demo                       # terminal 1
./demo/demo.sh break oom                         # terminal 2 (also: bad-image, crash-release, missing-secret, leak)
docksentinel incidents
```

More detail: [`controller/README.md`](controller/README.md).

## Known limitations

Rules cover known failure types only; the controller needs cluster-wide read access;
it is not a replacement for full observability platforms.
