#!/usr/bin/env python3
"""Evaluation: inject each failure N times with DockSentinel ON and OFF (plain Kubernetes).

OFF = we remove the `docksentinel.io/enabled` label from the Deployment, so the controller
ignores it and only Kubernetes itself is acting. `demo.sh reset` puts the label back.
ON  = the in-cluster controller is restarted before each run (fresh incident DB and a fresh
retry budget), then its incidents are read back out of the pod for the diagnosis check.

Every number in the CSV is measured: time from injection until the Deployment is fully
healthy AND stays healthy for HEALTHY_HOLD seconds. Nothing is estimated or typed in.

  python eval/run_eval.py --runs 3                 # all scenarios, both modes
  python eval/run_eval.py --runs 1 --scenarios oom # quick try
  python eval/run_eval.py --summarize eval/results/results.csv
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "controller" / "demo" / "demo.sh"
NS = "demo"
HEALTHY_HOLD = 10        # seconds healthy in a row = "recovered"
SETTLE = 40              # seconds the controller needs to learn the last good revision

# scenario -> (deployment, demo.sh name, expected rule, text the incident detail must contain, ON timeout s)
SCENARIOS = {
    "oom":            ("memory-app", "oom",            "out_of_memory",  "",            150),
    "bad-image":      ("web",        "bad-image",      "bad_image",      "",            150),
    "crash-release":  ("web",        "crash-release",  "bad_release",    "",            150),
    "missing-secret": ("api",        "missing-secret", "missing_config", "",            90),
    "leak":           ("memory-app", "leak",           "out_of_memory",  "memory leak", 420),
}
OFF_TIMEOUT = 90

FIELDS = ["scenario", "mode", "run", "recovered", "seconds_to_recovery", "diagnosis_correct",
          "rules_seen", "actions_seen"]


def sh(*cmd: str, check: bool = False, quiet: bool = True) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(cmd)} failed: {r.stderr.strip()}")
    return r.stdout


def kubectl(*args: str, **kw) -> str:
    return sh("kubectl", *args, **kw)


def healthy(dep: str) -> bool:
    """Same definition the controller uses: every replica updated, available and ready."""
    d = json.loads(kubectl("-n", NS, "get", "deploy", dep, "-o", "json") or "{}")
    if not d:
        return False
    st, want = d.get("status", {}), d["spec"]["replicas"]
    return (st.get("observedGeneration", 0) >= d["metadata"]["generation"]
            and st.get("updatedReplicas", 0) == want and st.get("readyReplicas", 0) == want
            and st.get("availableReplicas", 0) == want and st.get("replicas", 0) == want)


def controller_incidents() -> list[dict]:
    code = ("import sqlite3,json;c=sqlite3.connect('/data/docksentinel.db');c.row_factory=sqlite3.Row;"
            "print(json.dumps([dict(r) for r in c.execute('select rule,action,status,detail from incidents order by id')]))")
    out = kubectl("-n", "docksentinel", "exec", "deploy/docksentinel", "--", "python", "-c", code)
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return []


def prepare(mode: str, dep: str) -> None:
    sh(str(DEMO), "reset")
    if mode == "on":
        kubectl("-n", "docksentinel", "rollout", "restart", "deploy/docksentinel")
        kubectl("-n", "docksentinel", "rollout", "status", "deploy/docksentinel", "--timeout=90s")
    else:
        kubectl("-n", NS, "label", "deploy", dep, "docksentinel.io/enabled-")
    time.sleep(SETTLE)
    # Reset can leave a rollout in flight; make sure we start from a healthy app.
    for _ in range(30):
        if healthy(dep):
            return
        time.sleep(2)
    raise RuntimeError(f"{dep} not healthy before injection")


def one_run(scenario: str, mode: str, run: int) -> dict:
    dep, demo_name, want_rule, want_text, on_timeout = SCENARIOS[scenario]
    prepare(mode, dep)
    timeout = on_timeout if mode == "on" else OFF_TIMEOUT
    sh(str(DEMO), "break", demo_name)
    start = time.monotonic()
    saw_unhealthy, healthy_since, recovered_at = False, None, None
    while time.monotonic() - start < timeout:
        ok = healthy(dep)
        if not ok:
            saw_unhealthy, healthy_since = True, None
        elif saw_unhealthy:               # ignore the instant before Kubernetes notices the change
            healthy_since = healthy_since or time.monotonic()
            if time.monotonic() - healthy_since >= HEALTHY_HOLD:
                recovered_at = healthy_since - start
                break
        time.sleep(2)
    incidents = controller_incidents() if mode == "on" else []
    # The controller writes its incident only AFTER its own verification window (30 s), so
    # after a recovery we wait for that record before judging the diagnosis.
    if mode == "on" and recovered_at is not None:
        wait_until = time.monotonic() + 90
        while not incidents and time.monotonic() < wait_until:
            time.sleep(5)
            incidents = controller_incidents()
    rules = [i["rule"] for i in incidents]
    correct = ""
    if mode == "on":
        correct = any(i["rule"] == want_rule and want_text in (i["detail"] or "") for i in incidents)
    return {"scenario": scenario, "mode": mode, "run": run,
            "recovered": recovered_at is not None,
            "seconds_to_recovery": round(recovered_at, 1) if recovered_at is not None else "",
            "diagnosis_correct": correct, "rules_seen": "|".join(dict.fromkeys(rules)),
            "actions_seen": "|".join(dict.fromkeys(f"{i['action']}:{i['status']}" for i in incidents))}


def summarize(path: Path) -> str:
    rows = list(csv.DictReader(path.open()))
    lines = [f"{'scenario':16} {'mode':4} {'runs':>4} {'recovered':>9} {'mean TTR (s)':>12} {'diagnosis':>10}"]
    for sc in SCENARIOS:
        for mode in ("off", "on"):
            rs = [r for r in rows if r["scenario"] == sc and r["mode"] == mode]
            if not rs:
                continue
            rec = [r for r in rs if r["recovered"] == "True"]
            ttr = [float(r["seconds_to_recovery"]) for r in rec]
            diag = f"{sum(r['diagnosis_correct'] == 'True' for r in rs)}/{len(rs)}" if mode == "on" else "n/a"
            lines.append(f"{sc:16} {mode:4} {len(rs):>4} {len(rec)}/{len(rs):<7} "
                         f"{(f'{statistics.mean(ttr):.1f}' if ttr else '-'):>12} {diag:>10}")
    on = [r for r in rows if r["mode"] == "on"]
    if on:
        ok = sum(r["diagnosis_correct"] == "True" for r in on)
        lines.append(f"\nDiagnosis accuracy (DockSentinel runs): {ok}/{len(on)} = {100 * ok / len(on):.0f}%")
    lines.append("Recovery = Deployment fully healthy and stable for "
                 f"{HEALTHY_HOLD}s; 'recovered 0/N' means it never happened within the timeout.")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--scenarios", nargs="*", default=list(SCENARIOS), choices=list(SCENARIOS))
    ap.add_argument("--out", default=str(ROOT / "eval" / "results" / "results.csv"))
    ap.add_argument("--summarize", metavar="CSV", help="only print the summary table of a CSV")
    args = ap.parse_args()
    if args.summarize:
        print(summarize(Path(args.summarize)))
        return 0

    ctx = kubectl("config", "current-context").strip()
    print(f"cluster context: {ctx}")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    new = not out.exists()
    with out.open("a", newline="") as fh:
        w = csv.DictWriter(fh, FIELDS)
        if new:
            w.writeheader()
        for sc in args.scenarios:
            for run in range(1, args.runs + 1):
                for mode in ("off", "on"):
                    print(f"[{sc}] run {run} mode={mode} ...", flush=True)
                    row = one_run(sc, mode, run)
                    w.writerow(row); fh.flush()
                    print(f"    -> recovered={row['recovered']} ttr={row['seconds_to_recovery']}s "
                          f"diagnosis={row['diagnosis_correct']}", flush=True)
    sh(str(DEMO), "reset")      # leave the cluster healthy
    print("\n" + summarize(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
