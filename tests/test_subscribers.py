import os
import tempfile
import unittest
from unittest import mock

from sentinel.notifications import notifier
from sentinel.accounts import subscribers

# Tests must never post to a real webhook that is set in the developer's shell.
os.environ.pop("WEBHOOK_URL", None)


class SubscriberTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        patcher = mock.patch.dict(os.environ, {"SENTINEL_DB": os.path.join(self.folder.name, "t.db")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.folder.cleanup)

    def test_sign_up_validates_and_dedupes(self):
        with self.assertRaises(subscribers.SignupError):
            subscribers.sign_up("Ravi", "not-an-email", True)
        with self.assertRaises(subscribers.SignupError):
            subscribers.sign_up("  ", "a@b.com", True)
        first = subscribers.sign_up("Ravi", "Ravi@Example.com", True)
        again = subscribers.sign_up("Ravi K", "ravi@example.com", False)
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(len(subscribers.list_all()), 1)

    def test_link_chat_and_unsubscribe(self):
        person = subscribers.sign_up("Ravi", "r@example.com", True)
        self.assertIsNone(subscribers.link_chat("sub_wrong", 5))
        self.assertEqual(subscribers.link_chat(person["token"], 5)["chat_id"], 5)
        subscribers.unsubscribe_chat(5)
        self.assertEqual(subscribers.active(), [])

    def test_alerts_go_only_to_subscribers(self):
        subscribers.sign_up("Ravi", "r@example.com", False)
        mail = []
        with mock.patch.dict(os.environ, {"SENTINEL_SMTP_HOST": "smtp.test"}), \
                mock.patch("sentinel.notifications.mailer.send_email", lambda *a: mail.append(a)):
            alerts = notifier.Notifier(printer=lambda *_: None)
            alerts.notify("failed", "web crashed", ["Cause: x"])
            alerts.notify("admin", "secret", ["x"])
            import time
            time.sleep(0.3)
        self.assertEqual(len(mail), 1)
        self.assertEqual(mail[0][0], "r@example.com")


if __name__ == "__main__":
    unittest.main()
