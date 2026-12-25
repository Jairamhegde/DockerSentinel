"""Monitor one Docker event stream through a private OpenSSH socket forward."""

import subprocess
import tempfile
import time
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from threading import Event

import docker

from sentinel import hosts
from sentinel.monitoring import collector, tracker
from sentinel.storage import store


@contextmanager
def tunnel(host):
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
                    time.sleep(0.1)
                yield "unix://" + str(socket)
            finally:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()


def monitor(client, host, show, stop):
    host_id = host["id"]

    def problem(trigger, evidence):
        findings = tracker.diagnose_with_history(evidence, host_id=host_id)
        ticket, fresh = store.save_diagnosis(trigger, evidence, findings, host_id=host_id)
        if fresh:
            message = f"[{host['name']}] Ticket #{ticket}: {evidence['name']} {trigger}"
            store.save_event("ticket", "diagnosis", message, host_id=host_id)
            print(message, flush=True)
            show(ticket, datetime.now().strftime("%H:%M:%S"), trigger, evidence, findings)

    def started(container_id):
        tracker.record_start(client, container_id, host_id=host_id)

    def exited(container_id, code):
        tracker.record_exit(container_id, code, host_id=host_id)

    client.ping()
    tracker.record_running_containers(client, host_id=host_id)
    print(f"Watching {host['name']} over SSH (monitor only). Ctrl+C to stop.", flush=True)
    collector.watch_events(client, problem, started, exited, stop)
    if not stop.is_set():
        raise OSError("Docker event stream ended.")


def watch(name, show):
    with closing(store.connect()) as db:
        host = db.execute("SELECT * FROM hosts WHERE name = ?", (name,)).fetchone()
    if host is None:
        raise SystemExit("Unknown machine. Run sentinel host list.")
    stop = Event()
    delay = 30
    offline = False
    while not stop.is_set():
        try:
            with tunnel(host) as endpoint, closing(docker.DockerClient(base_url=endpoint, timeout=15)) as client:
                client.ping()
                if offline:
                    message = f"{name} is back online."
                    store.save_event("info", "ssh", message, host_id=host["id"])
                    print(message, flush=True)
                offline = False
                delay = 30
                monitor(client, host, show, stop)
        except (OSError, docker.errors.DockerException) as error:
            if not offline:
                message = f"{name} unreachable ({type(error).__name__}). Retrying in {delay}s."
                store.save_event("warning", "ssh", message, host_id=host["id"])
                print(message, flush=True)
                offline = True
            stop.wait(delay)
            delay = min(delay * 2, 300)
