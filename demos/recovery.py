"""Verify GUI restart routing with disposable same-name containers on two SSH machines."""

import argparse
import uuid
from contextlib import ExitStack, closing
from threading import Event

import docker

from sentinel.interface.api import ApiServer
from sentinel.remote import tunnel
from sentinel.storage import store


def verify(machines, clients, identities, image):
    name = "restartcheck-" + uuid.uuid4().hex[:10]
    with ExitStack() as cleanup:
        examples = []
        for client in clients:
            item = client.containers.create(image, ["sh", "-c", "if [ -e /once ]; then exec sleep 90; fi; touch /once; exit 1"],
                                            name=name, network_disabled=True)
            cleanup.callback(item.remove, force=True, v=True)
            examples.append(item)
            item.start()
            if item.wait(timeout=15)["StatusCode"] != 1:
                raise SystemExit("Unexpected demo exit. Check the Alpine image.")

        control, target = examples
        before = control.attrs["Id"]
        machine = machines[1]
        body = dict(machine=machine["id"], name=machine["name"], engine=identities[1],
                    container=name, id=target.id)
        server = ApiServer(None)
        server.dispatch("POST", "/api/remote/restart", {}, body)
        target.reload()
        control.reload()
        if target.status != "running" or control.id != before or control.status != "exited":
            raise SystemExit("Unexpected container state after restart.")
        for index, host in enumerate(machines):
            records = [row for row in store.load_actions(host_id=host["id"]) if row["container"] == name]
            if len(records) != index or (records and records[0]["result"] != "recovered"):
                raise SystemExit("Unexpected recovery history for " + name)
        print(f"PASS: {name} stayed stopped on {machines[0]['name']} and recovered on {machine['name']}.")


def main():
    parser = argparse.ArgumentParser(description="Check recovery on the second of two distinct Docker Engines.")
    parser.add_argument("names", nargs=2)
    args = parser.parse_args()
    with closing(store.connect()) as db:
        machines = [db.execute("SELECT * FROM hosts WHERE name = ?", (name,)).fetchone() for name in args.names]
    if None in machines:
        raise SystemExit("Register both SSH machines first.")

    with ExitStack() as stack:
        clients = []
        for machine in machines:
            endpoint = stack.enter_context(tunnel(machine, Event()))
            clients.append(stack.enter_context(closing(docker.DockerClient(base_url=endpoint, timeout=15))))
        identities = [client.info()["ID"] for client in clients]
        if not all(identities) or identities[0] == identities[1]:
            raise SystemExit("Choose two distinct Docker Engines.")
        image = "alpine:3.21"
        for client in clients:
            try:
                client.images.get(image)
            except docker.errors.ImageNotFound:
                raise SystemExit(f"Run docker pull {image} on both machines first.")
        verify(machines, clients, identities, image)


if __name__ == "__main__":
    main()
