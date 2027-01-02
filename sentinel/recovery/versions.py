"""List previously recorded good image versions for a container and roll back safely to any chosen one."""

import time

import docker

from sentinel.diagnosis import changes
from sentinel.monitoring import collector
from sentinel.recovery import archive, preflight
from sentinel.storage import store


TEST_WAIT_SECONDS = 10
VERIFY_SECONDS = 4


def verify_running(client, name, sleep=time.sleep):
    """Observe the replaced container for VERIFY_SECONDS and return (ok, note)."""
    started = None
    for second in range(VERIFY_SECONDS + 1):
        if second:
            sleep(1)
        try:
            container = client.containers.get(name)
            state = container.attrs["State"]
        except docker.errors.NotFound:
            return False, "Container disappeared during verification."
        if state.get("Status") != "running":
            return False, f"Container is {state.get('Status')} (exit {state.get('ExitCode')})."
        if second and started != state.get("StartedAt"):
            return False, "Container restarted again during verification."
        started = state.get("StartedAt")
    health = (state.get("Health") or {}).get("Status")
    if health and health != "healthy":
        return False, f"Running, but health is {health}. Check again before retrying."
    return True, f"Running for {VERIFY_SECONDS} seconds." + (" Health check passed." if health else "")


def list_versions(client, name, *, host_id="local"):
    """
    Return all distinct recorded good image versions for container `name` on `host_id`,
    annotated with live Docker availability, diff count, and similarity against the current container.
    Read-only: never modifies images or containers.
    """
    container = client.containers.get(name)
    attrs = container.attrs
    app_key = changes.app_key(attrs)
    current_image_id = attrs["Image"]
    current_snap = changes.flatten(attrs, collector.get_build_steps(client, current_image_id))

    items = []
    for entry in store.list_good_snapshots(app_key, host_id=host_id):
        image_id = entry["image_id"]
        try:
            client.images.get(image_id)
            available = True
        except docker.errors.ImageNotFound:
            available = False
        except docker.errors.APIError:
            available = False

        diffs = changes.remove_rebuild_noise(changes.compare(entry["data"], current_snap))
        match = changes.similarity(entry["data"], current_snap)
        items.append({
            "image_id": image_id,
            "image": entry["image"],
            "command": entry["command"],
            "entrypoint": entry["entrypoint"],
            "taken_at": entry["taken_at"],
            "first_seen": entry["first_seen"],
            "runs": entry["runs"],
            "available": available,
            "current": image_id == current_image_id,
            "match": match,
            "change_count": len(diffs),
            "changes": [changes.describe(diff) for diff in diffs[:3]],
        })

    return {
        "container": container.name,
        "container_id": container.id,
        "app_key": app_key,
        "current_image": (attrs.get("Config") or {}).get("Image", ""),
        "current_image_id": current_image_id,
        "compose": archive.is_compose_managed(attrs),
        "keep_limit": store.keep_good_versions(),
        "versions": items,
    }


def rollback_to_version(client, host_id, name, image_id, *, expected_engine="", expected_container_id="",
                        test_first=True, docker_host=None, sleep=time.sleep, test_wait=TEST_WAIT_SECONDS):
    """
    Roll back `name` to a previously recorded good `image_id` for that app on `host_id`.
    Returns (ok, http_status, message). Keeps the current container quarantined as <name>-previous-<time>.
    """
    if host_id != "local":
        if not docker_host:
            return False, 503, "SSH tunnel unavailable."
        if not expected_engine or client.info().get("ID") != expected_engine:
            return False, 409, "Docker Engine changed. Refresh and confirm the destination again."

    try:
        container = client.containers.get(name)
        attrs = container.attrs
    except docker.errors.NotFound:
        return False, 404, f"Container '{name}' no longer exists."

    if expected_container_id and (container.id != expected_container_id or container.name != name):
        return False, 409, "Container identity changed. Refresh the list."

    if archive.is_compose_managed(attrs):
        return False, 409, (f"{name} is managed by Docker Compose. Change the image in your compose file and run "
                            "'docker compose up -d' instead.")

    app_key = changes.app_key(attrs)
    allowed = {item["image_id"]: item for item in store.list_good_snapshots(app_key, host_id=host_id)}
    if image_id not in allowed:
        return False, 400, "Choose one of this container's recorded good versions."

    if image_id == attrs["Image"]:
        return False, 409, "That version is already running."

    try:
        client.images.get(image_id)
    except docker.errors.ImageNotFound:
        return False, 409, "That image is no longer on this machine, so it cannot be rolled back to."

    short = image_id.split(":")[-1][:12]
    if test_first:
        try:
            old_config = client.images.get(attrs["Image"]).attrs.get("Config") or {}
        except docker.errors.ImageNotFound:
            old_config = {}
        settings = preflight.candidate_settings(attrs, old_config)
        result = preflight.run_candidate(client, image_id, settings, test_wait, base=name, sleep=sleep)
        if result["error"] or not result["passed"]:
            detail = f"Manual rollback test to {short} failed: {result['reason']}"
            store.save_action(name, "rollback", "failed", attempt=1, detail=detail, host_id=host_id)
            store.save_event("warning", "rollback", f"{name}: {detail}", host_id=host_id)
            return False, 409, f"Test copy failed ({result['reason']}). Nothing was changed."

    ok, message = preflight.replace_container(client, name, image_id, docker_host=docker_host)
    if not ok:
        store.save_action(name, "rollback", "failed", attempt=1,
                          detail=f"Manual rollback to {short}: {message}", host_id=host_id)
        store.save_event("warning", "rollback", f"{name}: {message}", host_id=host_id)
        return False, 409, message

    stable, note = verify_running(client, name, sleep=sleep)
    detail = f"Manual rollback to {short}: {note}"
    store.save_action(name, "rollback", "recovered" if stable else "failed", attempt=1,
                      detail=detail, host_id=host_id)
    store.save_event("info" if stable else "warning", "rollback", f"{name}: {detail}", host_id=host_id)
    if not stable:
        return False, 409, f"Rolled back to {short}, but {note} {message}"
    return True, 200, f"Rolled back {name} to {short}. {note}"
