"""
Names of containers that Sentinel itself creates or keeps.

Two kinds exist, and the watchers must never treat them as "problems"
(otherwise a kept failed container would raise a new failure ticket, and a
test container that is meant to fail would trigger a repair):

  <name>-failed-<YYYYmmdd-HHMMSS>[-N]       the old container Sentinel kept when it
                                            rolled <name> back (for debugging)
  <name>-previous-<YYYYmmdd-HHMMSS>[-N]     the container that "sentinel try-image --replace"
                                            replaced with a new, tested image
  <name>-sentinel-try-<YYYYmmdd-HHMMSS>[-N] a short-lived test container started by
                                            "sentinel try-image"

Only this exact shape counts, so an ordinary container called "my-failed-app"
is still watched. Pure functions, no Docker.
"""

import re
from datetime import datetime

STAMP_FORMAT = "%Y%m%d-%H%M%S"

MARKERS = ("failed", "previous")
_ARCHIVE = re.compile(r"^(?P<owner>.+)-(?P<marker>failed|previous)-\d{8}-\d{6}(?:-\d+)?$")
_CANDIDATE = re.compile(r"^(?P<owner>.+)-sentinel-try-\d{8}-\d{6}(?:-\d+)?$")

# Docker container names: letters, digits, "_", ".", "-" and not starting with a symbol.
_NOT_ALLOWED = re.compile(r"[^A-Za-z0-9_.-]")


def clean_name(text):
    """
    Turn any text (for example an image name like "ghcr.io/me/app:1.2") into
    something Docker accepts as the start of a container name.
    """
    cleaned = _NOT_ALLOWED.sub("-", str(text or "")).strip("-._")
    return cleaned or "container"


def archive_name(name, now=None, suffix=0, marker="failed"):
    """
    The name under which a container is kept: "web" -> "web-failed-20261206-101530"
    (marker "failed") or "web-previous-20261206-101530" (marker "previous").
    `suffix` (2, 3, ...) is added when that name is already taken.
    """
    if marker not in MARKERS:
        raise ValueError("unknown marker: " + str(marker))
    stamp = (now or datetime.now()).strftime(STAMP_FORMAT)
    ending = "-" + str(suffix) if suffix > 1 else ""
    return name + "-" + marker + "-" + stamp + ending


def candidate_name(base, now=None, suffix=0):
    """
    The name of a test container: "web" -> "web-sentinel-try-20261206-101530".
    """
    stamp = (now or datetime.now()).strftime(STAMP_FORMAT)
    ending = "-" + str(suffix) if suffix > 1 else ""
    return clean_name(base) + "-sentinel-try-" + stamp + ending


def archive_owner(name):
    """
    The original name of a kept container ("web-failed-20261206-101530" -> "web"),
    or None when `name` is not a kept container.
    """
    match = _ARCHIVE.match(name or "")
    return match.group("owner") if match else None


def archive_marker(name):
    """
    "failed" or "previous" for a kept container, None for any other name.
    """
    match = _ARCHIVE.match(name or "")
    return match.group("marker") if match else None


def is_archived(name):
    """True for a container Sentinel kept after a rollback."""
    return archive_owner(name) is not None


def is_candidate(name):
    """True for a test container made by "sentinel try-image"."""
    return _CANDIDATE.match(name or "") is not None


def is_sentinel_made(name):
    """True for any container Sentinel made itself; the watchers skip these."""
    return is_archived(name) or is_candidate(name)
