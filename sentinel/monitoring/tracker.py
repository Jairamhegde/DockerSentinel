"""
Keeps the snapshot history up to date. A snapshot starts as "candidate", becomes "good" after 30+ seconds OK
(or exit 0 / 143) and "bad" if it crashes earlier. A failing container is compared with the last "good" one
of the same app.
"""

import os
from datetime import datetime

import re

import docker

from sentinel.diagnosis import changes
from sentinel.monitoring import collector, naming
from sentinel.diagnosis import rules
from sentinel.diagnosis.redact import redact_snapshot
from sentinel.storage import store


# How long a container must run (and be healthy) before its image is trusted as
# the "good" version to roll back to. SENTINEL_STABLE_SECONDS overrides it.
GOOD_AFTER_SECONDS = float(os.environ.get("SENTINEL_STABLE_SECONDS") or 30)


def record_start(client, container_id, *, host_id="local"):
    """
    Called on every "start" event: save the container's settings.
    """
    try:
        container = client.containers.get(container_id)
    except docker.errors.NotFound:
        return

    if naming.is_sentinel_made(container.name):
        return      # a kept or test container is not one of the user's apps

    key = changes.app_key(container.attrs)
    build = collector.get_build_steps(client, container.attrs["Image"])
    data = changes.flatten(container.attrs, build)
    store.save_snapshot(key, container_id, data, host_id=host_id)


def record_exit(container_id, exit_code, *, host_id="local"):
    """
    Called on every "die" event.
    """
    if exit_code == 0 or exit_code == 143:
        store.mark_snapshot(container_id, "good", host_id=host_id)
    else:
        store.mark_snapshot(container_id, "bad", host_id=host_id)


def record_running_containers(client, *, host_id="local"):
    """
    When Sentinel starts, containers that are already running have no
    snapshot yet. Save them as candidates so they can become "good".
    """
    # Only a head start for "what changed": if Docker is slow or a container
    # disappears meanwhile, carry on - watching matters more.
    try:
        containers = client.containers.list(ignore_removed=True)
    except Exception as error:
        print("[tracker] could not list running containers at start (" + type(error).__name__ +
              "); they will be tracked from their next start.")
        return
    for container in containers:
        try:
            record_start(client, container.id, host_id=host_id)
        except Exception as error:
            print("[tracker] skipped " + container.name + " at start (" + type(error).__name__ + ").")


def is_running_well(state):
    """
    Running, and not failing (or still waiting for) its health check.
    """
    if not state["Running"]:
        return False

    if "Health" in state:
        if state["Health"]["Status"] != "healthy":
            return False

    return True


def promote_candidates(client, *, host_id="local", keep_images=None):
    """
    Called every few seconds: candidates that have been running well for
    GOOD_AFTER_SECONDS become "good". Tagging good images stays off for
    read-only remote monitoring unless keep_images=True.
    """
    now = datetime.now()
    if keep_images is None:
        keep_images = host_id == "local"

    for candidate in store.list_candidates(host_id=host_id):
        started = datetime.fromisoformat(candidate["taken_at"])
        age = (now - started).total_seconds()
        if age < GOOD_AFTER_SECONDS:
            continue

        container_id = candidate["container_id"]

        try:
            container = client.containers.get(container_id)
        except docker.errors.NotFound:
            store.mark_snapshot(container_id, "unknown", host_id=host_id)
            continue

        state = container.attrs["State"]

        if is_running_well(state):
            store.mark_snapshot(container_id, "good", host_id=host_id)
            if keep_images:
                keep_good_image(client, candidate["app_key"], container.attrs["Image"], host_id=host_id)
        elif not state["Running"]:
            record_exit(container_id, state["ExitCode"], host_id=host_id)


GOOD_IMAGE_REPOSITORY = "sentinel-good"


def good_image_tag(app_key, image_id=""):
    """
    "name:demo-app" -> "name-demo-app" (or "name-demo-app-4c2723012659" when `image_id` is given).
    Docker tags allow only [A-Za-z0-9_.-] and at most 128 characters.
    """
    tag = re.sub(r"[^A-Za-z0-9_.-]", "-", app_key).strip(".-")[:128] or "app"
    if not image_id:
        return tag
    short = image_id.split(":")[-1][:12]
    suffix = "-" + short
    return (tag[:128 - len(suffix)].strip(".-") or "app") + suffix


def keep_good_image(client, app_key, image_id, *, host_id="local"):
    """
    Tag each good image as sentinel-good:<app>-<short-id> so previous working versions stay available for rollback
    even after the user rebuilds the same tag (Docker's containerd store otherwise deletes untagged images).
    Keeps up to store.keep_good_versions() distinct good images per app per host and untags older Sentinel-only tags.
    """
    try:
        client.images.get(image_id).tag(GOOD_IMAGE_REPOSITORY, good_image_tag(app_key, image_id))
    except Exception as error:
        print("[tracker] could not keep the good image of " + app_key + " (" + type(error).__name__ + ").")
        return

    try:
        keep = store.keep_good_versions()
        versions = store.list_good_snapshots(app_key, host_id=host_id, limit=200)
        keep_ids = {item["image_id"] for item in versions[:keep]}
        keep_ids.add(image_id)
        for old in versions[keep:]:
            old_id = old["image_id"]
            if old_id in keep_ids:
                continue
            ref = GOOD_IMAGE_REPOSITORY + ":" + good_image_tag(app_key, old_id)
            try:
                client.images.remove(ref, force=False)
            except Exception:
                pass
    except Exception:
        pass


def find_changes(evidence, *, host_id="local"):
    """
    Compare a failing container with the last good run of the same app. Returns a finding, or None when there is
    no earlier good run (for example the very first run).
    """
    good, data = load_runs(evidence, host_id=host_id)
    if good is None:
        return None

    differences = changes.compare(good["data"], data)
    return changes.explain(differences, evidence, good["taken_at"])


def load_runs(evidence, *, host_id="local"):
    """
    (last good snapshot, settings of the failing run), or (None, None)
    when there is nothing to compare with.
    """
    app_key = evidence["app_key"]
    data = evidence["snapshot"]

    if data is None:
        saved = store.get_snapshot(evidence["id"], host_id=host_id)
        if saved is None:
            return None, None
        app_key = saved["app_key"]
        data = saved["data"]

    good = store.last_good_snapshot(app_key, host_id=host_id)
    if good is None:
        return None, None

    return good, redact_snapshot(data)


def change_analysis(evidence, *, host_id="local"):
    """
    For the recovery decision: the ranked changes since the last good run
    (rebuild noise removed) and the image ID of that good run.
    Returns ([], None) when there is no good run to compare with.
    """
    good, data = load_runs(evidence, host_id=host_id)
    if good is None:
        return [], None

    differences = changes.remove_rebuild_noise(changes.compare(good["data"], data))
    changes.mark_image_env(differences, good["data"], data)
    ranked = changes.rank(differences, evidence)
    return ranked, good["data"].get("image.id")


def version_match(evidence, *, host_id="local"):
    """How alike the failing version and the last good one are (0 to 100), or None."""
    if "app_key" not in evidence:
        return None
    good, data = load_runs(evidence, host_id=host_id)
    return None if good is None else changes.similarity(good["data"], data)


def diagnose_with_history(evidence, *, host_id="local"):
    """
    The normal rules, plus "what changed since it last worked?" when there is an earlier good run. Real changes
    replace the generic "not a known pattern" finding.
    """
    findings = rules.diagnose(evidence)

    change_finding = find_changes(evidence, host_id=host_id)
    if change_finding is None:
        return findings

    result = [change_finding]
    for finding in findings:
        is_generic = finding.get("generic", False)
        if is_generic and len(change_finding["details"]) > 0:
            continue
        result.append(finding)

    text = rules.get_text(evidence)
    if rules.find_env_problem(text) is not None or rules.find_missing_file(text):
        # The log names the problem: show it first, ahead of the list of changes.
        result.sort(key=lambda item: item is change_finding)
    elif len(result) == 1 and change_finding["details"]:
        # No rule matched: still state the error and a fix, not only what changed.
        error = rules.redact(rules.last_log_line(rules.get_text(evidence)))
        cause = "The container failed with exit code " + str(evidence["exit_code"]) + "."
        if error:
            cause += " It said: \"" + error + "\""
        result.append(rules.make_finding(cause, change_finding["fix"]))

    return result
