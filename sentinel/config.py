"""
Settings that can be changed from the interface.

Until now every setting was an environment variable (SENTINEL_TELEGRAM_TOKEN,
WEBHOOK_URL, ...). This module lets the user change them in the interface and
keeps them in one file, "config.json", next to the database.

How the pieces fit together:
  - Every setting is described once in FIELDS (name, environment variable,
    type, allowed range, whether it is a secret).
  - save() checks the values and writes the file. The file is readable by its
    owner only, and the write is atomic (a crash can never leave half a file).
  - apply() copies the values into the environment variables the rest of
    Sentinel already reads, and updates the few numbers that were read only
    once at start-up (the recovery time limits). So nothing else in Sentinel
    needs to know that this file exists.
  - A variable that is set in the real environment (a terminal, systemd, Docker)
    always wins over the file, exactly like for a ".env" file. The interface
    shows such a setting as "set by the environment".
  - Secrets (the webhook address) are never sent back to the interface: it only
    learns whether they are set.
  - The SENDING side (the mail server and its password, the Telegram bot token)
    belongs to whoever runs DockerSentinel. Those fields have "gui": False: the
    interface does not list them and refuses to change them. They are set once in
    the environment or in a ".env" file (see ".env.example"), which git ignores.

Secrets are stored here and NOT in the SQLite database, which is copied and
backed up more often.
"""

import json
import os
import shutil
from datetime import timedelta

from sentinel.accounts import users
from sentinel.storage import store


class ConfigError(ValueError):
    """A setting has a value that is not allowed. The message is shown to the user."""


# One entry per setting. "default" is what Sentinel uses when nothing is set.
FIELDS = [
    {"key": "telegram_token", "env": "SENTINEL_TELEGRAM_TOKEN", "type": "text", "secret": True, "gui": False,
     "label": "Telegram bot token", "group": "alerts",
     "help": "Create a bot with @BotFather in Telegram and paste its token here."},
    {"key": "webhook_url", "env": "WEBHOOK_URL", "type": "url", "secret": True,
     "label": "Webhook address", "group": "alerts",
     "help": "Every alert is also sent to this http(s) address (Slack, Discord, your own service...)."},
    {"key": "smtp_host", "env": "SENTINEL_SMTP_HOST", "type": "text", "secret": False, "gui": False,
     "label": "Email server", "group": "email", "help": "SMTP host name. Leave empty to turn email off."},
    {"key": "smtp_port", "env": "SENTINEL_SMTP_PORT", "type": "int", "secret": False, "gui": False, "default": 587,
     "min": 1, "max": 65535, "label": "Email server port", "group": "email", "help": ""},
    {"key": "smtp_user", "env": "SENTINEL_SMTP_USER", "type": "text", "secret": False, "gui": False,
     "label": "Email user name", "group": "email", "help": ""},
    {"key": "smtp_password", "env": "SENTINEL_SMTP_PASSWORD", "type": "text", "secret": True, "gui": False,
     "label": "Email password", "group": "email", "help": ""},
    {"key": "smtp_from", "env": "SENTINEL_SMTP_FROM", "type": "text", "secret": False, "gui": False,
     "label": "Email sender address", "group": "email", "help": "Defaults to the user name."},
    {"key": "alert_kinds", "env": "SENTINEL_ALERT_KINDS", "type": "kinds", "secret": False,
     "label": "Alerts to send", "group": "alerts",
     "help": "Which kinds of alert are sent at all, on every channel. Empty means all of them."},
    {"key": "stable_seconds", "env": "SENTINEL_STABLE_SECONDS", "type": "float", "secret": False,
     "default": 30, "min": 5, "max": 3600, "label": "Seconds a container must run to count as good",
     "group": "recovery",
     "help": "A run that lasts this long (and is healthy) becomes the version to roll back to, "
             "and confirms a recovery."},
    {"key": "incident_minutes", "env": "SENTINEL_INCIDENT_MINUTES", "type": "float", "secret": False,
     "default": 10, "min": 0.1, "max": 1440, "label": "Minutes that make a failure 'the same incident'",
     "group": "recovery", "help": "A failure within this time of the last one is counted as failing again."},
    {"key": "crash_threshold", "env": "SENTINEL_CRASH_THRESHOLD", "type": "int", "secret": False,
     "default": 5, "min": 1, "max": 100, "label": "Crashes before auto-recovery pauses",
     "group": "recovery", "help": "More crashes than this within the period below stop automatic repair."},
    {"key": "crash_period_minutes", "env": "SENTINEL_CRASH_PERIOD_MINUTES", "type": "float", "secret": False,
     "default": 60, "min": 1, "max": 1440, "label": "Period for counting crashes (minutes)",
     "group": "recovery", "help": ""},
    {"key": "memory_interval", "env": "SENTINEL_MEMORY_INTERVAL", "type": "int", "secret": False,
     "default": 30, "min": 5, "max": 3600, "label": "Seconds between memory checks",
     "group": "recovery", "help": ""},
    {"key": "retention_days", "env": "SENTINEL_RETENTION_DAYS", "type": "int", "secret": False,
     "default": 0, "min": 0, "max": 3650, "label": "Delete data older than (days)", "group": "data",
     "help": "0 keeps everything until you remove it yourself."},
]

FIELDS_BY_KEY = {field["key"]: field for field in FIELDS}

# The environment values this module put there itself (name -> value). It lets
# apply() tell "I set this earlier" apart from "the user set this outside".
_applied = {}


def config_path():
    """
    Where the settings file is: next to the database, so both move together
    (and tests that use a temporary database never touch the real settings).
    """
    return os.path.join(os.path.dirname(store.get_db_path()), "config.json")


def validate(field, value):
    """
    Check one value against its field and return it in its final form
    (numbers as numbers, text trimmed). "" or None means "not set" and is
    returned as "". Raises ConfigError with a readable message otherwise.
    """
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return ""

    kind = field["type"]
    label = field["label"]

    if kind == "kinds":
        return validate_kinds(field, value)

    if kind in ("text", "url"):
        if not isinstance(value, str):
            raise ConfigError(label + " must be text.")
        value = value.strip()
        if len(value) > 500:
            raise ConfigError(label + " is too long.")
        if "\n" in value or "\r" in value:
            raise ConfigError(label + " must be on one line.")
        if kind == "url":
            from sentinel.notifications import webhook
            if not webhook.is_valid_url(value):
                raise ConfigError(label + " must be a full http:// or https:// address.")
        return value

    # numbers: bool is a subclass of int in Python, but "true" is not a number here
    if isinstance(value, bool):
        raise ConfigError(label + " must be a number.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ConfigError(label + " must be a number.")
    if number != number or number in (float("inf"), float("-inf")):
        raise ConfigError(label + " must be a number.")

    if kind == "int":
        if number != int(number):
            raise ConfigError(label + " must be a whole number.")
        number = int(number)

    if number < field["min"] or number > field["max"]:
        raise ConfigError(label + " must be between " + str(field["min"]) + " and " + str(field["max"]) + ".")
    return number


def validate_kinds(field, value):
    """
    The alert kinds that stay switched on: a comma separated list of the kinds in
    users.ALERT_TYPES, or "none". Returns it in a fixed order. Returns "" (meaning
    "all of them", the default) when every kind is on, so the default is never stored.
    """
    if not isinstance(value, str):
        raise ConfigError(field["label"] + " must be a list of alert kinds.")

    wanted = [part.strip().lower() for part in value.split(",") if part.strip() != ""]
    if wanted == ["none"]:
        return "none"

    for part in wanted:
        if part not in users.ALERT_TYPES:
            raise ConfigError("Unknown alert kind: " + part[:40])

    ordered = [kind for kind in users.ALERT_TYPES if kind in wanted]
    if len(ordered) == len(users.ALERT_TYPES):
        return ""
    return ",".join(ordered) if ordered else "none"


def load():
    """
    Read the saved settings: {key: value} for the settings that are set.
    A missing file is normal (nothing saved yet). An unreadable file gives
    an empty result; save() keeps a copy of it so nothing is lost silently.
    Unknown or invalid entries are ignored, so an old file never breaks start-up.
    """
    try:
        with open(config_path(), "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError):
        return {}

    if not isinstance(raw, dict):
        return {}

    values = {}
    for key, value in raw.items():
        field = FIELDS_BY_KEY.get(key)
        if field is None:
            continue
        try:
            checked = validate(field, value)
        except ConfigError:
            continue
        if checked != "":
            values[key] = checked
    return values


def save(updates):
    """
    Change settings. `updates` is {key: new value}:
      - a value sets it
      - "" clears it
      - for a secret, None (or leaving it out) keeps the saved value
    Every value is checked first; if one is wrong NOTHING is written.
    Returns the settings now saved.
    """
    if not isinstance(updates, dict):
        raise ConfigError("Settings must be an object.")

    current = load()
    changed = dict(current)

    for key, value in updates.items():
        field = FIELDS_BY_KEY.get(key)
        if field is None:
            raise ConfigError("Unknown setting: " + str(key))
        if value is None and field["secret"]:
            continue
        checked = validate(field, value)
        if checked == "":
            changed.pop(key, None)
        else:
            changed[key] = checked

    write_file(changed)
    return changed


def write_file(values):
    """
    Write the settings file atomically and readable by its owner only.
    If an unreadable file is already there, it is first copied to
    "config.json.unreadable" so the old content can still be recovered.
    """
    path = config_path()
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)

    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                json.load(handle)
        except (OSError, ValueError):
            shutil.copy2(path, path + ".unreadable")

    temporary = path + ".tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(values, handle, indent=2, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)     # atomic: readers see the old or the new file, never half


def env_is_external(field):
    """
    True when the environment variable of this setting was set by the user
    outside Sentinel (so it wins over the saved value).
    """
    name = field["env"]
    value = os.environ.get(name, "")
    if value == "":
        return False        # an empty variable (e.g. "WEBHOOK_URL=" in a .env file) means "not set"
    return value != _applied.get(name)


def public_view():
    """
    The settings as the interface may see them: one dictionary per setting that
    the interface is allowed to change (see "gui" in FIELDS).
    Secret values are NEVER included, only "has_value". "external" is True
    when the environment overrides the saved value.
    """
    saved = load()
    view = []
    for field in FIELDS:
        if field.get("gui") is False:
            continue        # sender-side settings are never shown in the interface
        key = field["key"]
        external = env_is_external(field)
        has_value = key in saved or external
        item = {
            "key": key,
            "label": field["label"],
            "group": field["group"],
            "help": field["help"],
            "type": field["type"],
            "secret": field["secret"],
            "default": field.get("default"),
            "min": field.get("min"),
            "max": field.get("max"),
            "has_value": has_value,
            "external": external,
            "env": field["env"],
            "value": None if field["secret"] else saved.get(key, ""),
        }
        view.append(item)
    return view


def apply():
    """
    Make the saved settings take effect in the running program:
      1. copy them into the environment variables Sentinel reads,
         without replacing a variable the user set outside;
      2. update the recovery time limits that were read once at import.
    Safe to call as often as needed (at start, and after every save).
    """
    saved = load()

    for field in FIELDS:
        name = field["env"]
        if env_is_external(field):
            continue
        if field["key"] in saved:
            value = str(saved[field["key"]])
            os.environ[name] = value
            _applied[name] = value
        elif name in _applied:
            os.environ.pop(name, None)      # it was cleared in the interface
            del _applied[name]

    apply_limits()


def number_setting(key):
    """
    The effective value of a numeric setting: the environment (which may hold
    the saved value) or the default when it is unset or invalid.
    """
    field = FIELDS_BY_KEY[key]
    try:
        return validate(field, os.environ.get(field["env"], "")) or field["default"]
    except ConfigError:
        return field["default"]


def apply_limits():
    """
    The recovery limits are module-level numbers read once when Sentinel
    starts. Set them again from the current settings so a change made in the
    interface works without restarting the program.
    """
    from sentinel.monitoring import tracker
    from sentinel.recovery import engine

    tracker.GOOD_AFTER_SECONDS = float(number_setting("stable_seconds"))
    engine.RECOVERED_AFTER = tracker.GOOD_AFTER_SECONDS
    engine.INCIDENT_WINDOW = timedelta(minutes=float(number_setting("incident_minutes")))
    engine.CRASH_THRESHOLD = int(number_setting("crash_threshold"))
    engine.CRASH_PERIOD = timedelta(minutes=float(number_setting("crash_period_minutes")))
