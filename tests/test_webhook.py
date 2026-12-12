"""

import isolate  # noqa: F401  (must come first: temporary database)
Tests for the .env reader (sentinel/envfile.py) and the webhook sender
(sentinel/notifications/webhook.py).

The webhook tests talk to a small server running on this computer
(127.0.0.1), so no internet and no real webhook is needed.

    python3 -m unittest discover tests
"""

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# Tests must never post to a real webhook that is set in the developer's shell.
os.environ.pop("WEBHOOK_URL", None)

from sentinel import envfile  # noqa: E402
from sentinel.storage import store  # noqa: E402
from sentinel.notifications import outbox  # noqa: E402
from sentinel.notifications import notifier, webhook  # noqa: E402
import time  # noqa: E402


class FakeWebhookServer:
    """
    A web server on 127.0.0.1 that remembers every message it receives.
    Set `status` to make it answer with an error.
    """

    def __init__(self, status=200):
        self.received = []
        self.status = status
        self.statuses = []      # answers to give first, one per request (then `status`)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                outer.received.append({
                    "path": self.path,
                    "content_type": self.headers.get("Content-Type"),
                    "user_agent": self.headers.get("User-Agent"),
                    "json": json.loads(body.decode("utf-8")),
                })
                self.send_response(outer.statuses.pop(0) if outer.statuses else outer.status)
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass  # keep the test output quiet

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return "http://127.0.0.1:%d/secret/path?token=abc123" % self.server.server_address[1]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class EnvFileParseTests(unittest.TestCase):

    def test_simple_setting(self):
        self.assertEqual(envfile.parse_line("WEBHOOK_URL=https://example.com/hook"),
                         ("WEBHOOK_URL", "https://example.com/hook"))

    def test_empty_value(self):
        self.assertEqual(envfile.parse_line("WEBHOOK_URL="), ("WEBHOOK_URL", ""))

    def test_export_prefix_and_spaces(self):
        self.assertEqual(envfile.parse_line("  export  NAME = value  "), ("NAME", "value"))

    def test_quotes_are_removed_and_keep_their_content(self):
        self.assertEqual(envfile.parse_line('A="x # not a comment"'), ("A", "x # not a comment"))
        self.assertEqual(envfile.parse_line("B='single'"), ("B", "single"))

    def test_value_may_contain_equals_and_hash_inside_a_url(self):
        line = "WEBHOOK_URL=https://x.com/a?b=c#frag"
        self.assertEqual(envfile.parse_line(line), ("WEBHOOK_URL", "https://x.com/a?b=c#frag"))

    def test_trailing_comment_is_dropped(self):
        self.assertEqual(envfile.parse_line("PORT=8080  # the port"), ("PORT", "8080"))

    def test_lines_that_are_not_settings_are_ignored(self):
        for line in ("", "   ", "# comment", "no equals sign", "1BAD=x", "BAD-NAME=x", "=value"):
            self.assertIsNone(envfile.parse_line(line), repr(line))


class EnvFileLoadTests(unittest.TestCase):

    def write(self, text):
        handle, path = tempfile.mkstemp(suffix=".env")
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
        self.addCleanup(os.remove, path)

        return path

    def test_loads_settings_into_the_environment(self):
        path = self.write("# settings\nWEBHOOK_URL=https://example.com/h\nOTHER=1\n")
        environ = {}

        added = envfile.load_env_file(path, environ)

        self.assertEqual(added, ["WEBHOOK_URL", "OTHER"])
        self.assertEqual(environ, {"WEBHOOK_URL": "https://example.com/h", "OTHER": "1"})

    def test_real_environment_wins_over_the_file(self):
        path = self.write("WEBHOOK_URL=from-file\n")
        environ = {"WEBHOOK_URL": "from-terminal"}

        self.assertEqual(envfile.load_env_file(path, environ), [])
        self.assertEqual(environ["WEBHOOK_URL"], "from-terminal")

    def test_missing_file_is_not_an_error(self):
        self.assertEqual(envfile.load_env_file("/no/such/file.env", {}), [])

    def test_the_default_places_are_the_current_folder_then_the_data_folder(self):
        here = tempfile.mkdtemp()
        data = tempfile.mkdtemp()
        with open(os.path.join(here, ".env"), "w", encoding="utf-8") as handle:
            handle.write("A=from-here\nSHARED=from-here\n")
        with open(os.path.join(data, ".env"), "w", encoding="utf-8") as handle:
            handle.write("B=from-data\nSHARED=from-data\n")
        previous = os.getcwd()
        os.chdir(here)
        try:
            environ = {}
            added = envfile.load_default_files(data, environ)
        finally:
            os.chdir(previous)
        self.assertEqual(sorted(added), ["A", "B", "SHARED"])
        self.assertEqual(environ, {"A": "from-here", "B": "from-data", "SHARED": "from-here"})   # the first place wins

    def test_a_missing_data_folder_is_fine(self):
        previous = os.getcwd()
        os.chdir(tempfile.mkdtemp())            # a folder without a ".env"
        try:
            self.assertEqual(envfile.load_default_files("/no/such/folder", {}), [])
        finally:
            os.chdir(previous)

    def test_a_folder_instead_of_a_file_is_not_an_error(self):
        self.assertEqual(envfile.load_env_file(tempfile.gettempdir(), {}), [])

    def test_windows_line_endings_and_garbage_bytes(self):
        handle, path = tempfile.mkstemp(suffix=".env")
        with os.fdopen(handle, "wb") as file:
            file.write(b"A=1\r\nB=\xff\xfe\r\nC=3\r\n")
        self.addCleanup(os.remove, path)
        environ = {}

        envfile.load_env_file(path, environ)

        self.assertEqual(environ["A"], "1")
        self.assertEqual(environ["C"], "3")


class WebhookConfigTests(unittest.TestCase):

    def with_url(self, value):
        return mock.patch.dict(os.environ, {"WEBHOOK_URL": value})

    def test_not_set_means_off_without_a_complaint(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WEBHOOK_URL", None)

            self.assertFalse(webhook.is_configured())
            self.assertEqual(webhook.describe_problem(), "")

    def test_empty_means_off_without_a_complaint(self):
        with self.with_url("   "):
            self.assertFalse(webhook.is_configured())
            self.assertEqual(webhook.describe_problem(), "")

    def test_valid_addresses(self):
        for url in ("https://hooks.slack.com/services/T/B/x", "http://localhost:9000/hook"):
            with self.with_url(url):
                self.assertTrue(webhook.is_configured(), url)

    def test_invalid_addresses_are_off_and_explained(self):
        for url in ("example.com/hook", "ftp://example.com/x", "https://", "not a url", "javascript:alert(1)"):
            with self.with_url(url):
                self.assertFalse(webhook.is_configured(), url)
                self.assertIn("not a valid", webhook.describe_problem(), url)

    def test_safe_target_hides_the_secret_path_and_query(self):
        self.assertEqual(webhook.safe_target("https://hooks.slack.com/services/T0/B0/SECRET?x=1"),
                         "https://hooks.slack.com")
        self.assertEqual(webhook.safe_target("garbage"), "the webhook")


class WebhookPayloadTests(unittest.TestCase):

    def test_payload_has_the_text_and_the_details(self):
        payload = webhook.build_payload("failed", "web crashed", ["Cause: x", "", "Action: y"], "web", "TEXT")

        self.assertEqual(payload["text"], "TEXT")
        self.assertEqual(payload["source"], "DockerSentinel")
        self.assertEqual(payload["kind"], "failed")
        self.assertEqual(payload["title"], "web crashed")
        self.assertEqual(payload["container"], "web")
        self.assertEqual(payload["lines"], ["Cause: x", "Action: y"])     # the empty line is dropped
        self.assertTrue(payload["time"].endswith("+00:00"))

    def test_missing_container_and_lines(self):
        payload = webhook.build_payload("recovered", "t", None, None, "T")

        self.assertEqual(payload["container"], "")
        self.assertEqual(payload["lines"], [])

    def test_a_huge_number_of_lines_is_limited(self):
        payload = webhook.build_payload("failed", "t", ["line"] * 500, "web", "T")

        self.assertEqual(len(payload["lines"]), webhook.MAX_LINES)

    def test_payload_can_always_be_turned_into_json(self):
        payload = webhook.build_payload("failed", "t ✅ é", [123, "\U0001F534"], "web", "✅ text")

        json.dumps(payload)


class WebhookSendTests(unittest.TestCase):

    def setUp(self):
        self.server = FakeWebhookServer()
        self.addCleanup(self.server.stop)

    def test_message_is_posted_as_json(self):
        payload = webhook.build_payload("failed", "web crashed", ["Cause: x"], "web", "\U0001F534 DockerSentinel: web crashed")

        webhook.send(payload, url=self.server.url)

        self.assertEqual(len(self.server.received), 1)
        request = self.server.received[0]
        self.assertEqual(request["content_type"], "application/json")
        self.assertEqual(request["user_agent"], "DockerSentinel")
        self.assertEqual(request["path"], "/secret/path?token=abc123")
        self.assertEqual(request["json"]["text"], "\U0001F534 DockerSentinel: web crashed")
        self.assertEqual(request["json"]["container"], "web")

    def test_the_address_comes_from_the_environment_by_default(self):
        with mock.patch.dict(os.environ, {"WEBHOOK_URL": self.server.url}):
            webhook.send({"text": "hello"})

        self.assertEqual(self.server.received[0]["json"], {"text": "hello"})

    def test_a_server_error_is_reported_with_its_status(self):
        self.server.status = 500

        with self.assertRaises(webhook.WebhookError) as context:
            webhook.send({"text": "x"}, url=self.server.url)

        self.assertEqual(context.exception.status, 500)

    def test_rate_limit_status_is_reported(self):
        self.server.status = 429

        with self.assertRaises(webhook.WebhookError) as context:
            webhook.send({"text": "x"}, url=self.server.url)

        self.assertEqual(context.exception.status, 429)

    def test_error_messages_never_contain_the_secret_part_of_the_address(self):
        self.server.status = 404

        with self.assertRaises(webhook.WebhookError) as context:
            webhook.send({"text": "x"}, url=self.server.url)

        message = str(context.exception)
        self.assertNotIn("secret", message)
        self.assertNotIn("abc123", message)
        self.assertIn("127.0.0.1", message)

    def test_unreachable_server_gives_status_zero_and_no_secret(self):
        # Nothing listens on port 1.
        url = "http://127.0.0.1:1/secret/path?token=abc123"

        with self.assertRaises(webhook.WebhookError) as context:
            webhook.send({"text": "x"}, url=url, timeout=2)

        self.assertEqual(context.exception.status, 0)
        self.assertNotIn("abc123", str(context.exception))

    def test_unknown_host_gives_status_zero(self):
        with self.assertRaises(webhook.WebhookError) as context:
            webhook.send({"text": "x"}, url="http://no-such-host.invalid/secret", timeout=3)

        self.assertEqual(context.exception.status, 0)
        self.assertNotIn("secret", str(context.exception))

    def test_invalid_address_is_refused_without_a_network_call(self):
        with self.assertRaises(webhook.WebhookError):
            webhook.send({"text": "x"}, url="not a url")

    def test_no_address_at_all_is_refused(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WEBHOOK_URL", None)

            with self.assertRaises(webhook.WebhookError):
                webhook.send({"text": "x"})



def wait_until(condition, seconds=5):
    """Waits (up to `seconds`) for the background thread to do its work."""
    end = time.time() + seconds

    while time.time() < end:
        if condition():
            return True

        time.sleep(0.02)

    return condition()


class NotifierWebhookTests(unittest.TestCase):
    """The webhook as part of the Notifier: alerts go out from the queue."""

    def setUp(self):
        self.server = FakeWebhookServer()
        self.addCleanup(self.server.stop)
        self.printed = []

        # The webhook is switched on.
        patcher = mock.patch.dict(os.environ, {"WEBHOOK_URL": self.server.url})
        patcher.start()
        self.addCleanup(patcher.stop)
        
        # A database per test, and no waiting between retries.
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        database = mock.patch.dict(os.environ, {"SENTINEL_DB": os.path.join(folder.name, "t.db")})
        database.start()
        self.addCleanup(database.stop)
        for patch in (mock.patch.object(outbox, "RETRY_SECONDS", (0,)), mock.patch.object(outbox, "POLL_SECONDS", 0.02)):
            patch.start()
            self.addCleanup(patch.stop)
        self.alerts = []
        self.addCleanup(lambda: [item.close() for item in self.alerts])

    def make_notifier(self):
        alerts = notifier.Notifier(printer=self.printed.append)
        self.alerts.append(alerts)
        return alerts

    def test_an_alert_is_posted_to_the_webhook(self):
        alerts = self.make_notifier()

        alerts.notify("failed", "web crashed", ["Cause: out of memory"], container="web")

        self.assertTrue(wait_until(lambda: len(self.server.received) == 1))
        message = self.server.received[0]["json"]
        self.assertEqual(message["kind"], "failed")
        self.assertEqual(message["container"], "web")
        self.assertEqual(message["lines"], ["Cause: out of memory"])
        self.assertIn("DockerSentinel: web crashed", message["text"])
        self.assertTrue(any("-> webhook" in line for line in self.printed))

    def test_every_alert_kind_is_posted(self):
        alerts = self.make_notifier()

        for kind in ("failed", "failed_again", "recovered", "cannot_recover", "memory_leak"):
            alerts.notify(kind, kind + " title", ["line"], container="web")

        self.assertTrue(wait_until(lambda: len(self.server.received) == 5))
        self.assertEqual(sorted(item["json"]["kind"] for item in self.server.received),
                         ["cannot_recover", "failed", "failed_again", "memory_leak", "recovered"])

    def test_system_messages_are_never_posted(self):
        alerts = self.make_notifier()

        alerts.notify("info", "hello", ["private"])
        alerts.notify("failed", "real alert", [], container="web")

        self.assertTrue(wait_until(lambda: len(self.server.received) >= 1))
        time.sleep(0.3)
        self.assertEqual([item["json"]["kind"] for item in self.server.received], ["failed"])

    def test_nothing_is_sent_when_no_address_is_set(self):
        os.environ.pop("WEBHOOK_URL")
        alerts = self.make_notifier()

        alerts.notify("failed", "web crashed", [], container="web")

        time.sleep(0.3)
        self.assertFalse(alerts.webhook_enabled)
        self.assertEqual(self.server.received, [])
        self.assertFalse(any("webhook" in line for line in self.printed))

    def test_an_invalid_address_is_explained_once_at_start(self):
        os.environ["WEBHOOK_URL"] = "not a url"
        alerts = self.make_notifier()

        self.assertFalse(alerts.webhook_enabled)
        self.assertTrue(any("not a valid" in line for line in self.printed))

    def test_a_temporary_error_is_retried_until_it_works(self):
        self.server.statuses = [500, 503]          # two failures, then the normal answer 200
        alerts = self.make_notifier()

        alerts.notify("failed", "web crashed", [], container="web")

        self.assertTrue(wait_until(lambda: len(self.server.received) == 3))
        self.assertTrue(wait_until(lambda: store.outbox_summary()["sent"] == 1))

    def test_a_refusal_is_not_retried(self):
        self.server.status = 404                   # wrong address: trying again cannot help
        alerts = self.make_notifier()

        alerts.notify("failed", "web crashed", [], container="web")

        self.assertTrue(wait_until(lambda: any("webhook message failed" in line for line in self.printed)))
        self.assertEqual(len(self.server.received), 1)

    def test_an_outage_keeps_the_alert_and_reports_it_without_the_secret_address(self):
        self.server.status = 500
        alerts = self.make_notifier()

        alerts.notify("failed", "web crashed", [], container="web")

        self.assertTrue(wait_until(lambda: len(self.server.received) >= 3))
        alerts.close()
        self.assertEqual(store.outbox_summary()["pending"], 1)
        self.assertEqual(sum("webhook message failed" in line for line in self.printed), 1)
        for line in self.printed + [store.outbox_summary()["last_error"]]:
            self.assertNotIn("abc123", line)
            self.assertNotIn("secret", line)

    def test_a_dead_webhook_never_stops_later_alerts(self):
        self.server.statuses = [404]               # the first alert is refused, the next one works
        alerts = self.make_notifier()

        alerts.notify("failed", "first", [], container="web")
        alerts.notify("recovered", "second", [], container="web")

        self.assertTrue(wait_until(lambda: len(self.server.received) == 2))
        self.assertEqual(self.server.received[1]["json"]["kind"], "recovered")


if __name__ == "__main__":
    unittest.main()
