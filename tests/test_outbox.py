"""

import isolate  # noqa: F401  (must come first: temporary database)
Tests for the webhook queue. Nothing is sent over the network.
"""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.pop("WEBHOOK_URL", None)

from sentinel.notifications import outbox, webhook  # noqa: E402
from sentinel.storage import store  # noqa: E402


class OutboxTests(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = mock.patch.dict(os.environ, {"SENTINEL_DB": os.path.join(folder.name, "t.db")})
        env.start()
        self.addCleanup(env.stop)
        self.now = datetime.now() + timedelta(seconds=1)

    def send(self, status=None, after=0):
        error = None if status is None else webhook.WebhookError("no", status)
        with mock.patch.object(webhook, "send", side_effect=error) as sent:
            outbox.send_due(self.now + timedelta(seconds=after))
        return sent.call_count

    def counts(self):
        summary = store.outbox_summary()
        return summary["pending"], summary["sent"], summary["failed"]

    def test_a_delivered_message_is_marked_sent_and_carries_an_id(self):
        event = outbox.add({"title": "x"})
        with mock.patch.object(webhook, "send") as sent:
            outbox.send_due(self.now)
        self.assertEqual(sent.call_args[0][0]["id"], event)
        self.assertEqual(self.counts(), (0, 1, 0))

    def test_a_temporary_problem_waits_longer_each_time(self):
        outbox.add({})
        self.assertEqual(self.send(503), 1)
        self.assertEqual(self.send(after=5), 0)         # not due yet
        self.assertEqual(self.send(0, after=11), 1)
        self.assertEqual(self.send(after=30), 0)        # second wait is 30 s
        self.assertEqual(self.send(after=45), 1)
        self.assertEqual(self.counts(), (0, 1, 0))

    def test_a_permanent_problem_fails_at_once_and_can_be_retried(self):
        outbox.add({})
        self.send(404)
        self.assertEqual(self.counts(), (0, 0, 1))
        self.assertEqual(store.outbox_retry_failed(), 1)
        self.now = datetime.now() + timedelta(seconds=1)
        self.send()
        self.assertEqual(self.counts(), (0, 1, 0))

    def test_an_old_message_is_given_up(self):
        outbox.add({})
        self.assertEqual(self.send(after=25 * 3600), 0)
        self.assertEqual(self.counts(), (0, 0, 1))

    def test_a_claimed_message_is_not_taken_twice(self):
        outbox.add({})
        self.assertIsNotNone(store.outbox_claim(self.now, 60))
        self.assertIsNone(store.outbox_claim(self.now, 60))


if __name__ == "__main__":
    unittest.main()
