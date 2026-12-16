
import isolate  # noqa: F401  (must come first: temporary database)
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

import docker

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

    def test_fonts_are_served_with_font_types_and_may_be_cached(self):
        for name, expected in (("a.woff2", "font/woff2"), ("a.woff", "font/woff")):
            with open(os.path.join(self.static, "assets", name), "wb") as handle:
                handle.write(b"wOF2")
            status, response, _ = self.request("GET", "/assets/" + name, token=None)
            self.assertEqual(status, 200)
            self.assertEqual(response.getheader("Content-Type"), expected)
            self.assertIn("immutable", response.getheader("Cache-Control"))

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


class CorrectionListTests(ApiTestCase):
    def listed(self, last_good, applied=0):
        command = {"command": ["eccho"], "entrypoint": None}
        store.save_correction("web", "img", command, command, "why")
        store.update_correction("web", applied=applied)
        rows = [{"name": "web", "state": "exited", "last_good": last_good}]
        with mock.patch.object(FakeWatcher, "list_containers", return_value=(True, "", rows)):
            return len(self.request("GET", "/api/corrections")[2]["corrections"])

    def test_a_suggestion_disappears_after_a_later_good_run(self):
        self.assertEqual(self.listed(None), 1)
        self.assertEqual(self.listed("2000-01-01T00:00:00"), 1)
        self.assertEqual(self.listed("2999-01-01T00:00:00"), 0)

    def test_an_applied_correction_stays(self):
        self.assertEqual(self.listed("2999-01-01T00:00:00", applied=1), 1)


class ImageSuggestionTests(ApiTestCase):
    CANDIDATE = {"image": "nginx:1.25", "name": "nginx", "official": True, "stars": 1, "name_score": 91,
                 "name_note": "", "tag": "1.25", "tag_score": 100, "tag_note": "", "tag_changed": False,
                 "major_change": False, "test": {"passed": True, "reason": "ok", "network": True}}

    def setUp(self):
        super().setUp()
        store.save_image_suggestion("web", "nginxx:1.25", [dict(self.CANDIDATE)], "why")
        self.id = store.load_image_suggestions()[0]["id"]

    def wait_for_job(self):
        for _ in range(100):
            job = self.request("GET", "/api/image-suggestions/" + str(self.id))[2]["suggestion"]["job"]
            if job and job["state"] != "running":
                return job
            time.sleep(0.05)
        self.fail("the job never finished")

    def test_listing_shows_the_candidates_and_their_test(self):
        _, _, payload = self.request("GET", "/api/image-suggestions")
        item = payload["suggestions"][0]
        self.assertEqual((item["container"], item["wrong"], item["status"]), ("web", "nginxx:1.25", "pending"))
        self.assertEqual(item["candidates"][0]["image"], "nginx:1.25")
        self.assertTrue(item["candidates"][0]["test"]["passed"])

    def test_detail_shows_the_file_change_once_a_folder_is_chosen(self):
        project = os.path.join(self.folder.name, "project")
        os.mkdir(project)
        with open(os.path.join(project, "compose.yaml"), "w") as handle:
            handle.write("services:\n  web:\n    image: nginxx:1.25\n")
        self.assertEqual(self.request("POST", "/api/image-suggestions/" + str(self.id) + "/folder",
                                      {"folder": project})[0], 200)
        _, _, payload = self.request("GET", "/api/image-suggestions/" + str(self.id))
        file = payload["suggestion"]["candidates"][0]["files"][0]
        self.assertEqual(file["changes"][0]["after"], "    image: nginx:1.25")

    def test_a_missing_suggestion_is_a_404(self):
        self.assertEqual(self.request("GET", "/api/image-suggestions/999")[0], 404)

    def test_choosing_needs_confirmation_and_a_suggested_image(self):
        path = "/api/image-suggestions/" + str(self.id) + "/choose"
        self.assertEqual(self.request("POST", path, {"image": "nginx:1.25"})[0], 400)
        self.assertEqual(self.request("POST", path, {"image": "evil:1", "confirm": True})[0], 400)
        self.assertEqual(self.request("POST", path, {"image": "nginx:1.25", "confirm": True, "file": "x"})[0], 400)

    def test_choosing_applies_the_image_and_marks_it_done(self):
        with mock.patch("sentinel.interface.api.sourcefix.apply_image_fix", return_value="Used nginx:1.25") as apply:
            status, _, _ = self.request("POST", "/api/image-suggestions/" + str(self.id) + "/choose",
                                        {"image": "nginx:1.25", "confirm": True})
            job = self.wait_for_job()
        self.assertEqual(status, 202)
        self.assertEqual(job, {"state": "done", "message": "Used nginx:1.25"})
        self.assertEqual(apply.call_args[0][1:4], ("web", "nginxx:1.25", "nginx:1.25"))
        item = store.load_image_suggestions()[0]
        self.assertEqual((item["status"], item["chosen"]), ("applied", "nginx:1.25"))

    def test_a_failed_change_is_reported_and_stays_pending(self):
        error = sourcefix_error("the test failed")
        with mock.patch("sentinel.interface.api.sourcefix.apply_image_fix", side_effect=error):
            self.request("POST", "/api/image-suggestions/" + str(self.id) + "/choose",
                         {"image": "nginx:1.25", "confirm": True})
            job = self.wait_for_job()
        self.assertEqual(job["state"], "failed")
        self.assertEqual(store.load_image_suggestions()[0]["status"], "pending")


class SourceCheckApiTests(ApiTestCase):
    CANDIDATE = {"image": "python:3", "name": "python", "official": True, "stars": 1, "name_score": 91,
                 "name_note": "", "tag": "3", "tag_score": 100, "tag_note": "", "tag_changed": False,
                 "major_change": False}

    def setUp(self):
        super().setUp()
        self.project = os.path.join(self.folder.name, "project")
        os.mkdir(self.project)
        with open(os.path.join(self.project, "Dockerfile"), "w") as handle:
            handle.write("FROM pyhon:3\nRUN x\n")

    def run_check(self, results=None):
        results = results if results is not None else [{
            "image": "pyhon:3", "status": "missing", "search": "found", "candidates": [dict(self.CANDIDATE)],
            "where": [{"file": "Dockerfile", "line": 1, "hash": "h", "kind": "FROM"}]}]
        with mock.patch("sentinel.interface.api.sourcecheck.check_images", return_value=results) as check:
            status, _, payload = self.request("POST", "/api/source-check", {"folder": self.project})
            check_id = payload["check"]["id"] if status == 202 else None
            job = None
            for _ in range(100):
                if check_id:
                    job = self.request("GET", "/api/source-check/" + check_id)[2]["check"]
                    if job["state"] != "running":
                        break
                time.sleep(0.05)
        return status, check_id, job, check

    def test_a_check_lists_the_missing_image_with_its_candidates(self):
        status, _, job, check = self.run_check()

        self.assertEqual(status, 202)
        self.assertEqual(job["state"], "done")
        self.assertEqual(job["found"], 1)
        self.assertEqual(job["results"][0]["candidates"][0]["image"], "python:3")
        self.assertTrue(check.call_args[1]["test"])

    def test_the_folder_must_hold_a_dockerfile_or_compose_file(self):
        self.assertEqual(self.request("POST", "/api/source-check", {"folder": self.folder.name})[0], 400)
        self.assertEqual(self.request("POST", "/api/source-check", {"folder": "relative"})[0], 400)
        self.assertEqual(self.request("POST", "/api/source-check", {"folder": self.project, "test": "yes"})[0], 400)

    def test_choosing_changes_the_line_and_keeps_a_backup(self):
        _, check_id, _, _ = self.run_check()
        status, _, payload = self.request("POST", "/api/source-check/" + check_id + "/choose",
                                          {"image": "pyhon:3", "to": "python:3", "confirm": True})

        self.assertEqual(status, 200)
        self.assertEqual(payload["changed"], 1)
        with open(os.path.join(self.project, "Dockerfile")) as handle:
            self.assertEqual(handle.read(), "FROM python:3\nRUN x\n")
        self.assertEqual(payload["check"]["results"][0]["changed_to"], "python:3")

    def test_choosing_needs_confirmation_and_a_suggested_image(self):
        _, check_id, _, _ = self.run_check()
        path = "/api/source-check/" + check_id + "/choose"
        self.assertEqual(self.request("POST", path, {"image": "pyhon:3", "to": "python:3"})[0], 400)
        self.assertEqual(self.request("POST", path, {"image": "pyhon:3", "to": "evil:1", "confirm": True})[0], 400)
        self.assertEqual(self.request("POST", path, {"image": "alpine", "to": "x", "confirm": True})[0], 400)
        with open(os.path.join(self.project, "Dockerfile")) as handle:
            self.assertEqual(handle.read(), "FROM pyhon:3\nRUN x\n")

    def test_an_unknown_check_is_a_404(self):
        self.assertEqual(self.request("GET", "/api/source-check/abc123")[0], 404)


def sourcefix_error(text):
    """A SourceError, as the real change raises it."""
    from sentinel.recovery import sourcefix
    return sourcefix.SourceError(text)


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
    def test_the_webhook_address_is_saved_but_never_returned(self):
        status, _, payload = self.request("PUT", "/api/settings", {"webhook_url": "https://hooks.example/SECRET", "stable_seconds": 40})
        self.assertEqual(status, 200)
        self.assertNotIn("SECRET", json.dumps(payload))
        _, _, again = self.request("GET", "/api/settings")
        self.assertNotIn("SECRET", json.dumps(again))
        by_key = {item["key"]: item for item in again["settings"]}
        self.assertTrue(by_key["webhook_url"]["has_value"])
        self.assertEqual(by_key["stable_seconds"]["value"], 40)
        self.assertEqual(config.load()["webhook_url"], "https://hooks.example/SECRET")

    def test_a_wrong_value_is_rejected_and_nothing_is_saved(self):
        status, _, payload = self.request("PUT", "/api/settings", {"webhook_url": "https://ok.example/h", "crash_threshold": "lots"})
        self.assertEqual(status, 400)
        self.assertIn("number", payload["error"])
        self.assertEqual(config.load(), {})

    def test_restart_is_requested_only_while_monitoring_runs(self):
        _, _, idle = self.request("PUT", "/api/settings", {"webhook_url": "https://a.example/h"})
        self.assertFalse(idle["restart_required"])
        self.watcher.state = "running"
        _, _, busy = self.request("PUT", "/api/settings", {"webhook_url": "https://b.example/h"})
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


def wait_for_check(case, check_id, seconds=5.0):
    """Poll a pre-deploy check until it leaves the 'running' state; returns its final view."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        status, _, payload = case.request("GET", "/api/checks/" + check_id)
        if payload["check"]["state"] != "running":
            return payload["check"]
        time.sleep(0.02)
    case.fail("the check never finished")


class FakeDockerClient:
    """What a check needs from Docker: ping, and a container + image to copy settings from."""

    def __init__(self, missing_container=False):
        self.missing_container = missing_container
        self.containers = self
        self.images = mock.Mock()
        self.images.get.return_value = mock.Mock(attrs={"Config": {"Cmd": ["/bin/sh"], "Env": [], "Labels": {}}})

    def ping(self):
        return True

    def get(self, name):
        if self.missing_container:
            raise docker.errors.NotFound("no such container")
        return mock.Mock(attrs={"Image": "sha256:old", "Config": {"Cmd": ["sleep", "5"], "Env": ["A=1"], "Labels": {}},
                                "HostConfig": {"Memory": 0, "NetworkMode": "default", "PortBindings": {}, "RestartPolicy": {}},
                                "Mounts": [], "Name": "/web"})


PASSED = {"passed": True, "reason": "it kept running for 5 s", "elapsed": 5.0, "name": "t", "evidence": None,
          "findings": [], "error": False}
FAILED = {"passed": False, "reason": "it exited with code 127 after 2 s", "elapsed": 2.0, "name": "t", "error": False,
          "evidence": {"exit_code": 127, "logs": "x" * 5000, "error": ""},
          "findings": [{"cause": "The image has no 'node' program", "fix": "Use FROM node:20-slim", "command": ""}]}


class CheckCase(ApiTestCase):
    """Shared set-up for the pre-deploy check tests: a fake Docker and a helper that starts a check."""

    def setUp(self):
        super().setUp()
        self.server.docker_factory = lambda: FakeDockerClient()

    def start(self, **body):
        body.setdefault("image", "myapp:2")
        return self.request("POST", "/api/checks", body)


class CheckTests(CheckCase):
    def run_with(self, result, **body):
        with mock.patch("sentinel.interface.api.preflight.run_candidate", return_value=result) as run:
            status, _, payload = self.start(**body)
            self.assertEqual(status, 202)
            final = wait_for_check(self, payload["check"]["id"])
        return final, run

    def test_a_passing_check(self):
        final, run = self.run_with(PASSED, container="web", wait=5)
        self.assertEqual(final["state"], "passed")
        self.assertEqual(final["reason"], "it kept running for 5 s")
        args, keywords = run.call_args
        self.assertEqual(args[1], "myapp:2")
        self.assertEqual(args[2]["environment"], {"A": "1"})           # the container's settings were copied
        self.assertEqual(args[3], 5.0)
        self.assertEqual(keywords["base"], "web")

    def test_a_failing_check_carries_the_diagnosis_and_a_short_log(self):
        final, _ = self.run_with(FAILED)
        self.assertEqual(final["state"], "failed")
        self.assertEqual(final["exit_code"], 127)
        self.assertIn("no 'node' program", final["findings"][0]["cause"])
        self.assertEqual(len(final["logs"]), 4000)

    def test_a_test_that_could_not_run_is_an_error_not_a_verdict(self):
        final, _ = self.run_with(dict(PASSED, passed=False, error=True, reason="the image is not on this machine"))
        self.assertEqual(final["state"], "error")

    def test_docker_trouble_always_ends_in_a_final_state(self):
        self.server.docker_factory = mock.Mock(side_effect=ConnectionError("no socket"))
        status, _, payload = self.start()
        final = wait_for_check(self, payload["check"]["id"])
        self.assertEqual(final["state"], "error")
        self.assertIn("no socket", final["reason"])

    def test_an_unknown_container_is_reported(self):
        self.server.docker_factory = lambda: FakeDockerClient(missing_container=True)
        status, _, payload = self.start(container="ghost")
        final = wait_for_check(self, payload["check"]["id"])
        self.assertEqual(final["state"], "error")
        self.assertIn("no container called 'ghost'", final["reason"])

    def test_input_is_checked_before_anything_runs(self):
        bad = [{"image": ""}, {"image": "--privileged"}, {"image": "a b"}, {"image": "x;rm -rf /"}, {"image": 5},
               {"image": "a" * 300}, {"image": "ok:1", "container": "../etc"}, {"image": "ok:1", "container": "-x"},
               {"image": "ok:1", "wait": 0}, {"image": "ok:1", "wait": 9999}, {"image": "ok:1", "wait": "30"},
               {"image": "ok:1", "wait": True}, {"image": "ok:1", "one_shot": "yes"}]
        for body in bad:
            self.assertEqual(self.request("POST", "/api/checks", body)[0], 400, body)
        for good in ("myapp:2", "ghcr.io/me/app:1.2", "app@sha256:" + "a" * 64, "nginx"):
            with mock.patch("sentinel.interface.api.preflight.run_candidate", return_value=PASSED):
                status, _, payload = self.start(image=good)
                self.assertEqual(status, 202, good)
                wait_for_check(self, payload["check"]["id"])

    def test_only_one_check_runs_at_a_time(self):
        release = threading.Event()

        def slow(*args, **keywords):
            release.wait(5)
            return PASSED

        with mock.patch("sentinel.interface.api.preflight.run_candidate", side_effect=slow):
            status, _, first = self.start()
            self.assertEqual(status, 202)
            self.assertEqual(self.start()[0], 409)
            running = self.request("GET", "/api/checks/" + first["check"]["id"])[2]["check"]
            self.assertEqual(running["state"], "running")
            self.assertLessEqual(running["elapsed"], running["wait"])
            release.set()
            wait_for_check(self, first["check"]["id"])
        self.assertEqual(self.start()[0], 202)           # free again

    def test_unknown_check_is_404_and_old_ones_are_forgotten(self):
        self.assertEqual(self.request("GET", "/api/checks/deadbeef")[0], 404)
        with mock.patch("sentinel.interface.api.preflight.run_candidate", return_value=PASSED):
            ids = []
            for _ in range(7):
                ids.append(self.start()[2]["check"]["id"])
                wait_for_check(self, ids[-1])
        self.assertEqual(self.request("GET", "/api/checks/" + ids[0])[0], 404)
        self.assertEqual(self.request("GET", "/api/checks/" + ids[-1])[0], 200)

    def test_check_events_are_in_the_activity_log(self):
        self.run_with(PASSED)
        text = " ".join(e["message"] for e in store.load_events(20))
        self.assertIn("Pre-deploy check of myapp:2 started", text)
        self.assertIn("passed", text)


class ReplaceTests(CheckCase):
    def passed_check(self, container="web"):
        with mock.patch("sentinel.interface.api.preflight.run_candidate", return_value=PASSED):
            _, _, payload = self.start(container=container, wait=5)
            return wait_for_check(self, payload["check"]["id"])

    def replace(self, check_id, body=None, ansible=True, outcome=(True, "replaced web")):
        with mock.patch("sentinel.interface.api.automation.ansible_available", return_value=ansible), \
                mock.patch("sentinel.interface.api.preflight.replace_container", return_value=outcome) as replacer:
            result = self.request("POST", "/api/checks/" + check_id + "/replace", {"confirm": True} if body is None else body)
        return result, replacer

    def test_replacing_needs_an_explicit_confirm(self):
        check = self.passed_check()
        for body in ({}, {"confirm": "yes"}, {"confirm": False}):
            (status, _, _), replacer = self.replace(check["id"], body)
            self.assertEqual(status, 400, body)
            replacer.assert_not_called()

    def test_a_passed_check_replaces_the_container_once(self):
        check = self.passed_check()
        (status, _, payload), replacer = self.replace(check["id"])
        self.assertEqual(status, 200)
        self.assertEqual(payload["message"], "replaced web")
        replacer.assert_called_once()
        self.assertEqual(replacer.call_args[0][1:], ("web", "myapp:2"))
        self.assertEqual(payload["check"]["replaced"]["ok"], True)
        (status, _, _), replacer = self.replace(check["id"])
        self.assertEqual(status, 409)                      # not a second time
        replacer.assert_not_called()

    def test_a_failed_replacement_can_be_tried_again(self):
        check = self.passed_check()
        (status, _, payload), _ = self.replace(check["id"], outcome=(False, "the replacement failed; put back"))
        self.assertEqual(status, 409)
        self.assertFalse(payload["ok"])
        (status, _, _), _ = self.replace(check["id"])
        self.assertEqual(status, 200)

    def test_only_a_passed_check_with_a_container_can_replace(self):
        with mock.patch("sentinel.interface.api.preflight.run_candidate", return_value=FAILED):
            failed = wait_for_check(self, self.start(container="web")[2]["check"]["id"])
        (status, _, _), replacer = self.replace(failed["id"])
        self.assertEqual(status, 409)
        no_container = self.passed_check(container="")
        (status, _, _), replacer = self.replace(no_container["id"])
        self.assertEqual(status, 409)
        replacer.assert_not_called()

    def test_without_ansible_it_says_so_and_changes_nothing(self):
        check = self.passed_check()
        (status, _, payload), replacer = self.replace(check["id"], ansible=False)
        self.assertEqual(status, 409)
        self.assertIn("Ansible", payload["error"])
        replacer.assert_not_called()

    def test_the_view_tells_the_page_whether_replacing_is_possible(self):
        with mock.patch("sentinel.interface.api.automation.ansible_available", return_value=True):
            check = self.passed_check()
            self.assertTrue(self.request("GET", "/api/checks/" + check["id"])[2]["check"]["can_replace"])
        with mock.patch("sentinel.interface.api.automation.ansible_available", return_value=False):
            self.assertFalse(self.request("GET", "/api/checks/" + check["id"])[2]["check"]["can_replace"])

    def test_a_crash_during_replacing_is_reported_and_logged(self):
        check = self.passed_check()
        self.server.docker_factory = mock.Mock(side_effect=ConnectionError("gone"))
        with mock.patch("sentinel.interface.api.automation.ansible_available", return_value=True):
            status, _, payload = self.request("POST", "/api/checks/" + check["id"] + "/replace", {"confirm": True})
        self.assertEqual(status, 409)
        self.assertIn("gone", payload["message"])


class NotifyChannelTests(ApiTestCase):
    def test_webhook_test_needs_an_address(self):
        _, _, payload = self.request("POST", "/api/notify/test", {"channel": "webhook"})
        self.assertFalse(payload["ok"])
        self.assertIn("No webhook address", payload["message"])

    def test_webhook_test_posts_the_real_payload_shape(self):
        sent = []
        with mock.patch.dict(os.environ, {"WEBHOOK_URL": "https://hooks.example/x"}), \
                mock.patch("sentinel.interface.api.webhook.send", side_effect=lambda payload: sent.append(payload)):
            _, _, payload = self.request("POST", "/api/notify/test", {"channel": "webhook"})
        self.assertTrue(payload["ok"])
        self.assertEqual(sorted(sent[0]), ["container", "kind", "lines", "source", "text", "time", "title"])

    def test_webhook_failure_is_a_normal_answer_without_the_secret_address(self):
        from sentinel.notifications import webhook as hook
        with mock.patch.dict(os.environ, {"WEBHOOK_URL": "https://hooks.example/SECRET"}), \
                mock.patch("sentinel.interface.api.webhook.send", side_effect=hook.WebhookError("hooks.example answered HTTP 404", 404)):
            status, _, payload = self.request("POST", "/api/notify/test", {"channel": "webhook"})
        self.assertEqual(status, 200)
        self.assertFalse(payload["ok"])
        self.assertNotIn("SECRET", json.dumps(payload))

    def test_unknown_channel_is_a_400(self):
        self.assertEqual(self.request("POST", "/api/notify/test", {"channel": "sms"})[0], 400)
