"""
Changes the user's source files, only when the user asks: one line of a Dockerfile or compose file in a folder they
added (a start command, or an image name), only if exactly one line matches and the file is unchanged since they looked.
A backup is kept next to the database, and the old file is put back when the build or the test fails.
"""

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
from datetime import datetime

from sentinel.diagnosis import changes
from sentinel.diagnosis.redact import redact
from sentinel.monitoring import naming
from sentinel.recovery import imagematch, preflight
from sentinel.storage import store


DOCKERFILE = "Dockerfile"
COMPOSE_FILES = ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")
MAX_FILE_BYTES = 100 * 1024
BUILD_TIMEOUT_SECONDS = 600
TEST_SECONDS = 10

# Command part of a correction -> the word that starts its line.
KEYWORDS = {"command": ("CMD", "command:"), "entrypoint": ("ENTRYPOINT", "entrypoint:")}
_DOCKER_LINE = re.compile(r"^(\s*)(CMD|ENTRYPOINT)(\s+)(.*?)(\s*)$", re.IGNORECASE)
_COMPOSE_LINE = re.compile(r"^(\s*)(command:|entrypoint:)(\s+)(.*?)(\s*)$")
# "FROM [--platform=x] image [AS stage]" and compose's "image: name" (quotes and a comment allowed).
_FROM_LINE = re.compile(r"^(\s*FROM\s+(?:--\S+\s+)*)(\S+)(.*)$", re.IGNORECASE)
_IMAGE_LINE = re.compile(r"""^(\s*image:\s+)(["']?)([^\s"'#]+)(["']?)(\s*(?:#.*)?)$""")


class SourceError(Exception):
    """A reason, fit to show the user, why the source could not be changed."""


def check_folder(folder):
    """The absolute path of a project folder, or SourceError."""
    folder = os.path.expanduser(str(folder or "").strip())
    if not os.path.isabs(folder) or not os.path.isdir(folder):
        raise SourceError("Enter the full path of the folder that holds your Dockerfile or compose file.")
    folder = os.path.realpath(folder)
    if not source_files(folder):
        raise SourceError("There is no Dockerfile or compose file in that folder.")
    return folder


def source_files(folder):
    """The names of the editable files in `folder`. Links are never followed."""
    found = []
    for name in (DOCKERFILE,) + COMPOSE_FILES:
        path = os.path.join(folder, name)
        if os.path.isfile(path) and not os.path.islink(path) and os.path.getsize(path) <= MAX_FILE_BYTES:
            found.append(name)
    return found


def is_dockerfile(name):
    """True for a Dockerfile name: "Dockerfile", "Dockerfile.dev", "api/Dockerfile", "app.dockerfile"."""
    base = os.path.basename(name).lower()
    return base.startswith("dockerfile") or base.endswith(".dockerfile")


def resolve_source(folder, name):
    """
    The full path of an editable file: one of source_files, or a Dockerfile in a sub-folder of the project
    (a compose build context). The path must stay inside `folder`, with no link on the way. Raises SourceError.
    """
    if name in source_files(folder):
        return os.path.join(folder, name)

    parts = name.replace("\\", "/").split("/")
    if ".." in parts or name.startswith("/") or not is_dockerfile(name):
        raise SourceError("That file cannot be edited.")
    path = folder
    for part in parts:
        path = os.path.join(path, part)
        if os.path.islink(path):
            raise SourceError("That file cannot be edited.")
    if not os.path.isfile(path) or os.path.getsize(path) > MAX_FILE_BYTES:
        raise SourceError("That file cannot be edited.")
    if os.path.commonpath([os.path.realpath(path), os.path.realpath(folder)]) != os.path.realpath(folder):
        raise SourceError("That file cannot be edited.")
    return path


def read_file(folder, name):
    """The text of an editable file (see resolve_source), with line endings kept."""
    with open(resolve_source(folder, name), encoding="utf-8", errors="replace", newline="") as file:
        return file.read()


def write_file(path, text):
    with open(path, "w", encoding="utf-8", newline="") as file:
        file.write(text)


def fingerprint(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_value(value, dockerfile):
    """(argument list, "list" or "text") for the part after CMD / command:, or (None, "")."""
    if value.endswith("\\") or value == "":
        return None, ""             # spread over several lines: left to the user
    if value.startswith("["):
        try:
            items = json.loads(value)
        except ValueError:
            return None, ""
        return ([str(item) for item in items], "list")
    if dockerfile:
        return ["/bin/sh", "-c", value], "text"
    if value[0] in "\"'|>&*" or " #" in value:
        return None, ""
    try:
        return shlex.split(value), "text"
    except ValueError:
        return None, ""


def command_lines(text, dockerfile):
    """
    Every start command written in the file, as (line number from 0, keyword,
    arguments, form). In a Dockerfile only the last build stage counts.
    """
    found = []
    pattern = _DOCKER_LINE if dockerfile else _COMPOSE_LINE
    for number, line in enumerate(text.splitlines()):
        if dockerfile and line.lstrip().upper().startswith("FROM "):
            found = []
            continue
        match = pattern.match(line)
        if match is None:
            continue
        argv, form = parse_value(match.group(4), dockerfile)
        if argv is not None:
            keyword = match.group(2).upper() if dockerfile else match.group(2)
            found.append((number, keyword, argv, form))
    return found


def rewrite(argv, form, dockerfile):
    """The new text after the keyword, written the same way as before."""
    if form == "list":
        return json.dumps(argv)
    if dockerfile:
        if len(argv) == 3 and argv[:2] == ["/bin/sh", "-c"]:
            return argv[2]
        return json.dumps(argv)
    return shlex.join(argv)


def plan_change(text, dockerfile, old, new):
    """
    The one-line changes that turn the `old` start command ({"command", "entrypoint"}) into the `new` one.
    Returns (new file text, [{"line", "before", "after"}]), or raises SourceError.
    """
    lines = text.splitlines(keepends=True)
    found = command_lines(text, dockerfile)
    edits = []

    for part, keywords in KEYWORDS.items():
        if old.get(part) == new.get(part):
            continue
        keyword = keywords[0] if dockerfile else keywords[1]
        matches = [item for item in found if item[1] == keyword and item[2] == old.get(part)]
        if not matches and any(item[1] == keyword and item[2] == new.get(part) for item in found):
            raise SourceError("This file already has the corrected command. Build the image again.")
        if len(matches) != 1 or not new.get(part):
            raise SourceError("The wrong command is not written on a single line of this file, so there is "
                              "nothing safe to change here.")

        number, _, _, form = matches[0]
        before = lines[number].rstrip("\r\n")
        ending = lines[number][len(before):]
        match = (_DOCKER_LINE if dockerfile else _COMPOSE_LINE).match(before)
        after = match.group(1) + match.group(2) + match.group(3) + rewrite(new[part], form, dockerfile)
        lines[number] = after + ending
        edits.append({"line": number + 1, "before": before, "after": after})

    if not edits:
        raise SourceError("There is no difference to apply.")
    return "".join(lines), edits


def describe_source(folder, old, new):
    """
    The files of the folder for the interface: their text (secrets hidden),
    a fingerprint, and either the change that would fix them or why not.
    """
    files = []
    for name in source_files(folder):
        text = read_file(folder, name)
        entry = {"name": name, "text": redact(text), "hash": fingerprint(text), "changes": [], "problem": ""}
        try:
            _, edits = plan_change(text, name == DOCKERFILE, old, new)
            entry["changes"] = [dict(edit, before=redact(edit["before"]), after=redact(edit["after"]))
                                for edit in edits]
        except SourceError as error:
            entry["problem"] = str(error)
        files.append(entry)
    return files


def new_tag(image, container, now=None):
    """A new image name for the rebuilt image; the old image is left as it is."""
    base = changes.image_without_tag(image or "")
    if base == "" or base.startswith("sha256") or "@" in base:
        base = naming.clean_name(container).lower()
    return base + ":sentinel-fix-" + (now or datetime.now()).strftime(naming.STAMP_FORMAT)


def build_image(folder, tag):
    """(ok, last lines of the output) of `docker build`."""
    command = ["docker", "build", "-f", os.path.join(folder, DOCKERFILE), "-t", tag, folder]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=BUILD_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, str(error)
    output = (result.stdout + "\n" + result.stderr).strip().splitlines()
    return result.returncode == 0, "\n".join(output[-8:])


def backup_file(path):
    """Copy the file into the backups folder of Sentinel's data folder."""
    folder = os.path.join(os.path.dirname(os.path.abspath(store.get_db_path())), "backups")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    stamp = datetime.now().strftime(naming.STAMP_FORMAT)
    backup = os.path.join(folder, os.path.basename(os.path.dirname(path)) + "-" + os.path.basename(path) + "-" + stamp)
    shutil.copy2(path, backup)
    return backup


def apply_fix(client, container_name, folder, name, expected_hash, old, new, progress=lambda text: None, image=""):
    """
    Change the file, then (unless Docker Compose manages the container) build,
    test and replace. Returns a message for the user, or raises SourceError.
    """
    text = read_file(folder, name)
    if fingerprint(text) != expected_hash:
        raise SourceError("The file changed since you looked at it. Look at it again, then apply.")
    changed, _ = plan_change(text, name == DOCKERFILE, old, new)

    try:
        attrs = client.containers.get(container_name).attrs
    except Exception as error:
        raise SourceError("The container " + container_name + " could not be read (" + type(error).__name__ + ").")

    path = os.path.join(folder, name)
    backup = backup_file(path)
    write_file(path, changed)
    saved = " A backup of the old file is " + backup + "."

    labels = (attrs.get("Config") or {}).get("Labels") or {}
    if name != DOCKERFILE or "com.docker.compose.project" in labels:
        return ("Changed " + name + ". Docker Compose manages this kind of project, so finish with: "
                "docker compose up -d --build (run it in " + folder + ")." + saved)

    done = False
    try:
        tag = new_tag(image or attrs["Config"]["Image"], container_name)
        progress("Building " + tag)
        ok, output = build_image(folder, tag)
        if not ok:
            raise SourceError("The build failed, so the file was put back. " + output)

        progress("Testing " + tag + " on a copy")
        image_config = client.images.get(attrs["Image"]).attrs.get("Config") or {}
        settings = preflight.candidate_settings(attrs, image_config)
        result = preflight.run_candidate(client, tag, settings, TEST_SECONDS, one_shot=True, base=container_name)
        if not result["passed"]:
            raise SourceError("The new image failed the test (" + result["reason"] + "), so the file was put back "
                              "and your container was not touched.")
        done = True
    finally:
        if not done:
            write_file(path, text)

    progress("Replacing " + container_name)
    ok, message = preflight.replace_container(client, container_name, tag)
    if not ok:
        raise SourceError("The file is fixed and " + tag + " passed the test, but " + message)
    return "Fixed " + name + ", built " + tag + " and " + message + saved


# -- a wrong image name (the owner chose a nearby real image) ----------------------

def plan_image_change(text, dockerfile, wrong, new, only_line=None):
    """
    The one-line change that replaces the image `wrong` by `new`: a "FROM" line or an "image:" line. `only_line` (from 1)
    picks one of several lines naming the same image. Returns (new file text, edits), or raises SourceError when the name
    is not on exactly one line (for example it comes from a variable).
    """
    lines = text.splitlines(keepends=True)
    matches = []
    already = 0

    for number, line in enumerate(lines):
        body = line.rstrip("\r\n")
        found = (_FROM_LINE if dockerfile else _IMAGE_LINE).match(body)
        if found is None:
            continue
        current = found.group(2) if dockerfile else found.group(3)
        if "$" in current:
            continue
        if imagematch.same_reference(current, wrong) and (only_line is None or number + 1 == only_line):
            matches.append((number, body, found))
        elif imagematch.same_reference(current, new):
            already += 1

    if not matches and already == 1:
        raise SourceError("This file already uses " + new + ". Start the container again.")
    if len(matches) != 1:
        raise SourceError("The image " + wrong + " is not written on exactly one line of this file, so there is "
                          "nothing safe to change here.")

    number, before, found = matches[0]
    if dockerfile:
        after = found.group(1) + new + found.group(3)
    else:
        after = found.group(1) + found.group(2) + new + found.group(4) + found.group(5)
    ending = lines[number][len(before):]
    lines[number] = after + ending
    return "".join(lines), [{"line": number + 1, "before": before, "after": after}]


def change_image_line(folder, name, expected_hash, wrong, chosen, line=None):
    """
    Replace the image `wrong` by `chosen` in the file `name` of `folder` (one line, backup kept) and return the backup path.
    No build, no container. Raises SourceError when the file changed since it was checked or the line is not safe to change.
    """
    text = read_file(folder, name)
    if fingerprint(text) != expected_hash:
        raise SourceError("The file changed since it was checked. Check it again, then choose.")
    changed, _ = plan_image_change(text, is_dockerfile(name), wrong, chosen, line)

    path = resolve_source(folder, name)
    backup = backup_file(path)
    write_file(path, changed)
    return backup


def describe_image_source(folder, wrong, new):
    """
    Like describe_source, for an image change: each file with its text (secrets
    hidden), a fingerprint, and the change it would get or why it cannot.
    """
    files = []
    for name in source_files(folder):
        text = read_file(folder, name)
        entry = {"name": name, "text": redact(text), "hash": fingerprint(text), "changes": [], "problem": ""}
        try:
            _, edits = plan_image_change(text, is_dockerfile(name), wrong, new)
            entry["changes"] = [dict(edit, before=redact(edit["before"]), after=redact(edit["after"]))
                                for edit in edits]
        except SourceError as error:
            entry["problem"] = str(error)
        files.append(entry)
    return files


def apply_image_fix(client, container_name, wrong, chosen, folder="", name="", expected_hash="",
                    progress=lambda text: None):
    """
    The owner chose `chosen` instead of `wrong`: pull it (nothing changes if that fails), change the line in `name` (backup
    kept), then for Docker Compose say which command finishes it, else test it with the container's settings and replace
    the container. The file is put back if the test fails. Returns a message or raises SourceError.
    """
    changed = None
    text = ""
    if name:
        text = read_file(folder, name)
        if fingerprint(text) != expected_hash:
            raise SourceError("The file changed since you looked at it. Look at it again, then apply.")
        changed, _ = plan_image_change(text, name == DOCKERFILE, wrong, chosen)

    try:
        attrs = client.containers.get(container_name).attrs
    except Exception as error:
        raise SourceError("The container " + container_name + " could not be read (" + type(error).__name__ + ").")

    progress("Pulling " + chosen)
    try:
        client.images.pull(chosen)
    except Exception as error:
        raise SourceError("The image " + chosen + " could not be pulled (" + type(error).__name__ + "), so nothing "
                          "was changed.")

    saved = ""
    if changed is not None:
        path = os.path.join(folder, name)
        saved = " A backup of the old file is " + backup_file(path) + "."
        write_file(path, changed)

    labels = (attrs.get("Config") or {}).get("Labels") or {}
    if "com.docker.compose.project" in labels or (name and name != DOCKERFILE):
        where = " (run it in " + folder + ")" if folder else ""
        done = "Changed " + name + ". " if changed is not None else "Pulled " + chosen + ". "
        change = "" if changed is not None else "Change the image to " + chosen + " in your compose file, then "
        return done + "Docker Compose manages this container, so " + change + "finish with: docker compose up -d" + where + "." + saved

    done = False
    try:
        progress("Testing " + chosen + " with your container's settings")
        settings = preflight.candidate_settings(attrs, {})
        result = preflight.run_candidate(client, chosen, settings, TEST_SECONDS, one_shot=True, base=container_name)
        if not result["passed"]:
            raise SourceError("The image failed the test (" + result["reason"] + "), so the file was put back and "
                              "your container was not touched.")
        done = True
    finally:
        if not done and changed is not None:
            write_file(path, text)

    progress("Replacing " + container_name)
    ok, message = preflight.replace_container(client, container_name, chosen)
    if not ok:
        raise SourceError("The image " + chosen + " passed the test, but " + message)
    return ("Used " + chosen + " instead of " + wrong + (" and fixed " + name if changed is not None else "") +
            ": " + message + saved)
