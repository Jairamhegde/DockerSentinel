"""
The webhook queue.

Every alert for the webhook is first saved in the database (table "outbox") and
only then sent, so it survives a restart or a network outage.

  delivered            marked "sent"
  temporary problem    (no connection, busy server, rate limit) tried again
                       after 10 s, 30 s, 2 min, 10 min, 30 min, then hourly
  permanent problem    (such as 404), or older than 24 hours: marked "failed"

Delivery is "at least once": a crash at the wrong moment can send an alert
twice, so every message carries an "id" the receiver can check. The webhook
address is never stored.
"""

import uuid
from datetime import datetime, timedelta

from sentinel.notifications import webhook
from sentinel.storage import store


RETRY_SECONDS = (10, 30, 120, 600, 1800, 3600)
EXPIRE_AFTER = timedelta(hours=24)
# While one process is sending a message, others (gui and watch together) leave it alone.
CLAIM_SECONDS = 60
POLL_SECONDS = 1.0


def add(payload):
    """Save one alert for delivery. Returns its id."""
    payload = dict(payload, id=uuid.uuid4().hex)
    store.outbox_add(payload["id"], payload)
    return payload["id"]


def is_temporary(status):
    return status == 0 or status in (408, 429) or status >= 500


def retry_delay(attempts):
    """Seconds to wait after the `attempts`-th failed try (1, 2, 3 ...)."""
    return RETRY_SECONDS[min(attempts, len(RETRY_SECONDS)) - 1]


def send_due(now=None, report=None):
    """
    Send the oldest message that is due. Returns False when there was none.
    report(text) is told about problems.
    """
    now = now or datetime.now()
    item = store.outbox_claim(now, CLAIM_SECONDS)
    if item is None:
        return False

    if now - datetime.fromisoformat(item["created_at"]) > EXPIRE_AFTER:
        store.outbox_finish(item["id"], "failed", "not delivered within 24 hours")
        return True

    try:
        webhook.send(item["payload"])
    except webhook.WebhookError as error:
        attempts = item["attempts"] + 1
        if is_temporary(error.status):
            store.outbox_retry(item["id"], now + timedelta(seconds=retry_delay(attempts)), str(error))
        else:
            store.outbox_finish(item["id"], "failed", str(error))
        if report and attempts == 1:
            report("webhook message failed: " + str(error) + (" (it will be tried again)"
                   if is_temporary(error.status) else ""))
        return True

    store.outbox_finish(item["id"], "sent")
    return True


def run(stop, report=None):
    """Thread body: deliver queued alerts until `stop` is set."""
    while not stop.is_set():
        if not (webhook.is_configured() and send_due(report=report)):
            stop.wait(POLL_SECONDS)
