# Evaluation: DockSentinel vs plain Kubernetes

```bash
kubectl config use-context kind-docksentinel      # controller must be running in the cluster
python eval/run_eval.py --runs 3                  # ~1 hour: 5 scenarios x 3 runs x 2 modes
python eval/run_eval.py --summarize eval/results/results.csv
```

For every scenario and run it does the same thing twice:

| Mode | How |
|---|---|
| **off** (plain Kubernetes) | removes the `docksentinel.io/enabled` label so the controller ignores the Deployment, injects the failure, waits 90 s |
| **on** (DockSentinel) | restarts the controller (fresh DB and retry budget), injects the failure, waits up to 150 s (420 s for `leak`) |

**Measured:** recovered or not, seconds from injection until the Deployment is fully healthy
and stays healthy for 10 s, and (on-mode) whether the controller's diagnosis matched the
expected rule. Results are appended to `eval/results/results.csv`; nothing is typed in by hand.

Scenarios: `oom`, `bad-image`, `crash-release`, `missing-secret` (never auto-fixed by design:
success there means a *correct report*), `leak` (expected: raises twice, then reports a leak).

**Not measured yet:** stable-after-probation rate, controller memory and idle CPU
(kind has no metrics-server; add one or read cgroup stats), a Docker restart-policy baseline.
**Limits to state honestly:** one small kind cluster, three demo apps, N is small.
