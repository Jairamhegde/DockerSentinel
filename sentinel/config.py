"""
Settings that can be changed from the interface, kept in "config.json" next to the database.
apply() copies them into the environment variables the rest of Sentinel reads; a real environment
variable always wins. Secrets are stored here (not in SQLite) and never sent back to the interface.
"""

import json
import os
import shutil
from datetime import timedelta

from sentinel.notifications import alerts
from sentinel.storage import store


class ConfigError(ValueError):
    """A setting has a value that is not allowed. The message is shown to the user."""


FIELDS = [
    {"key": "webhook_url", "env": "WEBHOOK_URL", "type": "url", "secret": True,
     "label": "Webhook address", "group": "alerts",
     "help": "Every alert is also sent to this http(s) address (Slack, Discord, your own service...)."},
    {"key": "desktop_notifications", "env": "SENTINEL_DESKTOP", "type": "int", "secret": False, "default": 1,
     "min": 0, "max": 1, "label": "Desktop notifications", "group": "alerts",
     "help": "A pop-up on this computer (Linux). 1 is on, 0 is off."},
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
    {"key": "rollback_match_percent", "env": "SENTINEL_ROLLBACK_MATCH", "type": "int", "secret": False,
     "default": 60, "min": 0, "max": 100, "label": "Match needed to roll back (%)",
     "group": "recovery", "help": "Roll back only when the failing version is more than this much like the last "
     "good one. 0 rolls back unless nothing matches."},
    {"key": "rollback_match_env_percent", "env": "SENTINEL_ROLLBACK_MATCH_ENV", "type": "int", "secret": False,
     "default": 80, "min": 0, "max": 100, "label": "Match needed to roll back a missing variable (%)",
     "group": "recovery", "help": "When a variable is missing or invalid, roll back only above this."},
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
    alerts.ALERT_TYPES, or "none". Returns it in a fixed order. Returns "" (meaning
    "all of them", the default) when every kind is on, so the default is never stored.
    """
    if not isinstance(value, str):
        raise ConfigError(field["label"] + " must be a list of alert kinds.")

    wanted = [part.strip().lower() for part in value.split(",") if part.strip() != ""]
    if wanted == ["none"]:
        return "none"

    for part in wanted:
        if part not in alerts.ALERT_TYPES:
            raise ConfigError("Unknown alert kind: " + part[:40])

    ordered = [kind for kind in alerts.ALERT_TYPES if kind in wanted]
    if len(ordered) == len(alerts.ALERT_TYPES):
        return ""
    return ",".join(ordered) if ordered else "none"


def load():
    """
    Read the saved settings as {key: value}. A missing or unreadable file gives an empty result
    (save() keeps a copy of an unreadable one); unknown or invalid entries are ignored.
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
    Change settings from {key: new value}: a value sets it, "" clears it, None keeps a saved secret.
    Every value is checked first; if one is wrong NOTHING is written. Returns the settings now saved.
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
    os.replace(temporary, path)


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
    The settings as the interface may see them. Secrets are NEVER included, only "has_value";
    "external" is True when the environment overrides the saved value.
    """
    saved = load()
    view = []
    for field in FIELDS:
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
    Make the saved settings take effect: copy them into the environment (without replacing a variable
    set outside) and update the recovery time limits read at import. Safe to call repeatedly.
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
            os.environ.pop(name, None)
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
    engine.ROLLBACK_MATCH = int(number_setting("rollback_match_percent"))
    engine.ROLLBACK_MATCH_ENV = int(number_setting("rollback_match_env_percent"))
    engine.CRASH_THRESHOLD = int(number_setting("crash_threshold"))
    engine.CRASH_PERIOD = timedelta(minutes=float(number_setting("crash_period_minutes")))
