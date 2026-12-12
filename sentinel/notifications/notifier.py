"""
Notifier.

Every alert is printed, shown as a desktop pop-up (see desktop.py) and, when a
webhook address is set, queued for delivery to it (see webhook.py and
outbox.py). Both are sent from background threads, so a slow network never
delays diagnosis or recovery.
"""

import os
import threading

from sentinel.diagnosis.redact import redact
from sentinel.notifications import alerts, outbox, webhook


MAX_MESSAGE_LENGTH = 4000

ICONS = {
    "failed": "\U0001F534",          # red circle
    "failed_again": "\u26a0\ufe0f",  # warning sign
    "recovered": "\u2705",           # check mark
    "cannot_recover": "\U0001F198",  # SOS
    "memory_leak": "\U0001F9E0",     # brain (memory)
    "info": "\u2139\ufe0f",
}


def alert_enabled(kind):
    """
    False when this kind of alert was switched off in Settings (SENTINEL_ALERT_KINDS).
    Unset means every kind is on; "none" means every kind is off. System messages
    ("info") are never switched off: they are not alerts about containers.
    """
    if kind in alerts.SYSTEM_KINDS:
        return True

    setting = os.environ.get("SENTINEL_ALERT_KINDS", "").strip().lower()
    if setting == "":
        return True
    if setting == "none":
        return False
    return kind in [part.strip() for part in setting.split(",")]


def format_message(kind, title, lines):
    """
    The plain text of an alert (the "text" of the webhook message).
    """
    text = ICONS.get(kind, "") + " DockerSentinel: " + title
    for line in lines:
        if line:
            text += "\n" + line
    if len(text) > MAX_MESSAGE_LENGTH:
        text = text[:MAX_MESSAGE_LENGTH - 3] + "..."
    return text


class Notifier:
    """
    Sends every alert to the terminal, the desktop and the webhook.
    """

    def __init__(self, printer=print, desktop=None):
        self.printer = printer
        self.desktop = desktop          # desktop pop-ups (see desktop.py), None = none

        # Webhook: alerts are saved in the database first and sent from there (see outbox.py).
        self.webhook_enabled = webhook.is_configured()
        self.webhook_stop = threading.Event()

        problem = webhook.describe_problem()
        if problem:
            self.printer("[notify] " + problem)

        if self.webhook_enabled:
            threading.Thread(target=outbox.run, args=(self.webhook_stop, self.report_webhook), daemon=True).start()

    def report_webhook(self, text):
        self.printer("[notify] " + text)

    def close(self):
        """
        Stop the sending thread. Call it when the Notifier is not needed any more
        (for example when monitoring is stopped in the interface). What was not
        sent stays queued for next time.
        """
        self.webhook_stop.set()

    def notify(self, kind, title, lines, container=None):
        if not alert_enabled(kind):
            return      # switched off in Settings: nothing is sent on any channel

        text = format_message(kind, title, lines)
        self.printer("[notify] " + text.replace("\n", "\n         "))

        if kind in alerts.SYSTEM_KINDS:
            return
        self.notify_webhook(kind, title, lines, container, text)
        if self.desktop is not None:
            self.desktop(kind, title, lines, container)

    def notify_webhook(self, kind, title, lines, container, text):
        if not self.webhook_enabled:
            return

        try:
            payload = webhook.build_payload(kind, title, [redact(line) for line in lines or []],
                                            container, redact(text))
            outbox.add(payload)
        except Exception as error:  # a strange alert or a full disk must never break the others
            self.printer("[notify] could not queue the webhook message: " + str(error))
            return

        self.printer("         -> webhook")
