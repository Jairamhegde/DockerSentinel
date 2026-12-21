"""
One-click fix for a failing health check: change the HEALTHCHECK line of the user's Dockerfile (or turn it off),
only when they press the button. Backup kept; build and test first, the file is put back on failure.
"""

import os
import re

from sentinel.recovery import preflight, sourcefix
from sentinel.recovery.sourcefix import SourceError


TEST_SECONDS = 10
_LINE = re.compile(r"^(\s*HEALTHCHECK\s+(?:--\S+\s+)*)(CMD\s+.*|NONE)\s*$", re.IGNORECASE)


def plan_change(text, command):
    """
    Replace the check of the last stage's HEALTHCHECK line with `command` ("" turns it off).
    Returns (new file text, {"line", "before", "after"}), or raises SourceError.
    """
    command = command.strip()
    if "\n" in command or "\r" in command or command.endswith("\\"):
        raise SourceError("Write the health check command on one line.")

    lines = text.splitlines(keepends=True)
    found = []
    for number, line in enumerate(lines):
        words = line.split()
        if words and words[0].upper() == "FROM":
            found = []
        elif words and words[0].upper() == "HEALTHCHECK":
            found.append(number)

    match = _LINE.match(lines[found[0]].rstrip("\r\n")) if len(found) == 1 else None
    if match is None or match.group(2).endswith("\\"):
        raise SourceError("This Dockerfile does not have its HEALTHCHECK on exactly one line (it may come from "
                          "the base image or a compose file), so there is nothing safe to change here.")

    before = lines[found[0]].rstrip("\r\n")
    after = match.group(1) + "CMD " + command if command else "HEALTHCHECK NONE"
    if after == before:
        raise SourceError("That is the check the file already has. Change the command first.")
    lines[found[0]] = after + lines[found[0]][len(before):]
    return "".join(lines), {"line": found[0] + 1, "before": before, "after": after}


def suggest_command(exposed_ports):
    """A check that the app's first TCP port accepts connections, or "" when the image exposes none."""
    ports = sorted(int(port.split("/")[0]) for port in exposed_ports or [] if port.endswith("/tcp"))
    return "nc -z 127.0.0.1 " + str(ports[0]) + " || exit 1" if ports else ""


def apply(client, container_name, folder, command, expected_hash, progress=lambda text: None):
    """Change the line, build, test until healthy and replace the container. Returns a message or raises SourceError."""
    name = sourcefix.DOCKERFILE
    text = sourcefix.read_file(folder, name)
    if sourcefix.fingerprint(text) != expected_hash:
        raise SourceError("The file changed since you looked at it. Look at it again, then apply.")
    changed, _ = plan_change(text, command)

    try:
        attrs = client.containers.get(container_name).attrs
    except Exception as error:
        raise SourceError("The container " + container_name + " could not be read (" + type(error).__name__ + ").")

    path = os.path.join(folder, name)
    saved = " A backup of the old file is " + sourcefix.backup_file(path) + "."
    sourcefix.write_file(path, changed)

    if "com.docker.compose.project" in (attrs["Config"].get("Labels") or {}):
        return ("Changed " + name + ". Finish with: docker compose up -d --build (run it in " + folder + "). A "
                "'healthcheck:' in the compose file overrides the Dockerfile." + saved)

    done = False
    try:
        tag = sourcefix.new_tag(attrs["Config"]["Image"], container_name)
        progress("Building " + tag)
        ok, output = sourcefix.build_image(folder, tag)
        if not ok:
            raise SourceError("The build failed, so the file was put back. " + output)

        progress("Testing " + tag + " on a copy")
        image_config = client.images.get(attrs["Image"]).attrs.get("Config") or {}
        settings = preflight.candidate_settings(attrs, image_config)
        result = preflight.run_candidate(client, tag, settings, TEST_SECONDS, base=container_name)
        if not result["passed"]:
            raise SourceError("The new image failed the test (" + result["reason"] + "), so the file was put back "
                              "and your container was not touched.")
        done = True
    finally:
        if not done:
            sourcefix.write_file(path, text)

    progress("Replacing " + container_name)
    ok, message = preflight.replace_container(client, container_name, tag)
    if not ok:
        raise SourceError("The file is fixed and " + tag + " passed the test, but " + message)
    return "Fixed " + name + " and " + message + saved
