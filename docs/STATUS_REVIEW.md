# DockSentinel: status review (25 Nov 2026)

## What is done

| Part | State | How to show it |
|---|---|---|
| Failure lab (kind cluster, demo apps, captured evidence) | Done | `kubectl -n demo get pods` |
| Controller: watch, collect, diagnose (YAML rules), decide, recover, verify, store, alert | Done, 34 tests | demo below |
| Recoveries: raise memory, rollback to last good revision, leak detection, report-only for missing Secret | Done, live-tested | demo below |
| Runs inside the cluster (image, RBAC, `install.yaml`) | Done. Live-tested: OOM and bad-image | `kubectl -n docksentinel logs -f deploy/docksentinel` |
| Telegram alerts | Done and tested earlier (bot, Secret `docksentinel-telegram`) | needs `~/.docksentinel.env` locally |
| **Probation** (answers the faculty question "what if it breaks after a minute?") | Done, 6 tests, unit-tested only | `docksentinel incidents` |
| **FastAPI dashboard** (cards, chart, incident list and detail) | Done, 3 tests | `docksentinel dashboard` |
| **`docksentinel init`** (analyzer + Jinja2 generator, Node and Python) | Done, 6 tests. Generated files built and ran on kind | `docksentinel init cli/examples/sample-node-app --dry-run` |
| **Ansible + k3s** (`ansible/`, 3 roles) | Written and syntax-checked. **Not run on a VM** | `cd ansible && ansible-playbook site.yml --syntax-check` |
| **Evaluation script** (`eval/`) | Done and run, see results | `python eval/run_eval.py --summarize eval/results/results.csv` |
| Old plain-Docker prototype | Kept in `legacy/` | |

Tests: 40 passing (`cd controller && pytest -q tests ../cli/tests`).

## Evaluation results (measured, N = 3 per scenario and mode)

```
scenario         mode runs recovered mean TTR (s)  diagnosis
oom              off     3 0/3                  -        n/a
oom              on      3 3/3                3.5        3/3
bad-image        off     3 0/3                  -        n/a
bad-image        on      3 3/3                4.2        3/3
crash-release    off     3 0/3                  -        n/a
crash-release    on      3 3/3                6.2        3/3
missing-secret   off     3 0/3                  -        n/a
missing-secret   on      3 0/3                  -        3/3
leak             off     3 0/3                  -        n/a
leak             on      3 0/3                  -        3/3

Diagnosis accuracy (DockSentinel runs): 15/15 = 100%
Recovery = Deployment fully healthy and stable for 10s; 'recovered 0/N' means it never happened within the timeout.
```

How to read it:
- **off** = plain Kubernetes (controller ignores the app). It never recovered any of the 15 injected failures: it keeps restarting or retrying, and never fixes or explains.
- **on** = DockSentinel. It recovered all 9 fixable failures (oom, bad-image, crash-release) and diagnosed all 15 runs correctly.
- `missing-secret` and `leak` are **not meant** to be auto-fixed. "0/3 recovered" is correct there: the controller reported the cause (the leak runs raised memory twice, then stopped and reported "likely memory leak").
- Time to recovery is the time until the Deployment is healthy again, measured by polling every ~2 s, so the values have about +/-2 s resolution (that is why they look so similar). It does **not** include the controller's own 30 s verification afterwards.

Honest caveats for the review: the failures are the same ones the rules were written for, so 100% diagnosis
accuracy shows the rules work on known failures, not that unknown failures are handled. N = 3 per cell on a
single kind cluster. Raw data: `eval/results/results.csv`, log: `eval/results/run.log`.

## Demo script (about 8 minutes)

Before the review: `kubectl config current-context` must say `kind-docksentinel`;
`source ~/.docksentinel.env`; `cd controller && source .venv/bin/activate`.

1. **The problem (1 min).** `./demo/demo.sh reset`, then break something without DockSentinel:
   `kubectl -n demo label deploy memory-app docksentinel.io/enabled-` then
   `./demo/demo.sh break oom`. Show `kubectl -n demo get pods`: `CrashLoopBackOff`, and
   Kubernetes never fixes it or says why. Restore: `./demo/demo.sh reset`.
2. **Self-healing (2 min).** Terminal 1: `kubectl -n docksentinel logs -f deploy/docksentinel`.
   Terminal 2: `./demo/demo.sh break oom`, then `./demo/demo.sh break bad-image`.
   Point out: plain-English cause, the action, "healthy for 30 s".
   Telegram on your phone gets the same message.
3. **Safe by design (1 min).** `./demo/demo.sh break missing-secret`: it names the missing Secret
   and does **not** guess a fix.
4. **Dashboard (1 min).** Copy the in-cluster database out, then open it:
   `kubectl -n docksentinel cp deploy/docksentinel:/data/docksentinel.db /tmp/ds.db`
   (if `cp` fails because the image has no `tar`, run `docksentinel watch -n demo` locally instead)
   `docksentinel --db /tmp/ds.db dashboard` -> http://127.0.0.1:8080
5. **Probation (30 s).** Open `docksentinel incidents`; explain the `unstable` / `after #N` columns.
6. **Generator (1 min).** `cp -r ../cli/examples/sample-node-app /tmp/app && docksentinel init /tmp/app`,
   show `cat /tmp/app/k8s/deployment.yaml` (opt-in label, probe, limits).
7. **Evaluation (1 min).** `python ../eval/run_eval.py --summarize ../eval/results/results.csv`.

Fallback if the cluster misbehaves: `docksentinel diagnose` works offline on saved evidence
in `k8s-lab/evidence/`, and the dashboard works from any `.db` file.

## What is left

- **Run the Ansible playbook on a real VM** (Multipass needs `sudo snap install multipass`).
  Until then, say "written and syntax-checked", not "tested".
- Reusable GitHub Action (`action/`); not started.
- Controller memory and idle CPU for the evaluation (kind has no metrics-server);
  stable-after-probation rate; Docker restart-policy baseline.
- Larger N, more apps; the current evaluation is 3 runs on 3 small demo apps.
- In-cluster incident database lives in the pod (`emptyDir`); add a PersistentVolume.
- Telegram Secret is not yet created in the kind cluster (Ansible creates it on the VM).
- Dashboard has no login; put it behind a reverse proxy before exposing it.
- Push the branch (you push; nothing has been pushed from these sessions) and write the report.

## Known limitations (state honestly)

Rules cover known failure types only. The controller needs cluster-wide read access.
It is not a replacement for full observability platforms. TTR in the evaluation counts from
injection until the Deployment is healthy again; the controller's own 30 s verification
and 10 min probation come on top.
