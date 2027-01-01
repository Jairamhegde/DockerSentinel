"""
Diagnosis rules: turn the collected evidence into findings (dicts with "cause", "fix" and an optional "command").
Pure logic: no Docker, no printing.
"""

import difflib
import re
import shlex

from sentinel.diagnosis.redact import redact


def get_text(evidence):
    """
    The logs plus Docker's error message as one string, keeping upper/lower case (variable and image names are
    case-sensitive). Uses .get() so a missing or None field never breaks the diagnosis.
    """
    logs = evidence.get("logs") or ""
    error = evidence.get("error") or ""

    return logs + "\n" + error


def make_finding(cause, fix, command=""):
    finding = {
        "cause": cause,
        "fix": fix,
        "command": command,
    }
    return finding


def short_error(error):
    """
    Docker errors are long chains like:
      "failed to create task: ... error during container init: exec: "x": executable file not found"
    The useful part is at the end, so keep only the last two pieces.
    """
    if error == "":
        return ""

    parts = error.split(": ")
    if len(parts) <= 2:
        return error

    last_two = parts[-2:]
    return ": ".join(last_two)


def find_port(error):
    """
    Pull the port number out of "Bind for 0.0.0.0:4000 failed: port is already allocated".
    Returns "" if there is no port in the message.
    """
    start = error.find("Bind for ")
    if start == -1:
        return ""

    end = error.find(" failed", start)
    if end == -1:
        return ""

    address = error[start + len("Bind for "):end]
    pieces = address.split(":")
    return pieces[-1]


# Missing or invalid environment variable

# One environment variable name, optionally wrapped in quotes or backticks.
# The name itself is captured as group 1.
ENV_NAME = r"""['"`]?([A-Za-z_][A-Za-z0-9_]*)['"`]?"""

# Words a pattern could capture by accident instead of a real variable name.
NOT_A_VARIABLE_NAME = (
    "a", "an", "the", "is", "are", "not", "set", "variable", "variables",
    "env", "var", "environment", "required", "missing", "empty", "undefined",
)

# Variables the official database images ask for when they start without
# a password. They print "Database is uninitialized and password option is
# not specified" and name the variable they need.
DATABASE_PASSWORD_VARIABLES = (
    "POSTGRES_PASSWORD",
    "MYSQL_ROOT_PASSWORD",
    "MARIADB_ROOT_PASSWORD",
)

# Each entry is (kind, regular expression, name must be UPPER_CASE); one group: the variable name.
# UPPER_CASE is for loose patterns, where a capitalised name is the evidence it is a real variable.
ENV_PATTERNS = [
    # "environment variable DATABASE_URL is not set" / "... is required"
    ("missing", re.compile(
        r"environment variable\s+" + ENV_NAME +
        r"\s+(?:is\s+|are\s+)?(?:not set|not defined|undefined|missing|required|must be set|is empty|not found)",
        re.IGNORECASE), False),

    # "missing required environment variable: SECRET_KEY"
    ("missing", re.compile(
        r"(?:missing|required|undefined|unset)\s+(?:required\s+)?(?:environment variable|env variable|env var)s?:?\s+" +
        ENV_NAME, re.IGNORECASE), False),

    # "env var DB_HOST not set"
    ("missing", re.compile(
        r"(?:env variable|env var)\s+" + ENV_NAME + r"\s+(?:is\s+)?(?:not set|not defined|undefined|required|missing)",
        re.IGNORECASE), False),

    # "The API_KEY variable is not set"
    ("missing", re.compile(
        r"\b([A-Z][A-Z0-9_]+)\s+(?:environment\s+)?variable\s+is\s+not\s+set"), True),

    # Shell scripts with "set -u":  "app.sh: line 3: DB_HOST: unbound variable"
    ("missing", re.compile(
        r"([A-Za-z_][A-Za-z0-9_]*):\s+(?:unbound variable|parameter (?:null or )?not set)",
        re.IGNORECASE), False),

    # Python:  KeyError: 'DATABASE_URL'  (checked further in find_env_problem)
    ("missing", re.compile(r"KeyError:\s*" + ENV_NAME), True),

    # "invalid value for environment variable PORT"
    ("invalid", re.compile(
        r"invalid\s+(?:value\s+)?(?:for\s+)?(?:the\s+)?(?:environment variable|env variable|env var)\s+" + ENV_NAME,
        re.IGNORECASE), False),

    # "environment variable PORT is invalid" / "has an invalid value"
    ("invalid", re.compile(
        r"(?:environment variable|env variable|env var)\s+" + ENV_NAME + r"\s+(?:has\s+an?\s+|is\s+)?invalid",
        re.IGNORECASE), False),
]


def clean_variable_name(name):
    """
    Returns the name if it looks like a real environment variable,
    otherwise "" (so the message just says "a variable" instead of
    naming a wrong word).
    """
    if name is None or name == "" or len(name) > 64:
        return ""

    if name.lower() in NOT_A_VARIABLE_NAME:
        return ""

    return name


def find_env_problem(text):
    """
    Look for a missing or invalid environment variable in the logs and Docker's error. Returns None or
    {"kind": "missing" or "invalid", "name": "DATABASE_URL" or ""}; the name is empty when the log does not say which.
    """
    if not text:
        return None

    has_environ = "environ" in text.lower()

    for kind, pattern, needs_upper_case in ENV_PATTERNS:
        for match in pattern.finditer(text):
            name = clean_variable_name(match.group(1))

            # The sentence says an environment variable is not set but the word after it was not a name,
            # so the problem is real and only the name is unknown. Loose patterns cannot claim this.
            if name == "" and not needs_upper_case:
                return {"kind": kind, "name": ""}

            if name == "":
                continue

            # A loose pattern (for example KeyError) also matches ordinary dictionary errors: trust it only when
            # the name is ALL CAPITALS or the traceback mentions "environ" (os.environ["X"] raised it).
            if needs_upper_case and not (name.isupper() or has_environ):
                continue

            return {"kind": kind, "name": name}

    # The official database images do not name a pattern above, they just
    # say the password option is missing.
    lowered = text.lower()
    if "uninitialized" in lowered and "password" in lowered and (
            "not specified" in lowered or "must specify" in lowered):
        for variable in DATABASE_PASSWORD_VARIABLES:
            if variable in text:
                return {"kind": "missing", "name": variable}

        return {"kind": "missing", "name": ""}

    return None


def check_environment(evidence):
    """
    Explains a container that cannot run because an environment variable
    is missing, empty or has a wrong value.
    """
    problem = find_env_problem(get_text(evidence))

    if problem is None:
        return []

    name = problem["name"]
    container = shlex.quote(str(evidence.get("name") or ""))

    # Lists the variable NAMES only (cut removes everything after the "="),
    # so the command never prints secret values on the screen.
    command = ("docker inspect " + container +
               " --format '{{range .Config.Env}}{{println .}}{{end}}' | cut -d= -f1")

    how_to_set = ("Pass it when you start the container: -e " + (name or "NAME") + "=value, or --env-file .env, "
                  "or the 'environment:' section of docker-compose.yml. Names are case-sensitive. "
                  "These are the variable names the container has now:")

    if problem["kind"] == "invalid":
        if name != "":
            cause = "The environment variable " + name + " has a value the app cannot accept."
        else:
            cause = "The app reported an environment variable with an invalid value (the log does not say which one)."

        fix = ("Check the format the app expects (for example a number, a URL or true/false) and correct the value. " +
               how_to_set)

        return [make_finding(cause, fix, command)]

    if name != "":
        cause = ("Missing environment variable: " + name + ". The app needs it, but it is not set or is empty. "
                 "Please check that the variable exists.")
    else:
        cause = ("Missing environment variable (the log does not say which one). Please check that the variables "
                 "your app needs exist.")

    if name == "":
        return [make_finding(cause, "Set it and start the container again. " + how_to_set, command)]

    # The command that fixes it; the user fills in the value.
    image = str(evidence.get("image") or "IMAGE")
    command = ("docker run -d --name " + shlex.quote(str(evidence.get("name") or "app") + "-fixed") + " -e " + name +
               "='<value>' " + shlex.quote(image))
    fix = ("Set " + name + " and start the container again with -e " + name + "=value. The command below starts "
           "a second container: add your other options (-p, -v, --network, -e) to it, and remove the old one once "
           "it works. With Compose, add " + name + " under 'environment:' and run docker compose up -d. The report "
           "also has a one-click fix.")

    return [make_finding(cause, fix, command)]


# A file the app looked for and did not find. Group 1 is the file (it needs an extension).
_FILE_NAME = r"([\w./-]+\.[A-Za-z0-9]{1,8})"
MISSING_FILE_PATTERNS = [
    re.compile(r"No such file or directory: '" + _FILE_NAME + "'"),
    re.compile(r"open (?:file )?'?" + _FILE_NAME + r"'?.{0,30}No such file or directory"),
    re.compile(_FILE_NAME + r"['\"]?:? (?:No such file or directory|(?:file )?not found)"),
]


# Words that mean a dotted name is a host or a module, not a file.
NOT_A_FILE_LINE = re.compile(r"getaddrinfo|\bENOTFOUND\b|\b(?:resolve|lookup|host|hostname|module|package)\b|://", re.IGNORECASE)
FILE_EXTENSIONS = ("txt json yml yaml toml ini cfg conf env sh py js ts mjs cjs rb php pl jar war class pem crt key "
                   "csv sql xml html css md lock properties db dat").split()


def find_missing_file(text):
    """The file the log says is not there, or ""."""
    for line in (text or "").splitlines():
        if NOT_A_FILE_LINE.search(line):
            continue
        for pattern in MISSING_FILE_PATTERNS:
            match = pattern.search(line)
            if match and ("/" in match.group(1) or match.group(1).rsplit(".", 1)[-1].lower() in FILE_EXTENSIONS):
                return match.group(1)
    return ""


def check_missing_file(evidence):
    """Explains a container that stops because a file is not in the image."""
    name = find_missing_file(get_text(evidence))
    if name == "":
        return []

    return [make_finding(
        "The app could not find the file " + name + ".",
        "Copy it into the image: add 'COPY " + name.rsplit("/", 1)[-1] + " " +
        (name if name.startswith("/") else "./" + name) + "' to the Dockerfile and rebuild, or use the one-click "
        "fix in this report.",
    )]


# Image pull failure

# Where Docker prints the image name inside a pull error. Group 1 is the name.
IMAGE_NAME_PATTERNS = [
    re.compile(r"pull access denied for\s+([^\s,\"']+)", re.IGNORECASE),
    re.compile(r"manifest for\s+([^\s,\"']+)\s+not found", re.IGNORECASE),
    re.compile(r"failed to resolve reference\s+\"([^\"]+)\"", re.IGNORECASE),
    re.compile(r"(?:error )?pulling image[:\s]+[\"']?([^\s,\"']+)", re.IGNORECASE),
]

# Text that shows a message is about pulling an image (and not an app that
# merely cannot reach the network). The "network" kind needs one of these.
PULL_CONTEXT = (
    "failed to resolve reference",
    "error pulling image",
    "failed to pull",
    "pull access denied",
    "manifest unknown",
    "toomanyrequests",
    "no matching manifest",
    "/manifests/",
    "failed to authorize",
)

# Words that mean the registry could not be reached.
NETWORK_WORDS = (
    "no such host",
    "connection refused",
    "i/o timeout",
    "tls handshake timeout",
    "temporary failure in name resolution",
    "network is unreachable",
    "request canceled while waiting for connection",
    "context deadline exceeded",
)

# A restart cannot fix these kinds: the image name, tag, login or platform is
# wrong. "network" and "rate_limit" are temporary, so a retry may work.
PERMANENT_PULL_KINDS = ("not_found", "tag_missing", "denied", "platform")

# These two are temporary, so pulling again after a short wait can work.
RETRYABLE_PULL_KINDS = ("network", "rate_limit")


def find_pull_failure(text, default_image=""):
    """
    Look for a failed image pull in Docker's error or the logs. Returns None or {"kind", "image"}. Kinds: rate_limit,
    platform (no build for this CPU), tag_missing, denied (login), not_found (wrong name or private), network, unknown.
    """
    if not text:
        return None

    lowered = text.lower()

    if not any(word in lowered for word in PULL_CONTEXT):
        return None

    image = default_image or ""

    for pattern in IMAGE_NAME_PATTERNS:
        match = pattern.search(text)

        if match:
            image = match.group(1).strip().rstrip(".:")
            break

    # The order matters: the most specific reasons are checked first.
    if "toomanyrequests" in lowered or "rate limit" in lowered:
        kind = "rate_limit"
    elif "no matching manifest" in lowered:
        kind = "platform"
    elif "manifest unknown" in lowered or re.search(r"manifest for .+ not found", lowered):
        kind = "tag_missing"
    elif "pull access denied" in lowered or "repository does not exist" in lowered:
        # Docker uses this one message for a wrong name AND for a private
        # image without login, so the finding mentions both possibilities.
        kind = "not_found"
    elif ("unauthorized" in lowered or "authentication required" in lowered or
            "requested access to the resource is denied" in lowered or "incorrect username or password" in lowered):
        kind = "denied"
    elif "failed to resolve reference" in lowered and ": not found" in lowered:
        kind = "not_found"
    elif any(word in lowered for word in NETWORK_WORDS):
        kind = "network"
    else:
        kind = "unknown"

    return {"kind": kind, "image": image}


def check_image_pull(evidence):
    """
    Explains a container whose image could not be downloaded.
    """
    default_image = str(evidence.get("image") or "")
    failure = find_pull_failure(get_text(evidence), default_image)

    if failure is None:
        return []

    kind = failure["kind"]
    image = failure["image"]
    shown = image if image != "" else "the image"
    quoted = shlex.quote(image) if image != "" else "IMAGE"

    # One command is enough for every kind: pulling it by hand shows the
    # registry's own message, which is the quickest way to check the fix.
    pull_command = "docker pull " + quoted

    if kind == "rate_limit":
        cause = "The registry refused to send " + shown + " because too many images were pulled (rate limit)."
        fix = ("Wait a few minutes and try again. Logging in raises the limit a lot, so run 'docker login' "
               "(a free account is enough), or use a registry mirror.")
        return [make_finding(cause, fix, "docker login")]

    if kind == "platform":
        cause = shown + " has no version built for this machine's CPU type."
        fix = ("Pull the version for your CPU, for example --platform linux/amd64 (it can run slower under "
               "emulation), or use an image that supports your CPU.")
        return [make_finding(cause, fix, "docker pull --platform linux/amd64 " + quoted)]

    if kind == "tag_missing":
        cause = "The image " + shown + " could not be pulled because that tag (version) does not exist."
        fix = ("Check the tag after the colon for typos. Look at the registry page of the image for the tags "
               "that exist. If you built the image yourself, make sure it was pushed with this tag.")
        return [make_finding(cause, fix, pull_command)]

    if kind == "denied":
        cause = "The registry did not allow downloading " + shown + ": a login is needed, or the login is wrong."
        fix = ("Log in to the registry that owns the image. If you are already logged in, check that the account "
               "may pull this image and that the saved password or token has not expired.")
        return [make_finding(cause, fix, "docker login")]

    if kind == "not_found":
        cause = ("The image " + shown + " was not found. Either the name is spelled wrong, "
                 "or it is a private image and you are not logged in.")
        fix = ("Check the image name for typos, including the registry name in front of it. If it is private, "
               "run 'docker login' first.")
        return [make_finding(cause, fix, pull_command)]

    if kind == "network":
        cause = "Docker could not reach the registry to download " + shown + "."
        fix = ("Check your internet connection, DNS and any proxy or VPN. This is usually temporary: try again "
               "in a minute. If you are behind a proxy, Docker needs the proxy configured as well.")
        return [make_finding(cause, fix, pull_command)]

    cause = "Docker could not download the image " + shown + "."
    fix = "Pull it by hand and read the message Docker gives:"

    return [make_finding(cause, fix, pull_command)]


# -- a program the container tries to run is not installed in the image ---------

# Docker's own message:   exec: "python": executable file not found in $PATH
_EXEC_NOT_FOUND = re.compile(r'exec: "([^"]+)": executable file not found')
# A shell's message:      /bin/sh: python: not found   |   bash: python: command not found
_SHELL_NOT_FOUND = re.compile(r"(?:^|[\s:/])(?:ba|da|a|z)?sh: (?:\d+: )?([^\s:]+): (?:command )?not found", re.MULTILINE)
# Only plain program names are used in advice: the text comes from the container's logs,
# which the app controls, and the advice contains a command the user may copy and paste.
_PLAIN_PROGRAM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}$")

# program -> (what it is, base image to use instead, Debian/Ubuntu install, Alpine install, names to look for)
PROGRAM_HELP = {
    "python": ("Python", "python:3.12-slim", "apt-get update && apt-get install -y --no-install-recommends python3 python3-pip && rm -rf /var/lib/apt/lists/*",
               "apk add --no-cache python3 py3-pip", ["python", "python3"]),
    "node": ("Node.js", "node:20-slim", "apt-get update && apt-get install -y --no-install-recommends nodejs npm && rm -rf /var/lib/apt/lists/*",
             "apk add --no-cache nodejs npm", ["node", "nodejs"]),
    "java": ("Java", "eclipse-temurin:21-jre", "apt-get update && apt-get install -y --no-install-recommends default-jre-headless && rm -rf /var/lib/apt/lists/*",
             "apk add --no-cache openjdk21-jre-headless", ["java"]),
    "bash": ("bash", "", "apt-get update && apt-get install -y --no-install-recommends bash && rm -rf /var/lib/apt/lists/*",
             "apk add --no-cache bash", ["bash"]),
}
PROGRAM_FAMILY = {"python": "python", "python3": "python", "pip": "python", "pip3": "python",
                  "node": "node", "nodejs": "node", "npm": "node", "npx": "node", "yarn": "node",
                  "java": "java", "bash": "bash"}


# Programs people commonly start containers with; used to suggest "did you mean ...?" for typos.
COMMON_PROGRAMS = ["sh", "bash", "python", "python3", "node", "npm", "java", "sleep", "echo", "cat", "nginx",
                   "tail", "ls", "ping", "php", "ruby", "go", "pip", "gunicorn", "uvicorn", "flask", "redis-server"]


def suggest_program(name):
    """
    The common program `name` is probably a typo of ("shh" -> "sh", "pyhton" -> "python"),
    or None. A name that is itself a common program is never "corrected".
    """
    if name in COMMON_PROGRAMS:
        return None
    close = difflib.get_close_matches(name, COMMON_PROGRAMS, n=1, cutoff=0.75)
    return close[0] if close else None


def find_missing_program(text):
    """
    Find the program a container tried to start but that is not in the image.
    Returns its name (like "python"), or None when the text does not say so
    or the name is not a plain program name.
    """
    match = _EXEC_NOT_FOUND.search(text) or _SHELL_NOT_FOUND.search(text)
    if match is None:
        return None

    name = match.group(1)
    if not _PLAIN_PROGRAM.match(name):
        return None
    return name


def check_missing_program(evidence):
    """
    Explains "executable file not found" / "<program>: not found" precisely:
    which program is missing and the exact Dockerfile line that adds it.
    """
    program = find_missing_program(get_text(evidence))
    if program is None:
        return []

    image = str(evidence.get("image") or "")
    family = PROGRAM_FAMILY.get(program)
    if family is not None:
        kind, base, debian, alpine, probes = PROGRAM_HELP[family]
    else:
        kind, base, debian, alpine, probes = program, "", "", "", [program]

    lookup = "command -v " + " ".join(shlex.quote(name) for name in probes) + ' || echo "not installed"'
    command = ("docker run --rm --entrypoint sh " + shlex.quote(image or "IMAGE") +
               " -c " + shlex.quote(lookup))

    cause = ("The image has no '" + program + "' program, so the container could not start. "
             "The start command runs '" + program + "' but it is not installed (or not on the PATH) in this image.")

    advice = []
    guess = suggest_program(program)
    if guess is not None:
        # Most likely a typo: keep the advice short and about the spelling.
        advice.append("Did you mean '" + guess + "'? Check the spelling of CMD / ENTRYPOINT, or of the command you "
                      "typed after the image name. Docker options (-d, -p, --name) must come BEFORE the image name; "
                      "everything after it is the command to run.")
    elif family is not None:
        if program == "python":
            advice.append("Many images only ship 'python3', not 'python': if the check below finds python3, "
                          "change the command to python3.")
        advice.append("Fix it in the Dockerfile, not inside the running container.")
        if base:
            advice.append("(1) Use a base image that already has " + kind + ": FROM " + base + ".")
        advice.append("(2) Or install it. Debian/Ubuntu: RUN " + debian + "  Alpine: RUN " + alpine + ".")
    else:
        advice.append("Fix it in the Dockerfile, not inside the running container: install '" + program +
                      "' (apt-get install or apk add) or use a base image that includes it. If you typed "
                      "'docker run ... IMAGE " + program + "', remember that Docker options (-d, -p, --name) must "
                      "come BEFORE the image name; everything after it is the command to run.")
    advice.append("To see what the image has installed:")

    return [make_finding(cause, " ".join(advice), command)]


def check_exit_code(evidence):
    """
    The exit code tells us HOW the container died.
    """
    findings = []
    exit_code = evidence["exit_code"]
    image = evidence["image"]

    if evidence["oom_killed"] and evidence["status"] == "running":
        findings.append(make_finding(
            "A process INSIDE the container ran out of memory and was killed. "
            "The container is still running, so 'docker ps' looks fine - but part of the app is gone.",
            "Raise the memory limit (--memory), or reduce the number of workers/threads. Watch live memory use:",
            "docker stats " + evidence["name"],
        ))
    elif evidence["oom_killed"]:
        findings.append(make_finding(
            "The container used more memory than it is allowed, so the kernel killed it.",
            "Give it more memory with --memory (for example --memory 512m), or find what in the app uses so much memory.",
        ))
    elif exit_code == 137:
        findings.append(make_finding(
            "The container was force-killed, not because of memory.",
            "Either someone ran 'docker kill', or 'docker stop' waited 10 seconds and gave up because the app ignores the stop signal. "
            "Adding --init to 'docker run' usually fixes the second case.",
        ))

    if exit_code == 143 and not evidence["oom_killed"]:
        findings.append(make_finding(
            "The container was asked to stop with a SIGTERM signal (exit code 143), the polite 'please shut down' "
            "request that 'docker stop', docker compose and orchestrators send. The app obeyed, so this is a stop "
            "request, not a crash.",
            "If you did not stop it yourself, find out who did: someone or a script ran 'docker stop' or "
            "'docker compose down', a health check or orchestrator restarted it, or the machine was shutting down. "
            "The last hour of Docker events for this container shows what happened:",
            "docker events --since 1h --until 0s --filter container=" + shlex.quote(str(evidence["name"])),
        ))

    if exit_code == 127 and find_missing_program(get_text(evidence)) is None:
        findings.append(make_finding(
            "The command the container tries to run does not exist inside the image.",
            "Check the spelling of CMD / ENTRYPOINT. Docker options like -d must come BEFORE the image name. "
            "Open a shell in the image to see what is installed:",
            "docker run -it --rm --entrypoint sh " + image,
        ))

    if exit_code == 126:
        findings.append(make_finding(
            "The start command exists but is not allowed to run.",
            "Make the script executable in your Dockerfile (RUN chmod +x script.sh) and check its first line (#!/bin/sh).",
        ))

    if exit_code == 139:
        findings.append(make_finding(
            "The app crashed hard (segmentation fault).",
            "Usually a native library problem, or an image built for a different CPU. Check the image platform:",
            "docker image inspect " + image + " --format '{{.Architecture}}'",
        ))

    return findings


def check_messages(evidence):
    """
    Docker's error message and the app's logs tell us WHY it died.
    """
    findings = []
    text = evidence["logs"].lower() + " " + evidence["error"].lower()

    port = find_port(evidence["error"])

    if "port is already allocated" in text and port != "":
        findings.append(make_finding(
            "Port " + port + " is already used by another container.",
            "Stop that container, or publish a different port, for example -p " + str(int(port) + 1) + ":<app port>. "
            "Find who is using it:",
            "docker ps --filter publish=" + port,
        ))
    elif "address already in use" in text or "port is already allocated" in text:
        findings.append(make_finding(
            "The app tried to listen on a port that is already taken.",
            "Stop the other process using that port, or change the port the app listens on.",
        ))

    if "permission denied" in text:
        findings.append(make_finding(
            "The app was not allowed to read or write a file or folder.",
            "Check the permissions of mounted volumes and which user the container runs as (USER in the Dockerfile).",
        ))

    if "no such file or directory" in text:
        findings.append(make_finding(
            "The app looked for a file or folder that does not exist.",
            "Check the file path, the COPY steps in your Dockerfile, and your volume mounts (-v).",
        ))

    if "connection refused" in text:
        findings.append(make_finding(
            "The app could not reach another service (database, API, ...).",
            "Make sure that service is running. Inside Docker, connect using the service/container name, not 'localhost'.",
        ))

    if "modulenotfounderror" in text or "cannot find module" in text:
        findings.append(make_finding(
            "A library the app needs is not installed in the image.",
            "Add it to requirements.txt / package.json, make sure the Dockerfile installs it, then rebuild the image.",
        ))

    if "exec format error" in text:
        findings.append(make_finding(
            "The image was built for a different CPU type than this machine.",
            "Rebuild it for your machine:",
            "docker build --platform linux/amd64 -t " + evidence["image"] + " .",
        ))

    return findings


def check_health(evidence):
    """
    Restart loops and failing health checks.
    """
    findings = []
    name = evidence["name"]

    if evidence["restart_count"] > 3:
        findings.append(make_finding(
            "The container has restarted " + str(evidence["restart_count"]) + " times - it is stuck in a crash loop.",
            "Restarting will not fix it. Stop the loop while you fix the cause:",
            "docker update --restart=no " + name,
        ))

    if evidence["health"] == "unhealthy":
        # First, so the alert explains the health check and not some older log line.
        findings.insert(0, explain_health_check(name, evidence.get("health_check") or {}))

    return findings


# A health check such as "exit 1" or "false" fails whatever the app does.
ALWAYS_FAILS = re.compile(r"^\s*(exit\s+[1-9]\d*|(/usr)?(/bin/)?false)\s*;?\s*$")


def explain_health_check(name, check):
    """One finding that says why the health check fails and what to change."""
    command = redact(check.get("command", ""))
    exit_code = check.get("exit_code")
    output = redact(last_log_line(check.get("output", "")))
    low = output.lower()
    cause = "The container is running, but its health check keeps failing."
    run = "docker inspect " + name + " --format '{{json .State.Health.Log}}'"
    edit = " Edit HEALTHCHECK in the Dockerfile (or 'healthcheck:' in docker-compose.yml), then recreate the container."

    if command:
        cause += " Check: " + command
        if exit_code is not None:
            cause += " (exit code " + str(exit_code) + ")."
        if output:
            cause += " It printed: \"" + output + "\""
        run = "docker exec " + name + " sh -c " + shlex.quote(command)

    if ALWAYS_FAILS.match(command):
        fix = ("This check can never pass: '" + command.strip() + "' always fails. Replace it with a real test of "
               "your app (for a web app: wget -q --spider http://localhost:PORT/ || exit 1), or remove it." + edit)
        run = ""
    elif exit_code == 127 or "not found" in low and "404" not in low:
        fix = "The check uses a program or file the image does not have. Install it, or use one that exists." + edit
    elif "connection refused" in low or "can't connect" in low or "couldn't connect" in low:
        fix = ("Nothing answers at the address the check uses. Make the port in the check match the one the app "
               "listens on; if the app is only slow to start, add --start-period." + edit)
    elif "exceeded timeout" in low:
        fix = "The check takes longer than its time limit. Raise --timeout, or make the check faster." + edit
    elif command:
        fix = ("Run the check yourself and fix what it reports in the app. If the app is fine, the check is "
               "wrong." + edit)
    else:
        fix = "See the output of the last health checks:"

    return make_finding(cause, fix, run)


# Colour codes that many apps print in their logs, for example "\x1b[31m".
ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

# A log line longer than this is shortened, so one huge line cannot flood
# a ticket or an alert.
MAX_LOG_LINE = 200


def last_log_line(logs):
    """
    The last log line that has text, without colour codes and shortened if long. When an app stops with a general
    error this is usually the error message itself. Returns "" when there is nothing to show.
    """
    if not logs:
        return ""

    for line in reversed(logs.splitlines()):
        line = ANSI_ESCAPE.sub("", line).strip()

        if line == "":
            continue

        if len(line) > MAX_LOG_LINE:
            return line[:MAX_LOG_LINE - 3] + "..."

        return line

    return ""


def check_general_exit(evidence):
    """
    Exit codes 1 and 2 say little, so their finding is marked "generic" and dropped as soon as something more
    specific is known. 1 = the app hit an error and quit; 2 = it was used wrongly (bad arguments, syntax error).
    """
    exit_code = evidence["exit_code"]

    if exit_code not in (1, 2):
        return []

    name = shlex.quote(str(evidence.get("name") or ""))
    last_line = last_log_line(evidence.get("logs"))
    command = "docker logs --tail 50 " + name

    if exit_code == 1:
        cause = "The app stopped with exit code 1, the general 'something went wrong' code. It hit an error and quit."

        if last_line != "":
            cause += " Its last log line was: \"" + last_line + "\""
            fix = "The last error lines in the logs usually name the cause. Read more of them:"
        else:
            cause += " It wrote nothing to its logs, so Docker has no more detail."
            fix = ("Check that the app prints its errors to the screen (stdout / stderr) and not only to a file "
                   "inside the container. Then read the logs again:")
    else:
        cause = ("The app stopped with exit code 2, which programs use for 'used wrongly': bad command-line "
                 "arguments, or a syntax error in a script.")

        if last_line != "":
            cause += " Its last log line was: \"" + last_line + "\""

        fix = ("Check the arguments in CMD / ENTRYPOINT (or 'command:' in docker-compose.yml) and the script "
               "for typos or a syntax error. The full message is in the logs:")

    if evidence.get("auto_remove") or evidence.get("status") == "removed":
        cause = f"The app exited with code {exit_code}."
        if last_line:
            cause += " Its last log line was: " + last_line
        else:
            cause += " Sentinel could not capture logs before the container was removed."
        fix = "Run it again without --rm to keep the container available for inspection."
        command = ""

    elif not evidence.get("logs_available", True):
        cause = f"The app exited with code {exit_code}. Docker could not provide its logs."
        fix = "Check the container's logging driver and log access."

    finding = make_finding(cause, fix, command)
    finding["generic"] = True

    return [finding]


def diagnose(evidence):
    """
    Run every check and return all findings.
    If nothing matched, return one general finding instead, marked
    "generic" so it can be dropped when a better explanation exists.
    """
    findings = []
    findings.extend(check_missing_program(evidence))
    findings.extend(check_exit_code(evidence))
    findings.extend(check_messages(evidence))
    findings.extend(check_environment(evidence))
    findings.extend(check_missing_file(evidence))
    findings.extend(check_image_pull(evidence))
    findings.extend(check_health(evidence))

    if len(findings) > 0:
        return findings

    if evidence["error"] != "":
        fallback = make_finding(
            "Docker could not start the container.",
            "Read the 'Docker says' line above - it is the reason Docker gave.",
        )
    else:
        # Exit codes 1 and 2 get their own explanation. Any other unknown
        # exit code falls through to the general message below.
        general = check_general_exit(evidence)

        if len(general) > 0:
            return general

        fallback = make_finding(
            "The app stopped with exit code " + str(evidence["exit_code"]) + ". This is not a known pattern yet.",
            "The app's own error message is usually in its logs:",
            "docker logs --tail 50 " + evidence["name"],
        )

    fallback["generic"] = True
    findings.append(fallback)

    return findings
