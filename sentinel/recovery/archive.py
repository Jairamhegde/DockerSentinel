"""
Keep the failed container instead of deleting it: before a rollback it is stopped and renamed "<name>-failed-<time>"
so its filesystem and logs can still be inspected. Never blocks a recovery (problems come back as messages), Compose
containers are not renamed, only the newest KEEP_ARCHIVED are kept, and restore() undoes it if the rollback fails.
"""

from sentinel.monitoring import naming

KEEP_ARCHIVED = 3
STOP_TIMEOUT_SECONDS = 10
MAX_NAME_TRIES = 5


def is_compose_managed(attrs):
    """
    True when `attrs` (docker inspect) belongs to a Docker Compose service.
    """
    labels = (attrs.get("Config") or {}).get("Labels") or {}
    return bool(labels.get("com.docker.compose.project")) and bool(labels.get("com.docker.compose.service"))


def archive_container(client, name, now=None, keep=KEEP_ARCHIVED, marker="failed"):
    """
    Stop the container `name` and rename it (marker "failed": kept after a rollback; "previous": replaced by a new image).
    Returns (kept, message): kept is {"name", "original", "policy"} or None when not kept. Never raises.
    """
    try:
        container = client.containers.get(name)
    except Exception as error:
        return None, "could not look at " + name + " (" + type(error).__name__ + ")"

    attrs = container.attrs
    if is_compose_managed(attrs):
        return None, name + " belongs to Docker Compose, so it was not renamed"

    policy = dict((attrs.get("HostConfig") or {}).get("RestartPolicy") or {"Name": "no"})

    try:
        # First: make sure Docker can never start it again on its own.
        container.update(restart_policy={"Name": "no"})
        container.reload()
        if container.status not in ("exited", "created", "dead"):
            container.stop(timeout=STOP_TIMEOUT_SECONDS)
        new_name = rename_free(client, container, name, now, marker)
    except Exception as error:
        restore_policy(container, policy)
        return None, "could not keep " + name + " (" + type(error).__name__ + ": " + str(error)[:120] + ")"

    removed = prune_old(client, name, keep, marker)
    what = "failed container" if marker == "failed" else "previous container"
    message = "kept the " + what + " as " + new_name
    if removed:
        message += " (removed " + str(removed) + " older one" + ("s" if removed > 1 else "") + ")"
    return {"name": new_name, "original": name, "policy": policy}, message


def rename_free(client, container, name, now, marker="failed"):
    """
    Rename `container` to the first free archive name (a number is added when
    two rollbacks happen in the same second). Returns the name used.
    """
    last_error = None
    for suffix in range(MAX_NAME_TRIES):
        candidate = naming.archive_name(name, now, suffix + 1, marker)
        try:
            container.rename(candidate)
            return candidate
        except Exception as error:      # most likely: that name already exists
            last_error = error
    raise last_error


def prune_old(client, owner, keep, marker="failed"):
    """
    Remove the oldest kept containers of `owner` so at most `keep` remain.
    Only containers whose name is exactly "<owner>-<marker>-<stamp>" are touched,
    and only if they are stopped. Returns how many were removed.
    """
    try:
        found = client.containers.list(all=True, filters={"name": owner + "-" + marker + "-"})
    except Exception:
        return 0

    mine = [item for item in found
            if naming.archive_owner(item.name) == owner and naming.archive_marker(item.name) == marker]
    mine.sort(key=lambda item: item.name, reverse=True)     # newest first (the stamp sorts as text)

    removed = 0
    for old in mine[keep:]:
        try:
            if old.status in ("exited", "created", "dead"):
                old.remove()
                removed += 1
        except Exception:
            continue
    return removed


def restore_policy(container, policy):
    """
    Put the restart policy back (best effort). Used when keeping the container failed halfway.
    """
    try:
        container.update(restart_policy=policy)
    except Exception:
        pass


def restore(client, kept):
    """
    Undo archive_container() after a failed rollback: give the container its
    original name and restart policy back, if the name is still free.
    Returns a message. Never raises.
    """
    original = kept["original"]
    try:
        client.containers.get(original)
        return "the name " + original + " is already in use, so " + kept["name"] + " stays as it is"
    except Exception:
        pass    # not found: the name is free

    try:
        container = client.containers.get(kept["name"])
        container.rename(original)
        restore_policy(container, kept["policy"])
        return "put the failed container back as " + original
    except Exception as error:
        return "could not put " + kept["name"] + " back as " + original + " (" + type(error).__name__ + ")"
