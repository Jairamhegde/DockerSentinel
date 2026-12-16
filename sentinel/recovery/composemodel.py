"""
Reads a Docker Compose project the way Compose itself sees it, through `docker compose config --format json`:
variables, several files, `extends` and profiles are already resolved. Only the fields Sentinel needs are
kept; the rest (environment values, secrets) is dropped at once and never stored or printed.
"""

import json
import os
import subprocess


CONFIG_TIMEOUT_SECONDS = 30


def parse_model(data):
    """
    The project as {"name", "services": {service: {"image", "build", "depends_on", "healthcheck"}}}.
    build is None or {"context", "dockerfile"} (absolute paths); depends_on is {service: condition}.
    """
    services = {}
    for name, service in (data.get("services") or {}).items():
        build = service.get("build")
        if isinstance(build, str):
            build = {"context": build}
        if isinstance(build, dict):
            context = str(build.get("context") or ".")
            dockerfile = str(build.get("dockerfile") or "Dockerfile")
            build = {"context": context, "dockerfile": dockerfile if os.path.isabs(dockerfile)
                     else os.path.join(context, dockerfile)}
        else:
            build = None

        depends = service.get("depends_on") or {}
        if isinstance(depends, list):
            depends = {item: {} for item in depends}
        health = service.get("healthcheck") or {}
        services[name] = {
            "image": str(service.get("image") or ""),
            "build": build,
            "depends_on": {dep: str((info or {}).get("condition") or "service_started") for dep, info in depends.items()},
            "healthcheck": bool(health) and not health.get("disable"),
        }
    return {"name": str(data.get("name") or ""), "services": services}


def load(folder, run=subprocess.run):
    """
    The model of the compose project in `folder`, as (model, "") or (None, reason).
    The reason is short and fit to show (Compose missing, a file that does not parse, a variable that is required).
    `run` is replaced in tests.
    """
    command = ["docker", "compose", "--profile", "*", "config", "--format", "json"]
    try:
        result = run(command, cwd=folder, capture_output=True, text=True, timeout=CONFIG_TIMEOUT_SECONDS)
    except FileNotFoundError:
        return None, "the docker command was not found"
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, "docker compose did not answer (" + type(error).__name__ + ")"

    if result.returncode != 0:
        lines = [line for line in (result.stderr or "").strip().splitlines() if line.strip()]
        return None, lines[-1][:300] if lines else "docker compose config failed"
    try:
        return parse_model(json.loads(result.stdout)), ""
    except (ValueError, AttributeError):
        return None, "docker compose config gave an answer that could not be read"
