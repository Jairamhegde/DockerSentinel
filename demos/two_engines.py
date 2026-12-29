"""Run from the checkout with python -m demos.two_engines HOST_A HOST_B."""

import argparse
import os
import signal
import subprocess
import sys
import time
import uuid
from contextlib import ExitStack, closing
from tempfile import TemporaryFile
from threading import Event

import docker

from sentinel.remote import tunnel
from sentinel.storage import store


def verify(machines, clients, image, watcher):
    name = "sentinelcheck-" + uuid.uuid4().hex[:10]
    for client, code in zip(clients, (1, 2)):
        client.containers.run(image, ["sh", "-c", f"sleep 3; exit {code}"],
                              name=name, network_disabled=True, auto_remove=True, detach=True)
    expected = {machine["id"]: code for machine, code in zip(machines, (1, 2))}
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if watcher.poll() is not None:
            raise SystemExit("Watcher exited early.")
        with closing(store.connect()) as db:
            rows = db.execute("SELECT host_id, exit_code FROM diagnoses WHERE container_name = ?", (name,)).fetchall()
        if len(rows) >= 2:
            if len(rows) != 2 or dict(rows) != expected:
                raise SystemExit("Unexpected ticket routing. Check history for " + name)
            print(f"PASS: {name} recorded exit 1 on {machines[0]['name']} and exit 2 on {machines[1]['name']}.")
            return
        time.sleep(0.5)
    raise SystemExit("Timed out waiting for both tickets for " + name)


def main():
    parser = argparse.ArgumentParser(description="Create one disposable crash on each registered Docker Engine.")
    parser.add_argument("names", nargs=2)
    args = parser.parse_args()
    with closing(store.connect()) as db:
        machines = [db.execute("SELECT * FROM hosts WHERE name = ?", (name,)).fetchone()
                    for name in args.names]
    if None in machines:
        raise SystemExit("Register both machines first with sentinel host add.")

    with ExitStack() as stack:
        clients = []
        for machine in machines:
            endpoint = stack.enter_context(tunnel(machine, Event()))
            client = stack.enter_context(closing(docker.DockerClient(base_url=endpoint, timeout=20)))
            clients.append(client)
        identities = [client.info()["ID"] for client in clients]
        if not all(identities) or identities[0] == identities[1]:
            raise SystemExit("Choose two distinct Docker Engines. Both connections must have unique IDs.")
        image = "alpine:3.21"
        for client in clients:
            try:
                client.images.get(image)
            except docker.errors.ImageNotFound:
                raise SystemExit(f"Run docker pull {image} on both machines before the demo.")

        command = [sys.executable, "-m", "sentinel", "watch"]
        for machine in machines:
            command.extend(["--host", machine["name"]])
        output = stack.enter_context(TemporaryFile())
        with subprocess.Popen(command, stdout=output, start_new_session=True) as watcher:
            try:
                pending = set(identities)
                deadline = time.monotonic() + 45
                offset = 0
                while pending:
                    if watcher.poll() is not None or time.monotonic() >= deadline:
                        raise SystemExit("Both streams must open within 45 seconds. Check sentinel host test.")
                    line = os.pread(output.fileno(), 4096, offset).partition(b"\n")
                    if not line[1]:
                        time.sleep(0.1)
                        continue
                    offset += len(line[0]) + 1
                    message = line[0].decode(errors="replace")
                    print(message, flush=True)
                    if message.startswith("Watching "):
                        pending.discard(message.partition("Engine: ")[2].rstrip("."))
                verify(machines, clients, image, watcher)
            finally:
                if watcher.poll() is None:
                    watcher.send_signal(signal.SIGINT)
                    try:
                        watcher.wait(timeout=7)
                    except subprocess.TimeoutExpired:
                        watcher.kill()


if __name__ == "__main__":
    main()
