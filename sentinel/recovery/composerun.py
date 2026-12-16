"""
Pure helpers for `sentinel compose ...`: read the options of a `docker compose` command line, and turn the
output of a failed `up` / `build` into plain sentences (which service, which step, which dependency).
"""

import os
import re


# `docker compose` options placed before the sub-command that are followed by a value.
VALUE_OPTIONS = {"-f", "--file", "-p", "--project-name", "--project-directory", "--profile", "--env-file",
                 "--ansi", "--parallel", "--progress"}
# Sub-commands Sentinel wraps: they stream plain output and need no terminal input.
SUPPORTED = ("up", "build", "create", "pull")

_STEP = re.compile(r"^#(\d+) \[([\w.-]+)(?: [^\]]*)?\] (.+)$", re.MULTILINE)
_ERROR = re.compile(r"^#(\d+) ERROR: (.+)$", re.MULTILINE)
_TARGET = re.compile(r"^target ([\w.-]+): failed to solve: (.+)$", re.MULTILINE)
_DEPENDENCY = re.compile(r"dependency failed to start: container (\S+) (is unhealthy|exited \((\d+)\))")


def parse_arguments(arguments):
    """
    (folder, subcommand) of a `docker compose` command line: the folder of the first -f file (or --project-directory),
    else ".", and the first word that is not an option. subcommand is "" when there is none.
    """
    folder, directory, subcommand = "", "", ""
    position = 0
    while position < len(arguments):
        word = arguments[position]
        if word in VALUE_OPTIONS:
            value = arguments[position + 1] if position + 1 < len(arguments) else ""
            if word in ("-f", "--file") and not folder and value:
                folder = os.path.dirname(value) or "."
            elif word == "--project-directory":
                directory = value
            position += 2
            continue
        if word.startswith("--file="):
            folder = folder or os.path.dirname(word.split("=", 1)[1]) or "."
        elif word.startswith("--project-directory="):
            directory = word.split("=", 1)[1]
        elif not word.startswith("-"):
            subcommand = word
            break
        position += 1
    return directory or folder or ".", subcommand


def service_of(container, services=()):
    """The service of a container name like "shop-db-1": the known service the name ends with, else the middle part."""
    base = re.sub(r"[-_]\d+$", "", container)
    known = sorted((name for name in services if base.endswith("-" + name) or base.endswith("_" + name)),
                   key=len, reverse=True)
    if known:
        return known[0]
    return base.split("-", 1)[1] if "-" in base else base


def analyze_failure(text, services=()):
    """
    What a failed compose output says: {"builds": [{"service", "step", "error"}], "dependencies": [{"service", "needed",
    "what"}]}. `services` (the project's service names) helps to read container names.
    """
    steps = {number: (service, step) for number, service, step in _STEP.findall(text)}
    builds = []
    for number, error in _ERROR.findall(text):
        service, step = steps.get(number, ("", ""))
        builds.append({"service": service, "step": step, "error": error.strip()})
    if not builds:
        for service, error in _TARGET.findall(text):
            builds.append({"service": service, "step": "", "error": error.strip()})

    dependencies = []
    for container, what, code in _DEPENDENCY.findall(text):
        dependencies.append({"needed": service_of(container, services), "what": what.replace("exited (", "exited with code ").rstrip(")")})
    return {"builds": builds, "dependencies": dependencies}


def describe_failure(found):
    """Plain sentences for analyze_failure()'s result, with the command that shows more."""
    lines = []
    for item in found["builds"]:
        who = "service '" + item["service"] + "'" if item["service"] else "a service"
        where = " at step '" + item["step"] + "'" if item["step"] else ""
        lines.append("The build of " + who + " failed" + where + ": " + item["error"])
        match = re.search(r"exit code: (\d+)", item["error"])
        if match and match.group(1) == "127":
            lines.append("  Exit code 127 means a program is not installed in the image: add it with RUN apk add / apt-get install.")
        elif item["service"]:
            lines.append("  See the whole step: docker compose build --progress=plain " + item["service"])
    for item in found["dependencies"]:
        lines.append("A service did not start because its dependency '" + item["needed"] + "' " + item["what"] +
                     ". Fix '" + item["needed"] + "' first: docker compose logs " + item["needed"])
    return lines
