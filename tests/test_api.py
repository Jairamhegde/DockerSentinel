import http.client
import json
import os
import tempfile
import unittest
from unittest import mock

from sentinel import config
from sentinel.interface.api import ApiServer
from sentinel.storage import store

# Tests must never post to a real webhook / bot that is set in the developer's shell.
os.environ.pop("WEBHOOK_URL", None)

TOKEN = "test-token"


class FakeWatcher:
    """Stands in for the Watcher: no threads, no Docker."""

    def __init__(self):
        self.state = "stopped"
        self.recover = None

    def status(self):
        return {"state": self.state, "recover": self.recover, "started_at": None, "docker_ok": True,
                "docker_error": "", "components": {}}

    def start(self, recover=True):
        self.state = "running"
        self.recover = recover
        return True, "Monitoring started."

    def stop(self):
        self.state = "stopped"

    def list_containers(self):
        return True, "", [{"name": "web", "state": "running"}]


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        env = mock.patch.dict(os.environ, {"SENTINEL_DB": os.path.join(self.folder.name, "t.db")})
        env.start()
        self.addCleanup(env.stop)
        applied = mock.patch.dict(config._applied, clear=True)
        applied.start()
        self.addCleanup(applied.stop)
        for field in config.FIELDS:
            os.environ.pop(field["env"], None)

        # a built page, and a secret file OUTSIDE it that must never be served
        self.static = os.path.join(self.folder.name, "static")
        os.makedirs(os.path.join(self.static, "assets"))
        with open(os.path.join(self.static, "index.html"), "w") as handle:
            handle.write("<html>page</html>")
        with open(os.path.join(self.static, "assets", "app.js"), "w") as handle:
            handle.write("console.log(1)")
        with open(os.path.join(self.folder.name, "secret.txt"), "w") as handle:
            handle.write("TOP SECRET")

        self.watcher = FakeWatcher()
        self.server = ApiServer(self.watcher, port=0, token=TOKEN, static_dir=self.static)
        self.server.start()
        self.addCleanup(self.server.stop)

    def request(self, method, path, body=None, token=TOKEN, headers=None, raw_body=None, host=None):
        """Send one request; returns (status, headers, decoded JSON or text)."""
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=10)
        sent = {}
        if token is not None:
            sent["X-Sentinel-Token"] = token
        if body is not None or raw_body is not None:
            sent["Content-Type"] = "application/json"
        sent.update(headers or {})
        data = raw_body if raw_body is not None else (json.dumps(body) if body is not None else None)
        connection.putrequest(method, path, skip_host=True)
        connection.putheader("Host", host or "127.0.0.1:" + str(self.server.port))
        for name, value in sent.items():
            connection.putheader(name, value)
        if data is not None:
            connection.putheader("Content-Length", str(len(data)))
        connection.endheaders(data.encode("utf-8") if isinstance(data, str) else data)
        response = connection.getresponse()
        text = response.read().decode("utf-8", "replace")
        connection.close()
        try:
            payload = json.loads(text)
        except ValueError:
            payload = text
        return response.status, response, payload


class SecurityTests(ApiTestCase):
    def test_every_api_call_needs_the_token(self):
        self.assertEqual(self.request("GET", "/api/status", token=None)[0], 401)
        self.assertEqual(self.request("GET", "/api/status", token="wrong")[0], 401)
        self.assertEqual(self.request("GET", "/api/status")[0], 200)
        # also for calls that change things
        self.assertEqual(self.request("POST", "/api/watcher/stop", token=None)[0], 401)

    def test_a_foreign_host_header_is_refused(self):
        self.assertEqual(self.request("GET", "/api/status", host="evil.example.com")[0], 403)
        self.assertEqual(self.request("GET", "/", host="evil.example.com")[0], 403)
        self.assertEqual(self.request("GET", "/api/status", host="localhost:" + str(self.server.port))[0], 200)

    def test_a_foreign_origin_cannot_change_anything(self):
        status, _, _ = self.request("POST", "/api/watcher/start", {"recover": False},
                                    headers={"Origin": "https://evil.example.com"})
        self.assertEqual(status, 403)
        self.assertEqual(self.watcher.state, "stopped")
        status, _, _ = self.request("POST", "/api/watcher/start", {"recover": False},
                                    headers={"Origin": "http://127.0.0.1:" + str(self.server.port)})
        self.assertEqual(status, 200)

    def test_the_body_must_be_small_json(self):
        self.assertEqual(self.request("POST", "/api/watcher/start", raw_body="not json")[0], 400)
        status, _, _ = self.request("POST", "/api/watcher/start", raw_body="{}", headers={"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        self.assertEqual(self.request("POST", "/api/watcher/start", raw_body="x" * 70000)[0], 413)
        self.assertEqual(self.request("POST", "/api/watcher/start", raw_body="[1, 2]")[0], 400)

    def test_pages_cannot_be_used_to_read_other_files(self):
        for path in ("/../secret.txt", "/..%2fsecret.txt", "/assets/../../secret.txt", "/%2e%2e/secret.txt",
                     "/assets/%2e%2e%2f%2e%2e%2fsecret.txt", "/%00"):
            status, _, payload = self.request("GET", path, token=None)
            self.assertEqual(status, 404, path)
            self.assertNotIn("TOP SECRET", str(payload), path)

    def test_safety_headers_are_sent(self):
        _, response, _ = self.request("GET", "/", token=None)
        self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")
        self.assertEqual(response.getheader("X-Frame-Options"), "DENY")
        self.assertIn("default-src 'self'", response.getheader("Content-Security-Policy"))

    def test_the_url_keeps_the_token_in_the_fragment(self):
        self.assertTrue(self.server.url.endswith("/#token=" + TOKEN))


class PageTests(ApiTestCase):
    def test_the_page_and_its_files_are_served_with_the_right_types(self):
        status, response, text = self.request("GET", "/", token=None)
        self.assertEqual((status, text), (200, "<html>page</html>"))
        self.assertIn("text/html", response.getheader("Content-Type"))
        self.assertEqual(response.getheader("Cache-Control"), "no-store")

        status, response, _ = self.request("GET", "/assets/app.js", token=None)
        self.assertEqual(status, 200)
        self.assertIn("text/javascript", response.getheader("Content-Type"))

    def test_a_missing_file_is_404_and_a_missing_page_explains_itself(self):
        self.assertEqual(self.request("GET", "/nope.js", token=None)[0], 404)
        os.remove(os.path.join(self.static, "index.html"))
        status, _, text = self.request("GET", "/", token=None)
        self.assertEqual(status, 200)
        self.assertIn("npm run build", text)

    def test_unknown_api_paths_and_methods(self):
        self.assertEqual(self.request("GET", "/api/nothing")[0], 404)
        self.assertEqual(self.request("DELETE", "/api/status")[0], 405)
        self.assertEqual(self.request("POST", "/", token=None)[0], 405)


class MonitoringTests(ApiTestCase):
    def test_status_shape(self):
        status, _, payload = self.request("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(payload["watcher"]["state"], "stopped")
        self.assertIn("ansible", payload["system"])
        self.assertEqual(payload["system"]["database"]["version"], len(store.MIGRATIONS))

    def test_start_and_stop(self):
        status, _, payload = self.request("POST", "/api/watcher/start", {"recover": False})
        self.assertEqual(status, 200)
        self.assertEqual(payload["watcher"]["state"], "running")
        self.assertFalse(self.watcher.recover)
        self.request("POST", "/api/watcher/stop")
        self.assertEqual(self.watcher.state, "stopped")

    def test_recover_must_be_a_boolean(self):
        self.assertEqual(self.request("POST", "/api/watcher/start", {"recover": "yes"})[0], 400)

    def test_containers(self):
        _, _, payload = self.request("GET", "/api/containers")
        self.assertEqual(payload["containers"][0]["name"], "web")


class HistoryTests(ApiTestCase):
    def save_ticket(self):
        evidence = {"id": "c1", "name": "web", "image": "img", "exit_code": 1, "oom_killed": False,
                    "error": "", "finished_at": "t", "logs": "last lines"}
        return store.save_diagnosis("crashed", evidence, [{"cause": "Missing env var", "fix": "set it", "command": ""}])[0]

    def test_tickets_list_and_detail(self):
        ticket_id = self.save_ticket()
        _, _, listing = self.request("GET", "/api/tickets?limit=5")
        self.assertEqual(listing["tickets"][0]["cause"], "Missing env var")
        self.assertNotIn("logs", listing["tickets"][0])
        _, _, detail = self.request("GET", "/api/tickets/" + str(ticket_id))
        self.assertEqual(detail["ticket"]["logs"], "last lines")
        self.assertEqual(self.request("GET", "/api/tickets/999")[0], 404)

    def test_bad_limits_are_clamped(self):
        self.save_ticket()
        self.assertEqual(self.request("GET", "/api/tickets?limit=abc")[0], 200)
        self.assertEqual(self.request("GET", "/api/tickets?limit=-5")[0], 200)

    def test_actions_and_events(self):
        store.save_action("web", "restart", "ok", 1, "x")
        store.save_event("info", "t", "one")
        store.save_event("info", "t", "two")
        _, _, actions = self.request("GET", "/api/actions")
        self.assertEqual(actions["actions"][0]["action"], "restart")
        _, _, events = self.request("GET", "/api/events")
        first_id = events["events"][1]["id"]
        _, _, newer = self.request("GET", "/api/events?after=" + str(first_id))
        self.assertEqual([e["message"] for e in newer["events"]], ["two"])


class SettingsTests(ApiTestCase):
    def test_secrets_are_saved_but_never_returned(self):
        status, _, payload = self.request("PUT", "/api/settings", {"telegram_token": "123:SECRET", "smtp_host": "mail"})
        self.assertEqual(status, 200)
        self.assertNotIn("SECRET", json.dumps(payload))
        _, _, again = self.request("GET", "/api/settings")
        self.assertNotIn("SECRET", json.dumps(again))
        by_key = {item["key"]: item for item in again["settings"]}
        self.assertTrue(by_key["telegram_token"]["has_value"])
        self.assertEqual(by_key["smtp_host"]["value"], "mail")
        self.assertEqual(config.load()["telegram_token"], "123:SECRET")

    def test_a_wrong_value_is_rejected_and_nothing_is_saved(self):
        status, _, payload = self.request("PUT", "/api/settings", {"smtp_host": "x", "crash_threshold": "lots"})
        self.assertEqual(status, 400)
        self.assertIn("number", payload["error"])
        self.assertEqual(config.load(), {})

    def test_restart_is_requested_only_while_monitoring_runs(self):
        _, _, idle = self.request("PUT", "/api/settings", {"smtp_host": "a"})
        self.assertFalse(idle["restart_required"])
        self.watcher.state = "running"
        _, _, busy = self.request("PUT", "/api/settings", {"smtp_host": "b"})
        self.assertTrue(busy["restart_required"])


class DatabaseTests(ApiTestCase):
    def test_check_and_backup(self):
        _, _, report = self.request("GET", "/api/db")
        self.assertEqual(report["integrity"], "ok")
        _, _, saved = self.request("POST", "/api/db/backup", {})
        self.assertTrue(os.path.exists(saved["path"]))

    def test_prune_needs_a_sensible_number(self):
        for days in (0, -1, "7", True, None):
            self.assertEqual(self.request("POST", "/api/db/prune", {"days": days})[0], 400, days)
        self.assertEqual(self.request("POST", "/api/db/prune", {"days": 30})[0], 200)

    def test_truncate_needs_the_word_DELETE_and_a_choice(self):
        store.save_event("info", "t", "x")
        self.assertEqual(self.request("POST", "/api/db/truncate", {"tickets": True})[0], 400)
        self.assertEqual(self.request("POST", "/api/db/truncate", {"tickets": True, "confirm": "yes"})[0], 400)
        self.assertEqual(self.request("POST", "/api/db/truncate", {"confirm": "DELETE"})[0], 400)
        self.assertEqual(len(store.load_events()), 1)       # nothing was deleted

        status, _, payload = self.request("POST", "/api/db/truncate", {"tickets": True, "confirm": "DELETE"})
        self.assertEqual(status, 200)
        self.assertEqual(store.load_events(), [])
        self.assertTrue(os.path.exists(payload["backup"]))     # a backup was taken first

    def test_truncate_keeps_people_unless_asked(self):
        from sentinel.accounts import users
        users.add_user("+919876543210", "Ravi")
        self.request("POST", "/api/db/truncate", {"tickets": True, "snapshots": True, "confirm": "DELETE"})
        self.assertEqual(len(users.list_users()), 1)
        self.request("POST", "/api/db/truncate", {"accounts": True, "confirm": "DELETE", "backup": False})
        self.assertEqual(len(users.list_users()), 0)


class PeopleTests(ApiTestCase):
    def test_add_list_and_remove_a_user(self):
        status, _, created = self.request("POST", "/api/users", {"phone": "+91 98765 43210", "name": "Ravi", "admin": True})
        self.assertEqual(status, 201)
        _, _, listing = self.request("GET", "/api/users")
        user = listing["users"][0]
        self.assertEqual(user["phone"], "+919876543210")
        self.assertNotEqual(user["phone_masked"], user["phone"])
        self.assertEqual(user["role"], "admin")

        self.assertEqual(self.request("DELETE", "/api/users/%2B919876543210")[0], 200)
        self.assertEqual(self.request("DELETE", "/api/users/%2B919876543210")[0], 404)

    def test_bad_input_is_a_400(self):
        self.assertEqual(self.request("POST", "/api/users", {"phone": "abc", "name": "x"})[0], 400)
        self.assertEqual(self.request("POST", "/api/users", {"phone": "+919876543210", "name": " "})[0], 400)
        self.assertEqual(self.request("POST", "/api/users", {"name": "x"})[0], 400)
        self.assertEqual(self.request("DELETE", "/api/users/zzz")[0], 400)

    def test_subscribers_hide_their_link_codes(self):
        from sentinel.accounts import subscribers
        subscribers.sign_up("Ravi", "ravi@example.com", True)
        _, _, payload = self.request("GET", "/api/subscribers")
        self.assertEqual(payload["subscribers"][0]["email"], "ravi@example.com")
        self.assertNotIn("sub_", json.dumps(payload))

    def test_notify_test_without_a_token_explains_what_to_do(self):
        _, _, payload = self.request("POST", "/api/notify/test", {})
        self.assertFalse(payload["configured"])
        self.assertIn("token", payload["message"])


class InternalErrorTests(ApiTestCase):
    def test_a_crash_inside_a_route_is_a_plain_500_and_is_logged(self):
        with mock.patch("sentinel.interface.api.store.check", side_effect=RuntimeError("secret path /home/x")):
            status, _, payload = self.request("GET", "/api/db")
        self.assertEqual(status, 500)
        self.assertNotIn("secret path", json.dumps(payload))
        self.assertTrue(any("RuntimeError" in e["message"] for e in store.load_events(5)))


class PortTests(unittest.TestCase):
    def test_a_busy_port_moves_on_to_the_next_one(self):
        first = ApiServer(FakeWatcher(), port=0)
        first.start()
        self.addCleanup(first.stop)
        second = ApiServer(FakeWatcher(), port=first.port)
        second.start()
        self.addCleanup(second.stop)
        self.assertNotEqual(first.port, second.port)


if __name__ == "__main__":
    unittest.main()
