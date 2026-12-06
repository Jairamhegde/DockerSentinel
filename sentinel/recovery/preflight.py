"""
Pre-check: try a new image BEFORE it replaces the running container.

    sentinel try-image myapp:2 --container myapp            only test it
    sentinel try-image myapp:2 --container myapp --replace  test it, and replace myapp only if it passes

Why: if you replace a working container with a broken new build, the service is
down until a rollback finishes. Starting the new image NEXT TO the old one first
means a broken build (missing program, wrong command, crash on start, failing
health check) is found while the old container is still serving.

How it stays harmless:
  - The test copy is a separate container with its own name (naming.candidate_name),
    so the running container is never touched.
  - It gets NO published ports and NO volumes. It cannot take over a port, and it
    cannot write into the real data. (So it proves "the image starts and stays up"; it
    cannot prove that the app works against your real data.)
  - It does get the settings the user gave the running container (environment
    variables, command, user, working directory, memory limit, a custom network), because
    many failures are exactly "missing environment variable".
  - It is always removed afterwards, even if something goes wrong.
  - The watchers ignore it (naming.is_candidate), so it never raises a ticket or an alert.

Replacing (--replace) keeps the old container (stopped, renamed
"<name>-previous-<time>") so there is always a way back, and puts it back if the
replacement fails. Containers managed by Docker Compose are never replaced this way.
"""

import time

import docker

from sentinel.diagnosis import rules
from sentinel.interface.ticket import short_error
from sentinel.monitoring import collector, naming
from sentinel.recovery import archive, automation

HEALTH_GRACE_SECONDS = 30       # extra time for a "starting" health check after the wait is over
POLL_SECONDS = 1.0
LOG_LINES = 30
NAME_TRIES = 3
# Networks that would share the host's network or another container's: never copied to the test copy.
UNSAFE_NETWORKS = ("host", "none")


def candidate_settings(attrs, image_config):
    """
    The settings of a running container (`attrs` = docker inspect) that the test
    copy should get. Only what the USER gave to "docker run" is copied; what comes
    from the old image's own defaults is left out so the NEW image's defaults apply.

    Copied: command, entrypoint, environment, user, working directory, memory limit,
    and a custom network. Never copied: ports, volumes, restart policy, labels, host
    network - so the copy cannot disturb the running container or its data.
    """
    variables = automation.rollback_vars(attrs, image_config, "unused")
    settings = {}

    if "command" in variables:
        settings["command"] = variables["command"]
    if "entrypoint" in variables:
        settings["entrypoint"] = variables["entrypoint"]
    if "env" in variables:
        settings["environment"] = dict(variables["env"])
    if "working_dir" in variables:
        settings["working_dir"] = variables["working_dir"]
    if "user" in variables:
        settings["user"] = variables["user"]
    if "memory" in variables:
        settings["mem_limit"] = int(variables["memory"])

    network = variables.get("network_mode", "")
    if network and network not in UNSAFE_NETWORKS and not network.startswith("container:"):
        settings["network"] = network

    return settings


def judge(state, elapsed, wait, one_shot=False):
    """
    Decide from the container's state (docker inspect "State") what the test says.
    Returns ("pass" | "fail" | "wait", reason). Pure logic, no Docker.

    Passes when it is still running after `wait` seconds (and healthy, when it
    has a health check). Fails at once when it exits, restarts, is killed for
    memory, or its health check says unhealthy. With one_shot=True a clean exit
    (code 0) counts as a pass, for jobs that are meant to finish.
    """
    status = state.get("Status", "")
    health = (state.get("Health") or {}).get("Status", "")
    seconds = str(int(elapsed))

    if state.get("OOMKilled"):
        return "fail", "it was killed for using too much memory after " + seconds + " s"

    if status in ("exited", "dead"):
        code = state.get("ExitCode", 0)
        if code == 0 and one_shot:
            return "pass", "it finished with exit code 0"
        if code == 0:
            return "fail", ("it stopped by itself (exit code 0) after " + seconds + " s. A service should keep "
                            "running; if this is a job that is meant to finish, use --one-shot")
        return "fail", "it exited with code " + str(code) + " after " + seconds + " s"

    if status == "restarting":
        return "fail", "it keeps restarting"

    if status == "running":
        if health == "unhealthy":
            return "fail", "its health check reports unhealthy"
        if elapsed < wait:
            return "wait", ""
        if health == "starting":
            if elapsed < wait + HEALTH_GRACE_SECONDS:
                return "wait", ""
            return "fail", "its health check never became healthy"
        return "pass", "it kept running for " + str(int(wait)) + " s" + (" and is healthy" if health == "healthy" else "")

    if elapsed > wait + HEALTH_GRACE_SECONDS:
        return "fail", "it never started (state: " + (status or "unknown") + ")"
    return "wait", ""


def new_result():
    """An empty test result."""
    return {"passed": False, "reason": "", "elapsed": 0.0, "name": "", "evidence": None, "findings": [], "error": False}


def create_candidate(client, image, settings, base):
    """
    Create (not start) the test container, trying a few names in case two tests
    start in the same second. Returns the container.
    """
    last_error = None
    for suffix in range(1, NAME_TRIES + 1):
        name = naming.candidate_name(base, suffix=suffix)
        try:
            return client.containers.create(image, name=name, labels={"sentinel.try": "1"}, **settings)
        except docker.errors.APIError as error:
            last_error = error
            if "Conflict" not in str(error):
                break
    raise last_error


def gather_failure(client, container, result):
    """
    Add what is known about a failed test to `result`: the evidence and the
    diagnosis findings (the same rules that explain real failures). A clean
    exit (code 0) is not diagnosed: the reason already says everything.
    """
    try:
        evidence = collector.get_evidence(client, container.id)
    except Exception:
        evidence = None
    if evidence is None:
        return

    result["evidence"] = evidence
    if evidence["exit_code"] != 0 or evidence["error"]:
        try:
            result["findings"] = rules.diagnose(evidence)
        except Exception:
            result["findings"] = []


def run_candidate(client, image, settings, wait, one_shot=False, base=None, progress=None,
                  sleep=time.sleep, clock=time.monotonic):
    """
    Start `image` as a test copy and watch it for `wait` seconds.

    Returns a dictionary: passed, reason, elapsed, name, evidence, findings, error.
    "error" is True when the test could not be run at all (for example the image
    is not on this machine) - that is not a verdict about the image.
    progress(seconds) is called about every 5 s so a terminal can show life.
    Never leaves the test container behind.
    """
    result = new_result()

    try:
        client.images.get(image)
    except docker.errors.ImageNotFound:
        result.update(error=True, reason="the image '" + image + "' is not on this machine. Build or pull it first.")
        return result
    except docker.errors.APIError as error:
        result.update(error=True, reason="Docker could not look up the image: " + str(error))
        return result

    container = None
    try:
        try:
            container = create_candidate(client, image, settings, base or image)
        except docker.errors.APIError as error:
            result.update(error=True, reason="Docker could not create the test container: " + str(error))
            return result
        result["name"] = container.name

        started = clock()
        try:
            container.start()
        except docker.errors.APIError as error:
            result["reason"] = "Docker could not start it: " + short_error(str(getattr(error, "explanation", None) or error))
            result["elapsed"] = clock() - started
            gather_failure(client, container, result)
            return result

        next_report = 5.0
        while True:
            elapsed = clock() - started
            try:
                container.reload()
            except docker.errors.NotFound:
                result.update(reason="the test container disappeared (was it removed by someone?)", elapsed=elapsed)
                return result

            verdict, reason = judge(container.attrs["State"], elapsed, wait, one_shot)
            if verdict == "pass":
                result.update(passed=True, reason=reason, elapsed=elapsed)
                return result
            if verdict == "fail":
                result.update(reason=reason, elapsed=elapsed)
                gather_failure(client, container, result)
                return result

            if progress is not None and elapsed >= next_report:
                progress(elapsed)
                next_report += 5.0
            sleep(POLL_SECONDS)
    finally:
        remove_quietly(container)


def remove_quietly(container):
    """
    Remove the test container if it exists. Never raises: cleaning up must not hide the result.
    """
    if container is None:
        return
    try:
        container.remove(force=True)
    except Exception:
        pass


def replace_container(client, name, image):
    """
    Replace the container `name` with a new one made from `image`, keeping the
    user's settings (ports, volumes, environment ... exactly as before). The old
    container is kept (stopped) as "<name>-previous-<time>"; if the replacement
    fails it is put back.

    Returns (ok, message). Never raises.
    """
    try:
        old = client.containers.get(name)
        attrs = old.attrs
        old_config = client.images.get(attrs["Image"]).attrs["Config"]
    except Exception as error:
        return False, "could not read the container " + name + " (" + type(error).__name__ + "). Nothing was changed."

    if archive.is_compose_managed(attrs):
        return False, (name + " is managed by Docker Compose. Change the image in your compose file and run "
                       "'docker compose up -d' instead. Nothing was changed.")

    variables = automation.rollback_vars(attrs, old_config, image)

    kept, message = archive.archive_container(client, name, marker="previous")
    if kept is None:
        return False, "not replacing: " + message + ". Nothing was changed."

    ok, output = automation.run_playbook("rollback", variables)
    if not ok:
        restored = archive.restore(client, kept)
        return False, "the replacement failed (" + (output.splitlines()[-1] if output else "unknown") + "); " + restored

    policy = kept["policy"].get("Name", "no")
    way_back = ("To go back: docker rm -f " + name + " && docker rename " + kept["name"] + " " + name +
                (" && docker update --restart=" + policy + " " + name if policy not in ("", "no") else "") +
                " && docker start " + name)
    return True, "replaced " + name + " with " + image + ". The old container was kept as " + kept["name"] + ". " + way_back
