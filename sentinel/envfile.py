"""
A tiny reader for ".env" files (standard library only).

A .env file holds settings, one per line:

    # a comment
    WEBHOOK_URL=https://example.com/hook
    export SENTINEL_TELEGRAM_TOKEN="123456:ABC..."

The settings are copied into the environment of the running program, so the
rest of Sentinel reads them with os.environ like any other setting.

A setting that is already set in the real environment is NOT replaced, so
`export WEBHOOK_URL=...` in the terminal always wins over the file.
"""

import os


def parse_line(line):
    """
    Turns one line of a .env file into (name, value).
    Returns None for blank lines, comments and lines that are not settings.
    """
    line = line.strip()

    if line == "" or line.startswith("#"):
        return None

    # The "export " prefix is allowed, so the same file works with `source`.
    if line.startswith("export "):
        line = line[len("export "):].lstrip()

    name, separator, value = line.partition("=")
    name = name.strip()

    if separator == "" or not is_valid_name(name):
        return None

    value = value.strip()

    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("\"", "'"):
        # "quoted value": keep everything inside the quotes, including "#".
        value = value[1:-1]
    elif " #" in value:
        # value  # comment: drop the comment (a "#" inside a URL has no space before it).
        value = value.split(" #", 1)[0].rstrip()

    return name, value


def is_valid_name(name):
    """A setting name is letters, digits and underscores, and does not start with a digit."""
    if name == "" or name[0].isdigit():
        return False

    return all(char.isalnum() or char == "_" for char in name)


def load_default_files(data_dir, environ=None):
    """
    Load the settings files DockerSentinel looks for, in this order:
      1. ".env" in the folder the command was started from
      2. ".env" in `data_dir` (the folder of the database), a fixed place that also
         works when the program is installed and started from anywhere
    A setting found earlier, or set in the real environment, is never replaced.
    Returns the names of the settings that were loaded.
    """
    loaded = []
    for path in (".env", os.path.join(data_dir, ".env")):
        loaded += load_env_file(path, environ)
    return loaded


def load_env_file(path=".env", environ=None):
    """
    Reads the file and adds its settings to the environment.

    Returns the names that were added. A missing or unreadable file is not
    an error: it just returns an empty list, so Sentinel runs fine without one.
    """
    if environ is None:
        environ = os.environ

    try:
        with open(path, encoding="utf-8", errors="replace") as file:
            lines = file.read().splitlines()
    except OSError:
        return []

    added = []

    for line in lines:
        parsed = parse_line(line)

        if parsed is None:
            continue

        name, value = parsed

        # The real environment wins over the file.
        if name in environ:
            continue

        environ[name] = value
        added.append(name)

    return added
