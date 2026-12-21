"""
One-click fixes that add a line to the user's Dockerfile: ENV for a missing variable, COPY for a missing file.
Only when they press the button. The real file is changed (backup kept) and put back if build or test fails.
"""

import os
import re

from sentinel.recovery import preflight, sourcefix
from sentinel.recovery.sourcefix import SourceError


TEST_SECONDS = 10
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FILE = re.compile(r"^[\w./-]+$")


def insert_line(text, line):
    """Put `line` before the last stage's CMD or ENTRYPOINT (or at the end). Returns (new text, line number)."""
    lines = text.splitlines(keepends=True)
    start = 0
    for number, old in enumerate(lines):
        if old.split()[:1] and old.split()[0].upper() == "FROM":
            start = number
    if not lines or not lines[start].lstrip().upper().startswith("FROM"):
        raise SourceError("This does not look like a Dockerfile (there is no FROM line).")

    position = len(lines)
    for number in range(start + 1, len(lines)):
        words = lines[number].split()
        continued = lines[number - 1].rstrip().endswith("\\")
        if words and words[0].upper() in ("CMD", "ENTRYPOINT") and not continued:
            position = number
            break

    newline = "\r\n" if "\r\n" in text else "\n"
    if position == len(lines) and not lines[-1].endswith(("\n", "\r")):
        lines[-1] += newline
    lines.insert(position, line + newline)
    return "".join(lines), position + 1


def plan_env(text, name, value):
    """Set ENV name="value" in the last stage. Returns (new text, {"line", "after"}), or raises SourceError."""
    if not _NAME.match(name or ""):
        raise SourceError("The log does not say which variable is missing.")
    if not value or "\n" in value or "\r" in value:
        raise SourceError("Type the value on one line.")

    quoted = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
    line = "ENV " + name + '="' + quoted + '"'

    # Replace an earlier one-variable ENV line of the last stage, so it cannot override the new value.
    lines = text.splitlines(keepends=True)
    found = None
    for number, old in enumerate(lines):
        words = old.split()
        if words[:1] and words[0].upper() == "FROM":
            found = None
        elif re.match(r"\s*ENV\s+" + name + r"(=(\"[^\"]*\"|'[^']*'|\S*)|\s+[^=]*)\s*$", old, re.IGNORECASE):
            found = number
    if found is not None:
        ending = lines[found][len(lines[found].rstrip("\r\n")):]
        lines[found] = line + ending
        return "".join(lines), {"line": found + 1, "after": line}

    changed, number = insert_line(text, line)
    return changed, {"line": number, "after": line}


def plan_copy(text, folder, missing):
    """Add the COPY line for the file the app could not find. Returns (new text, {"line", "after"})."""
    missing = (missing or "").strip()
    if not _FILE.match(missing) or ".." in missing.split("/"):
        raise SourceError("The log does not name a file that can be copied safely.")

    relative = missing[2:] if missing.startswith("./") else missing
    choices = [os.path.basename(relative)] if relative.startswith("/") else [relative, os.path.basename(relative)]
    root = os.path.realpath(folder)
    source = ""
    for choice in choices:
        path = os.path.realpath(os.path.join(root, choice))
        if path.startswith(root + os.sep) and os.path.isfile(path):
            source = choice
            break
    if not source:
        raise SourceError("There is no " + os.path.basename(missing) + " in that folder, so there is nothing to "
                          "copy. Create the file first.")

    line = "COPY " + source + " " + (missing if missing.startswith("/") else "./" + relative)
    if line in (old.strip() for old in text.splitlines()):
        raise SourceError("The Dockerfile already has '" + line + "'. Check .dockerignore and WORKDIR.")

    changed, number = insert_line(text, line)
    return changed, {"line": number, "after": line}


def apply(client, container_name, folder, change, expected_hash, progress=lambda text: None, secret="", variable=""):
    """
    Write change(text) to the Dockerfile, build, test and replace the container. Returns a message or raises
    SourceError. `secret` (a typed value) is masked in everything returned.
    """
    def mask(message):
        if not secret:
            return message
        escaped = secret.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
        return message.replace(escaped, "***").replace(secret, "***")

    try:
        return mask(_apply(client, container_name, folder, change, expected_hash, progress, variable))
    except SourceError as error:
        raise SourceError(mask(str(error))) from None


def _apply(client, container_name, folder, change, expected_hash, progress, variable):
    name = sourcefix.DOCKERFILE
    text = sourcefix.read_file(folder, name)
    if sourcefix.fingerprint(text) != expected_hash:
        raise SourceError("The file changed since you looked at it. Look at it again, then apply.")
    changed = change(text)

    try:
        attrs = client.containers.get(container_name).attrs
    except Exception as error:
        raise SourceError("The container " + container_name + " could not be read (" + type(error).__name__ + ").")

    path = os.path.join(folder, name)
    saved = " A backup of the old file is " + sourcefix.backup_file(path) + "."
    sourcefix.write_file(path, changed)

    if "com.docker.compose.project" in (attrs["Config"].get("Labels") or {}):
        return ("Changed " + path + ". Finish with: docker compose up -d --build (run it in " + folder + ")."
                + saved)

    done = False
    try:
        tag = sourcefix.new_tag(attrs["Config"]["Image"], container_name)
        progress("Building " + tag)
        ok, output = sourcefix.build_image(folder, tag)
        if not ok:
            raise SourceError("The build failed, so the file was put back. " + output)

        progress("Testing " + tag + " on a copy")
        image_config = client.images.get(attrs["Image"]).attrs.get("Config") or {}
        settings = preflight.candidate_settings(preflight.without_env(attrs, variable), image_config)
        result = preflight.run_candidate(client, tag, settings, TEST_SECONDS, base=container_name)
        if not result["passed"]:
            raise SourceError("The new image failed the test (" + result["reason"] + "), so the file was put back "
                              "and your container was not touched.")
        done = True
    finally:
        if not done:
            sourcefix.write_file(path, text)

    progress("Replacing " + container_name)
    ok, message = preflight.replace_container(client, container_name, tag, variable)
    if not ok:
        raise SourceError("The file is fixed and " + tag + " passed the test, but " + message)
    return "Fixed " + path + " and " + message + saved
