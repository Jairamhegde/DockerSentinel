"""
Cross-container root cause for Docker Compose projects: when `api` fails and the service it depends on
(`db`) is itself down, `db` is the cause and restarting `api` cannot help. Pure logic: it reads the
"com.docker.compose.depends_on" labels and the state of each container, nothing else.
"""


def parse_label(value):
    """The dependencies of a service from its label "db:service_healthy:false,cache:service_started:true" as {service: condition}."""
    found = {}
    for part in (value or "").split(","):
        pieces = part.strip().split(":")
        if pieces[0]:
            found[pieces[0]] = pieces[1] if len(pieces) > 1 else "service_started"
    return found


def summarize(attrs):
    """What matters of a container for this check: {"service", "depends_on", "status", "exit_code", "health"}."""
    labels = (attrs.get("Config") or {}).get("Labels") or {}
    state = attrs.get("State") or {}
    return {
        "service": labels.get("com.docker.compose.service", ""),
        "depends_on": parse_label(labels.get("com.docker.compose.depends_on", "")),
        "status": state.get("Status", ""),
        "exit_code": state.get("ExitCode", 0),
        "health": (state.get("Health") or {}).get("Status", ""),
    }


def failure_of(info, condition="service_started"):
    """Why a dependency counts as down ("exited with code 1", "is unhealthy", ...), or "" when it is fine."""
    status = info["status"]
    if info["health"] == "unhealthy":
        return "is unhealthy"
    if status in ("exited", "dead"):
        if info["exit_code"] == 0 and condition == "service_completed_successfully":
            return ""
        return "exited with code " + str(info["exit_code"])
    if status == "restarting":
        return "keeps restarting"
    if status == "created":
        return "never started"
    return ""


def find_root_cause(service, summaries):
    """
    The deepest dependency of `service` that is down, or None. `summaries` is {service: summarize(...)} for the project.
    Returns {"service", "reason", "chain"}: chain is the path from `service` to the cause, for example ["web", "api", "db"].
    """
    def search(name, path):
        info = summaries.get(name)
        if info is None:
            return None
        for needed, condition in sorted(info["depends_on"].items()):
            if needed in path or needed not in summaries:
                continue
            deeper = search(needed, path + [needed])
            if deeper:
                return deeper
            reason = failure_of(summaries[needed], condition)
            if reason:
                return {"service": needed, "reason": reason, "chain": path + [needed]}
        return None

    return search(service, [service])
