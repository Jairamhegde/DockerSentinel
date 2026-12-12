"""

import isolate  # noqa: F401  (must come first: temporary database)
Tests for desktop pop-ups. notify-send is never really called.
"""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.pop("WEBHOOK_URL", None)

from sentinel.notifications import desktop, notifier  # noqa: E402


class DesktopTests(unittest.TestCase):

    def send(self, calls, enabled=""):
        now = [0.0]
        popup = desktop.Desktop(clock=lambda: now[0])
        with mock.patch.dict(os.environ, {"SENTINEL_DESKTOP": enabled}), \
                mock.patch.object(desktop, "is_available", return_value=True), \
                mock.patch.object(desktop.threading, "Thread") as thread:
            for at, kind in calls:
                now[0] = at
                popup(kind, "web " + kind, ["why"], "web")
        return thread.call_count

    def test_a_crash_loop_shows_one_failed_popup_a_minute(self):
        self.assertEqual(self.send([(0, "failed"), (10, "failed_again"), (70, "failed")]), 2)

    def test_needs_you_always_gets_through_and_stays(self):
        self.assertEqual(self.send([(0, "failed"), (1, "cannot_recover")]), 2)
        self.assertIn("--urgency=critical", desktop.build_command("cannot_recover", "t", []))

    def test_it_can_be_switched_off(self):
        self.assertEqual(self.send([(0, "cannot_recover")], enabled="0"), 0)

    def test_log_text_is_plain_and_secrets_are_hidden(self):
        body = desktop.build_command("failed", "t", ["<b>x</b> DB_PASSWORD=hunter2"])[-1]
        self.assertNotIn("hunter2", body)
        self.assertNotIn("<b>", body)

    def test_the_notifier_passes_alerts_but_not_system_messages(self):
        seen = []
        alerts = notifier.Notifier(printer=lambda *_: None, desktop=lambda *a: seen.append(a))
        alerts.notify("failed", "web crashed", ["x"], container="web")
        alerts.notify("info", "test", ["y"])
        self.assertEqual(seen, [("failed", "web crashed", ["x"], "web")])


if __name__ == "__main__":
    unittest.main()
