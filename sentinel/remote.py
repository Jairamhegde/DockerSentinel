"""Monitor independent Docker event streams over private SSH socket forwards."""

import subprocess
import tempfile
import time
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from threading import Event, Lock, Thread

import docker

from requests.exceptions import RequestException

from sentinel.monitoring import collector, tracker
from sentinel.storage import store
from sentinel.recovery.remote import restart


@contextmanager
def tunnel(host, stop):
    with tempfile.TemporaryDirectory(prefix="sentinel-", dir="/tmp") as directory:
        socket = Path(directory) / "docker.sock"
        command = [
            "ssh", "-NT", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=8",
            "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=2",
            "-o", "ControlPath=none", "-L", f"{socket}:/var/run/docker.sock",
            "-p", str(host["port"]), "-l", host["username"], host["address"],
        ]
        with subprocess.Popen(command, stdin=subprocess.DEVNULL) as process:
            try:
                deadline = time.monotonic() + 12
                while not socket.is_socket():
                    if process.poll() is not None or time.monotonic() >= deadline:
                        raise OSError("SSH socket forwarding failed. Run sentinel host test " + host["name"])
                    if stop.wait(0.1):
                        raise OSError("Stopping SSH connection")
                yield "unix://" + str(socket)
            finally:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()


def monitor(client, host, show, stop, on_ready=None, session=None):
    host_id = host["id"]

    def problem(trigger, evidence):
        findings = tracker.diagnose_with_history(evidence, host_id=host_id)
        ticket, fresh = store.save_diagnosis(trigger, evidence, findings, host_id=host_id)
        if fresh:
            message = f"[{host['name']}] Ticket #{ticket}: {evidence['name']} {trigger}"
            store.save_event("ticket", "diagnosis", message, host_id=host_id)
            print(message, flush=True)
            if session and trigger == "crashed" and evidence["status"] == "exited":
                session.recover(client, evidence)
            show(ticket, datetime.now().strftime("%H:%M:%S"), trigger, evidence, findings)

    def started(container_id):
        tracker.record_start(client, container_id, host_id=host_id)

    def exited(container_id, code):
        tracker.record_exit(container_id, code, host_id=host_id)

    engine_id = client.info()["ID"]

    if session and engine_id != session.engine:
        raise OSError("Docker Engine identity changed.")

    finished = Event()

    def scan():
        while not finished.wait(collector.SCAN_INTERVAL):
            if stop.is_set():
                return
            try:
                tracker.promote_candidates(client, host_id=host_id)
                collector.check_failed_starts(client, problem)
            except (OSError, docker.errors.DockerException, RequestException) as error:
                if not stop.is_set() and not finished.is_set():
                    store.save_event("warning", "scan", f"Remote scan failed ({type(error).__name__}).",
                                     host_id=host_id)
                continue

    scanner = Thread(target=scan, name="check-" + host["name"], daemon=True)

    def ready():
        scanner.start()
        if on_ready:
            on_ready()
        print(f"Watching {host['name']} over SSH. Engine: {engine_id}. Ctrl+C to stop.", flush=True)

    tracker.record_running_containers(client, host_id=host_id)
    try:
        collector.watch_events(client, problem, started, exited, stop, on_ready=ready)
    finally:
        finished.set()
        if scanner.is_alive():
            scanner.join(timeout=1)
    if not stop.is_set():
        raise OSError("Docker event stream ended.")


def watch_many(names, show):
    machines = {}
    with closing(store.connect()) as db:
        for name in names:
            if name.lower() == "local":
                raise SystemExit("Use registered SSH machines together. Run local monitoring separately.")
            host = db.execute("SELECT * FROM hosts WHERE name = ?", (name,)).fetchone()
            if host is None:
                raise SystemExit(f"Unknown machine: {name}. Run sentinel host list.")
            machines[host["id"]] = host

    stop = Event()
    output = Lock()

    def display(*args):
        with output:
            show(*args)

    failures = []

    def supervise(host):
        try:
            watch(host, display, stop)
        except Exception as error:
            message = f"Watcher for {host['name']} stopped ({type(error).__name__})."
            print(message, flush=True)
            failures.append(message)

    workers = []
    try:
        for host in machines.values():
            worker = Thread(target=supervise, args=(host,), name=host["name"], daemon=True)
            worker.start()
            workers.append(worker)
        while any(worker.is_alive() for worker in workers):
            stop.wait(0.5)
        if failures:
            raise SystemExit(1)
    finally:
        stop.set()
        deadline = time.monotonic() + 5
        for worker in workers:
            worker.join(max(0, deadline - time.monotonic()))


def watch(host, show, stop, session=None):
    name = host["name"]
    delay = 30
    offline = False

    def connected():
        nonlocal offline, delay
        if session:
            session.status = "watching"
        if offline:
            message = f"{name} is back online."
            store.save_event("info", "ssh", message, host_id=host["id"])
            print(message, flush=True)
        offline = False
        delay = 30

    while not stop.is_set():
        try:
            with tunnel(host, stop) as endpoint, closing(docker.DockerClient(base_url=endpoint, timeout=15)) as client:
                if session:
                    monitor(client, host, show, stop, on_ready=connected, session=session)
                else:
                    monitor(client, host, show, stop, on_ready=connected)
        except (OSError, docker.errors.DockerException, RequestException) as error:
            if stop.is_set():
                return
            if session:
                session.status = "reconnecting"
            if not offline:
                message = f"{name} unreachable ({type(error).__name__}). Retrying in {delay}s."
                store.save_event("warning", "ssh", message, host_id=host["id"])
                print(message, flush=True)
                offline = True
            stop.wait(delay)
            delay = min(delay * 2, 300)


class Session:
    """A GUI-owned watcher. The recovery policy expires with this session."""

    def __init__(self, host, engine, automatic):
        self.host = host
        self.engine = engine
        self.automatic = automatic
        self.attempted = set()
        self.status = "connecting"
        self.stop = Event()
        self.worker = Thread(target=self.run, name="ssh-" + host["name"], daemon=True)

    def run(self):
        try:
            watch(self.host, lambda *args: None, self.stop, session=self)
        except Exception as error:
            store.save_event("error", "ssh", f"Watcher stopped ({type(error).__name__}).",
                             host_id=self.host["id"])
        finally:
            self.status = "stopped"

    def recover(self, client, evidence):
        container_id = evidence["id"]
        if not self.automatic or self.stop.is_set() or container_id in self.attempted:
            return
        self.attempted.add(container_id)
        ok, detail = restart(client, self.host, self.engine, container_id, evidence["name"],
                             crash=evidence, stop=self.stop)
        store.save_event("info" if ok else "warning", "recovery", evidence["name"] + ": " + detail,
                         host_id=self.host["id"])
