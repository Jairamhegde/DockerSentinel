"""
Runs the recovery playbooks in sentinel/recovery/playbooks/ (restart, raise_memory, rollback, pull_retry) with
`ansible-playbook` on this machine. The variable builders are pure, so they test without Docker. Variables may hold
secrets, so they go in a private temporary file that is deleted right after the run.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile


PLAYBOOK_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "playbooks")

PLAYBOOKS = {
    "restart": "restart.yml",
    "raise_memory": "raise_memory.yml",
    "rollback": "rollback.yml",
    "retry_pull": "pull_retry.yml",
    "fix_command": "rollback.yml",
}

TIMEOUT_SECONDS = 180
OUTPUT_LINES_KEPT = 15


def ansible_available():
    return shutil.which("ansible-playbook") is not None


def container_name(attrs):
    return attrs["Name"].lstrip("/")


def restart_vars(attrs):
    return {
        "container_name": container_name(attrs),
        "container_image": attrs["Image"],
    }


def pull_retry_vars(attrs):
    """
    Variables for pull_retry.yml. The image is the name the container was started with (from `docker inspect`, never
    from logs). Raises ValueError when it was started from a bare image ID, so there is no name to pull.
    """
    reference = (attrs.get("Config") or {}).get("Image") or ""

    if reference == "" or reference.startswith("sha256:"):
        raise ValueError("the container was started from an image ID, so there is no image name to pull")

    return {
        "container_name": container_name(attrs),
        "container_image": attrs["Image"],
        "image_reference": reference,
    }


def raise_memory_vars(attrs, new_memory):
    variables = {
        "container_name": container_name(attrs),
        "container_image": attrs["Image"],
        "memory": str(new_memory),
    }
    # Docker's default swap limit is twice the memory limit; -1 means unlimited.
    if attrs["HostConfig"].get("MemorySwap", 0) != -1:
        variables["memory_swap"] = str(new_memory * 2)
    return variables


def format_port(container_port, binding):
    """
    ("80/tcp", {"HostIp": "", "HostPort": "8080"})  ->  "8080:80"
    """
    port, _, protocol = container_port.partition("/")
    target = port if protocol in ("", "tcp") else port + "/" + protocol

    host_port = (binding or {}).get("HostPort", "")
    host_ip = (binding or {}).get("HostIp", "")
    if host_port == "":
        return target
    if host_ip not in ("", "0.0.0.0", "::"):
        return host_ip + ":" + host_port + ":" + target
    return host_port + ":" + target


def format_mount(mount):
    mode = "" if mount.get("RW", True) else ":ro"
    if mount["Type"] == "volume":
        return mount["Name"] + ":" + mount["Destination"] + mode
    return mount["Source"] + ":" + mount["Destination"] + mode


def rollback_vars(attrs, current_image_config, good_image_id):
    """
    Variables to re-create a container from an older image. A setting equal to the current image's default (CMD,
    ENTRYPOINT, ENV, WORKDIR, USER) came from that image, not the user, so it is left out; what the user gave to
    `docker run` is kept.
    """
    config = attrs["Config"]
    host = attrs["HostConfig"]
    image = current_image_config or {}

    variables = {
        "container_name": container_name(attrs),
        "image": good_image_id,
    }

    if config.get("Cmd") and config["Cmd"] != image.get("Cmd"):
        variables["command"] = config["Cmd"]

    if config.get("Entrypoint") and config["Entrypoint"] != image.get("Entrypoint"):
        variables["entrypoint"] = config["Entrypoint"]

    image_env = set(image.get("Env") or [])
    env = {}
    for item in config.get("Env") or []:
        if item in image_env:
            continue
        name, _, value = item.partition("=")
        env[name] = value
    if env:
        variables["env"] = env

    if config.get("WorkingDir") and config["WorkingDir"] != image.get("WorkingDir"):
        variables["working_dir"] = config["WorkingDir"]

    if config.get("User") and config["User"] != image.get("User"):
        variables["user"] = config["User"]

    ports = []
    for container_port, bindings in (host.get("PortBindings") or {}).items():
        for binding in bindings or [None]:
            ports.append(format_port(container_port, binding))
    if ports:
        variables["ports"] = ports

    volumes = [format_mount(mount) for mount in attrs.get("Mounts") or []]
    if volumes:
        variables["volumes"] = volumes

    policy = (host.get("RestartPolicy") or {}).get("Name", "")
    if policy not in ("", "no"):
        variables["restart_policy"] = policy

    if host.get("Memory", 0) > 0:
        variables["memory"] = str(host["Memory"])

    network_mode = host.get("NetworkMode", "")
    if network_mode not in ("", "default", "bridge"):
        variables["network_mode"] = network_mode

    image_labels = image.get("Labels") or {}
    labels = {}
    for key, value in (config.get("Labels") or {}).items():
        if image_labels.get(key) != value:
            labels[key] = value
    if labels:
        variables["labels"] = labels

    return variables


def fix_command_vars(attrs, image_config, command, entrypoint):
    """
    Variables to re-create a container from its OWN image with another start
    command (rollback.yml does the re-creating).
    """
    variables = rollback_vars(attrs, image_config, attrs["Image"])

    for key, value in (("command", command), ("entrypoint", entrypoint)):
        variables.pop(key, None)
        if value:
            variables[key] = value

    return variables


def run_playbook(action, variables, *, docker_host=None):
    """
    Run one recovery playbook. Returns (ok, output) where output is the
    last lines of Ansible's output, for the terminal and notifications.
    When `docker_host` is supplied (for example an SSH-forwarded unix://
    socket), Ansible talks exclusively to that Docker endpoint.
    """
    if not ansible_available():
        return False, "Ansible is not installed (ansible-playbook not found)."

    playbook = os.path.join(PLAYBOOK_DIR, PLAYBOOKS[action])

    # The docker modules run with the same Python as Sentinel, which already
    # has the docker library installed.
    variables = dict(variables)
    variables["ansible_python_interpreter"] = sys.executable

    handle, vars_path = tempfile.mkstemp(prefix="sentinel-", suffix=".json")
    try:
        with os.fdopen(handle, "w") as file:
            json.dump(variables, file)

        command = ["ansible-playbook", "-i", "localhost,", "-c", "local", playbook, "-e", "@" + vars_path]
        environment = dict(os.environ)
        environment["ANSIBLE_NOCOLOR"] = "1"
        environment["ANSIBLE_LOCALHOST_WARNING"] = "False"
        environment["ANSIBLE_INVENTORY_UNPARSED_WARNING"] = "False"
        environment["ANSIBLE_RETRY_FILES_ENABLED"] = "False"
        if docker_host:
            environment["DOCKER_HOST"] = docker_host
            for key in ("DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH", "DOCKER_CONTEXT"):
                environment.pop(key, None)

        try:
            result = subprocess.run(command, capture_output=True, text=True,
                                    timeout=TIMEOUT_SECONDS, env=environment)
        except subprocess.TimeoutExpired:
            return False, "Ansible did not finish within " + str(TIMEOUT_SECONDS) + " seconds."
    finally:
        os.remove(vars_path)

    output = (result.stdout + "\n" + result.stderr).strip().splitlines()
    tail = "\n".join(line for line in output[-OUTPUT_LINES_KEPT:] if line.strip() != "")
    return result.returncode == 0, tail
