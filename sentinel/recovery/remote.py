"""Start an exited container on an explicitly selected Docker Engine."""

import re
import time
from threading import Lock

import docker
from requests.exceptions import RequestException

from sentinel.monitoring import naming
from sentinel.storage import store


_active = set()
_lock = Lock()


def eligible(name, state):
    return state == "exited" and not naming.is_sentinel_made(name)


def restart(client, machine, engine, container_id, name, *, crash=None, stop=None):
    """Use only the supplied client. A stale listing must never restart a running replacement."""
    key = (engine, container_id)
    with _lock:
        if key in _active:
            return False, "A restart is already in progress."
        _active.add(key)
    try:
        try:
            ok, detail = start_and_check(client, engine, container_id, name, crash, stop)
        except docker.errors.NotFound:
            ok, detail = False, "Container disappeared. Refresh the list."
        except (OSError, RequestException, docker.errors.DockerException):
            ok, detail = False, "Could not confirm the outcome. Check the machine before retrying."
        mode = "Automatic" if crash else "Manual"
        store.save_action(name, "restart", "recovered" if ok else "failed", attempt=1,
                          detail=f"{mode}: {detail}", host_id=machine["id"])
        return ok, detail
    finally:
        with _lock:
            _active.discard(key)


def start_and_check(client, engine, container_id, name, crash, stop):
    if not engine or client.info().get("ID") != engine:
        return False, "Docker Engine changed. Refresh and confirm the destination again."
    if not re.fullmatch("[0-9a-f]{64}", container_id):
        return False, "A full Docker container ID is required."
    container = client.containers.get(container_id)
    attrs = container.attrs
    state = attrs["State"]
    if container.id != container_id or container.name != name or not eligible(name, state["Status"]):
        return False, "Container identity or state changed. Refresh the list."
    config = attrs.get("HostConfig") or {}
    if config.get("AutoRemove"):
        return False, "Docker is removing this container."
    if crash:
        if state.get("FinishedAt") != crash["finished_at"] or state.get("ExitCode") in (0, 143):
            return False, "The original crash is no longer current."
        if config.get("RestartPolicy", {}).get("Name") not in (None, "", "no"):
            return False, "Docker already manages restarts for this container."
        if stop.is_set():
            return False, "Monitoring stopped before restart."

    container.start()
    started = None
    for second in range(5):
        if second:
            time.sleep(1)
        container.reload()
        state = container.attrs["State"]
        if state["Status"] != "running":
            return False, f"Container is {state['Status']} (exit {state.get('ExitCode')})."
        if second and started != state.get("StartedAt"):
            return False, "Container restarted again during verification."
        started = state.get("StartedAt")
    health = state.get("Health", {}).get("Status")
    if health and health != "healthy":
        return False, f"Running, but health is {health}. Check again before retrying."
    return True, "Running for four seconds." + (" Health check passed." if health else "")
