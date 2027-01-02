"""
Pre-check: try a new image BEFORE it replaces the running container (`sentinel try-image IMAGE --container NAME
[--replace]`). The test copy has its own name, NO published ports and NO volumes, gets the container's settings, is always
removed, and the watchers ignore it. --replace keeps the old container as "<name>-previous-<time>".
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
    The settings of a running container (`attrs` = docker inspect) that the test copy gets: only what the USER gave to
    "docker run" (command, entrypoint, environment, user, workdir, memory limit, a custom network). Never ports, volumes,
    restart policy, labels or host network.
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


def without_env(attrs, name):
    """`attrs` without the environment variable `name`."""
    if not name:
        return attrs
    env = [item for item in attrs["Config"].get("Env") or [] if item.partition("=")[0] != name]
    return dict(attrs, Config=dict(attrs["Config"], Env=env))


def judge(state, elapsed, wait, one_shot=False):
    """
    Decide from the container's State what the test says: ("pass" | "fail" | "wait", reason). Pure logic. Passes when it
    is still running after `wait` seconds (and healthy); fails when it exits, restarts, is OOM-killed or unhealthy.
    With one_shot=True a clean exit (code 0) also passes.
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
    Start `image` as a test copy and watch it for `wait` seconds. Returns passed, reason, elapsed, name, evidence,
    findings and error (True when the test could not run at all, which is not a verdict). progress(seconds) is
    called every ~5 s. Never leaves the test container behind.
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


def replace_container(client, name, image, drop_env="", *, docker_host=None):
    """
    Replace the container `name` with one made from `image`, keeping its settings. The old container is kept
    as "<name>-previous-<time>" and put back if the replacement fails. Returns (ok, message). Never raises.
    """
    try:
        old = client.containers.get(name)
        attrs = old.attrs
    except Exception as error:
        return False, "could not read the container " + name + " (" + type(error).__name__ + "). Nothing was changed."

    try:
        old_config = client.images.get(attrs["Image"]).attrs["Config"]
    except docker.errors.ImageNotFound:
        old_config = {}     # its image never came (a name that cannot be pulled): every setting is the user's
    except Exception as error:
        return False, "could not read the container " + name + " (" + type(error).__name__ + "). Nothing was changed."

    if archive.is_compose_managed(attrs):
        return False, (name + " is managed by Docker Compose. Change the image in your compose file and run "
                       "'docker compose up -d' instead. Nothing was changed.")

    variables = automation.rollback_vars(without_env(attrs, drop_env), old_config, image)

    kept, message = archive.archive_container(client, name, marker="previous")
    if kept is None:
        return False, "not replacing: " + message + ". Nothing was changed."

    if docker_host:
        ok, output = automation.run_playbook("rollback", variables, docker_host=docker_host)
    else:
        ok, output = automation.run_playbook("rollback", variables)
    if not ok:
        restored = archive.restore(client, kept)
        return False, "the replacement failed (" + (output.splitlines()[-1] if output else "unknown") + "); " + restored

    policy = kept["policy"].get("Name", "no")
    way_back = ("To go back: docker rm -f " + name + " && docker rename " + kept["name"] + " " + name +
                (" && docker update --restart=" + policy + " " + name if policy not in ("", "no") else "") +
                " && docker start " + name)
    return True, "replaced " + name + " with " + image + ". The old container was kept as " + kept["name"] + ". " + way_back
