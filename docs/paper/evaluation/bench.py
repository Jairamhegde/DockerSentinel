"""Repeat live_test.py scenarios N times with timestamps, then the restart-policy baseline."""
import json
import os
import subprocess
import sys
import threading
import time

SCRATCH = os.path.dirname(os.path.abspath(__file__))
ROOT = "/run/media/jairam/New Volume/DockerSentinel"
OUT = os.path.join(SCRATCH, "results")
os.makedirs(OUT, exist_ok=True)
os.environ["WEBHOOK_URL"] = ""          # never send benchmark alerts outside
os.environ["SENTINEL_DESKTOP"] = "0"
os.environ["SENTINEL_DB"] = os.path.join(OUT, "bootstrap", "s.db")
sys.path.insert(0, ROOT)
os.chdir(ROOT)

import docker  # noqa: E402
import live_test as lt  # noqa: E402

N = int(sys.argv[1]) if len(sys.argv) > 1 else 10
client = docker.from_env()


class Timed(lt.SentinelProcess):
    def read(self):
        for line in self.process.stdout:
            line = line.rstrip("\n")
            self.log.write("%.3f %s\n" % (time.time(), line))
            self.log.flush()
            with self.lock:
                self.lines.append(line)
                self.stamps.append(time.time())


def first(sentinel, texts, since):
    with sentinel.lock:
        for line, stamp in zip(sentinel.lines[since:], sentinel.stamps[since:]):
            if all(t in line for t in texts):
                return stamp
    return None


class Recorded(lt.Scenario):
    def run_container(self, name, command, image="alpine", **options):
        self.remove(name)
        self.started = time.time()
        self.name = name
        return super().run_container(name, command, image, **options)


def proc_usage(pid):
    with open("/proc/%d/stat" % pid) as f:
        parts = f.read().rsplit(")", 1)[1].split()
    cpu = (int(parts[11]) + int(parts[12])) / os.sysconf("SC_CLK_TCK")
    with open("/proc/%d/status" % pid) as f:
        rss = next(int(x.split()[1]) for x in f if x.startswith("VmRSS"))
    return cpu, rss / 1024


def remove_good_tags():
    for image in client.images.list():
        for tag in image.tags:
            if tag.startswith("sentinel-good:name-st-"):
                client.images.remove(tag, force=True)


def save(name, data):
    with open(os.path.join(OUT, name), "w") as f:
        json.dump(data, f, indent=1)


def sentinel_trials():
    results = []
    for trial in range(1, N + 1):
        lt.RUN_ID = "%s-%02d" % (time.strftime("%H%M%S"), trial)
        folder = os.path.join(OUT, "trial%02d" % trial)
        os.makedirs(folder, exist_ok=True)
        os.environ["SENTINEL_DB"] = os.path.join(folder, "s.db")
        lt.LOG_FILE = os.path.join(folder, "watch.log")
        sentinel = Timed()
        sentinel.stamps = []
        sentinel.start()
        if not sentinel.wait_for(["is watching your containers"], timeout=20):
            raise SystemExit("sentinel did not start")
        # idle overhead: 30 s with no containers
        time.sleep(2)
        cpu0, _ = proc_usage(sentinel.process.pid)
        time.sleep(30)
        cpu1, rss = proc_usage(sentinel.process.pid)
        record = {"trial": trial, "idle_cpu_percent": (cpu1 - cpu0) / 30 * 100, "rss_mb": rss, "scenarios": {}}
        try:
            for name, function in lt.SCENARIOS:
                scenario = Recorded(client, sentinel)
                since = sentinel.count()
                scenario.started, scenario.name = time.time(), None
                begin = time.time()
                try:
                    function(scenario)
                except Exception as error:
                    scenario.check("error: %s" % error, False)
                key = scenario.name or "st-"
                alert = first(sentinel, ["[notify]", key], since)
                recovered = first(sentinel, [key, "recovered"], since)
                gave_up = first(sentinel, [key, "cannot be recovered automatically"], since)
                record["scenarios"][name] = {
                    "checks": scenario.checks,
                    "passed": all(ok for _, ok in scenario.checks),
                    "seconds": time.time() - begin,
                    "to_alert": alert and alert - scenario.started,
                    "to_recovered": recovered and recovered - scenario.started,
                    "to_give_up": gave_up and gave_up - scenario.started,
                }
                # stop one scenario's containers from adding noise to the next
                for c in client.containers.list(all=True, filters={"label": lt.LABEL + "=" + lt.RUN_ID}):
                    c.remove(force=True)
        finally:
            sentinel.stop()
            lt.cleanup(client)
            remove_good_tags()
        results.append(record)
        save("sentinel.json", results)
        print("TRIAL", trial, {k: v["passed"] for k, v in record["scenarios"].items()}, flush=True)


def baseline_trials():
    policy = {"Name": "on-failure", "MaximumRetryCount": 5}
    results = []
    for trial in range(1, N + 1):
        lt.RUN_ID = "base-%s-%02d" % (time.strftime("%H%M%S"), trial)
        s = lt.Scenario(client, None)
        names = {k: "st-%s-%s" % (k, lt.RUN_ID) for k in ("restart", "rollback", "memory", "failagain", "human")}
        labels = {lt.LABEL: lt.RUN_ID}
        tag = "sentinel-live-app:" + lt.RUN_ID
        app = ('if [ ! -f config.txt ]; then echo "Error: config.txt not found"; exit 1; fi\n'
               'echo "app running with $(cat config.txt)"\nsleep 3600\n')
        try:
            lt.build_image(client, tag, {
                "Dockerfile": "FROM alpine\nWORKDIR /app\nCOPY config.txt .\nCOPY app.sh .\nCMD [\"sh\", \"app.sh\"]\n",
                "config.txt": "mode=production\n", "app.sh": app})
            s.run_container(names["rollback"], None, image=tag, restart_policy=policy)
            time.sleep(5)
            lt.build_image(client, tag, {
                "Dockerfile": "FROM alpine\nWORKDIR /app\nCOPY app.sh .\nCMD [\"sh\", \"app.sh\"]\n", "app.sh": app})
            s.run_container(names["rollback"], None, image=tag, restart_policy=policy)
            s.run_container(names["restart"], ["sh", "-c",
                            "if [ ! -f /tmp/started ]; then touch /tmp/started; "
                            "echo 'db:5432 connect: connection refused'; exit 1; fi; echo 'app running'; sleep 3600"],
                            restart_policy=policy)
            s.run_container(names["memory"], ["sh", "-c",
                            "rm -f /dev/shm/data; dd if=/dev/zero of=/dev/shm/data bs=1M count=40 2>/dev/null || exit 1; "
                            "echo 'loaded 40 MB of data'; sleep 3600"],
                            mem_limit="32m", memswap_limit="32m", shm_size="128m", restart_policy=policy)
            s.run_container(names["failagain"], ["sh", "-c", "echo 'api:8080 connect: connection refused'; exit 1"],
                            restart_policy=policy)
            human = client.containers.create("alpine", ["no-such-command"], name=names["human"], labels=labels,
                                             restart_policy=policy)
            try:
                human.start()
            except docker.errors.APIError:
                pass
            time.sleep(75)
            record = {"trial": trial}
            for key, name in names.items():
                c = client.containers.get(name)
                record[key] = {"status": c.status, "restarts": c.attrs["RestartCount"],
                               "oom": c.attrs["State"]["OOMKilled"], "exit": c.attrs["State"]["ExitCode"]}
        finally:
            lt.cleanup(client)
        results.append(record)
        save("baseline.json", results)
        print("BASE", trial, {k: v["status"] for k, v in record.items() if k != "trial"}, flush=True)


sentinel_trials()
baseline_trials()
print("DONE", flush=True)
