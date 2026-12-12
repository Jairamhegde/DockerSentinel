"""
Desktop notifications (Linux).

A pop-up on the screen of the person running Sentinel, through "notify-send"
(part of libnotify, present on common Linux desktops). Nothing leaves the
computer. On by default; SENTINEL_DESKTOP=0 (or the switch in Settings)
turns it off.

  - "needs you" alerts stay on screen until dismissed
  - at most one "failed" pop-up per container per minute (crash loops)
  - log text is passed as plain text, with password-like values hidden
"""

import os
import shutil
import subprocess
import sys
import threading
import time

from sentinel.diagnosis.redact import redact


REPEAT_SECONDS = 60
MAX_BODY = 200
# Kinds that are limited to one per container per REPEAT_SECONDS.
NOISY_KINDS = ("failed", "failed_again")


def is_available():
    """True when this computer can show pop-ups."""
    return sys.platform.startswith("linux") and shutil.which("notify-send") is not None


def is_enabled():
    return os.environ.get("SENTINEL_DESKTOP", "").strip() != "0"


def clean(text):
    """Plain text for a pop-up: secrets hidden, markup characters escaped."""
    text = redact(text)
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build_command(kind, title, lines):
    body = "\n".join(line for line in lines if line)
    if len(body) > MAX_BODY:
        body = body[:MAX_BODY - 3] + "..."
    urgency = "critical" if kind == "cannot_recover" else "normal"

    return ["notify-send", "--app-name=DockerSentinel", "--urgency=" + urgency, "--icon=dialog-warning",
            "--", "DockerSentinel: " + clean(title), clean(body)]


def run(command):
    """(ok, message) of one notify-send call. Never raises."""
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, "The pop-up could not be shown: " + type(error).__name__
    if result.returncode != 0:
        return False, "The pop-up could not be shown: " + (result.stderr.strip()[:200] or "notify-send failed")
    return True, "A test pop-up was sent. Look at your screen."


class Desktop:
    """Sends pop-ups in the background, so monitoring never waits for them."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.shown = {}             # container -> time of its last noisy pop-up

    def __call__(self, kind, title, lines, container=None):
        if not is_enabled() or not is_available():
            return

        if kind in NOISY_KINDS and container:
            now = self.clock()
            if now - self.shown.get(container, -REPEAT_SECONDS) < REPEAT_SECONDS:
                return
            self.shown[container] = now

        threading.Thread(target=run, args=(build_command(kind, title, lines),), daemon=True).start()
