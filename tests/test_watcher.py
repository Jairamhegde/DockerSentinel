
import isolate  # noqa: F401  (must come first: temporary database)
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from sentinel import watcher as watcher_module
from sentinel.storage import store
from sentinel.watcher import Watcher

# Tests must never post to a real webhook / bot that is set in the developer's shell.
os.environ.pop("WEBHOOK_URL", None)
os.environ["SENTINEL_DESKTOP"] = "0"       # no real pop-ups while testing


def evidence(name="web"):
    return {"id": name + "-id", "name": name, "image": "img", "exit_code": 1, "oom_killed": False,
            "error": "", "finished_at": "2026-01-01T00:00:00Z", "logs": "log"}


def wait_until(condition, seconds=3.0):
    """Poll `condition()` until it is true or the time is up; returns its last value."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


class FakeDocker:
    """A Docker client that is reachable and does nothing else."""

    def ping(self):
        return True


def idle(*arguments, **keywords):
    """Replacement for a watching loop: just waits for the stop flag (its last argument)."""
    stop = arguments[-1] if arguments else keywords["stop"]
    stop.wait()


class WatcherTestCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        env = mock.patch.dict(os.environ, {"SENTINEL_DB": os.path.join(self.folder.name, "t.db")})
        env.start()
        self.addCleanup(env.stop)
        for name in ("SENTINEL_RETENTION_DAYS",):
            os.environ.pop(name, None)

        # no real Docker: the watching loops just wait for the stop flag
        for target in ("sentinel.watcher.collector.watch_events", "sentinel.watcher.collector.scan_failed_starts",
                       "sentinel.watcher.memory.watch_memory"):
            patcher = mock.patch(target, side_effect=idle)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch("sentinel.watcher.tracker.record_running_containers")
        patcher.start()
        self.addCleanup(patcher.stop)
        # restart quickly in tests
        for name, value in (("RESTART_DELAY_MIN", 0.01), ("RESTART_DELAY_MAX", 0.05)):
            patcher = mock.patch.object(watcher_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.watchers = []
        self.addCleanup(self.stop_all)

    def make(self, **keywords):
        keywords.setdefault("docker_factory", FakeDocker)
        watcher = Watcher(**keywords)
        self.watchers.append(watcher)
        return watcher

    def stop_all(self):
        for watcher in self.watchers:
            watcher.stop()


class LifecycleTests(WatcherTestCase):
    def test_start_and_stop_end_every_thread(self):
        watcher = self.make()
        ok, _ = watcher.start(recover=False)
        self.assertTrue(ok)
        status = watcher.status()
        self.assertEqual(status["state"], "running")
        self.assertFalse(status["recover"])
        self.assertTrue(wait_until(lambda: watcher.docker_ok is True))
        threads = list(watcher.threads.values())

        watcher.stop()

        self.assertEqual(watcher.status()["state"], "stopped")
        self.assertFalse(any(thread.is_alive() for thread in threads))

    def test_it_can_be_started_again_after_stopping(self):
        watcher = self.make()
        for _ in range(3):
            self.assertTrue(watcher.start()[0])
            watcher.stop()
            self.assertEqual(watcher.status()["state"], "stopped")

    def test_start_twice_and_stop_when_stopped_are_harmless(self):
        watcher = self.make()
        watcher.stop()
        self.assertTrue(watcher.start()[0])
        ok, message = watcher.start()
        self.assertTrue(ok)
        self.assertIn("already", message)

    def test_start_and_stop_are_written_to_the_activity_log(self):
        watcher = self.make()
        watcher.start()
        watcher.stop()
        text = " ".join(event["message"] for event in store.load_events(50))
        self.assertIn("Monitoring started", text)
        self.assertIn("Monitoring stopped", text)

    def test_the_recovery_worker_ends_on_stop(self):
        watcher = self.make()
        watcher.start()
        manager = watcher.recovery
        watcher.stop()
        self.assertTrue(manager.stop_event.is_set())


class DockerDownTests(WatcherTestCase):
    def test_monitoring_waits_for_docker_and_connects_when_it_returns(self):
        available = {"yes": False}

        def factory():
            if not available["yes"]:
                raise ConnectionError("Docker is not running")
            return FakeDocker()

        watcher = self.make(docker_factory=factory)
        ok, _ = watcher.start()
        self.assertTrue(ok)                                   # starts even though Docker is down

        self.assertTrue(wait_until(lambda: watcher.status()["docker_ok"] is False))
        self.assertIn("Docker is not running", watcher.status()["docker_error"])
        self.assertEqual(watcher.status()["state"], "running")

        available["yes"] = True
        self.assertTrue(wait_until(lambda: watcher.status()["docker_ok"] is True))
        self.assertEqual(watcher.status()["docker_error"], "")

    def test_the_same_outage_is_not_logged_over_and_over(self):
        watcher = self.make(docker_factory=mock.Mock(side_effect=ConnectionError("down")))
        watcher.start()
        self.assertTrue(wait_until(lambda: watcher.status()["components"]["events"]["restarts"] >= 5))
        watcher.stop()
        lines = [e for e in store.load_events(200) if e["source"] == "events"]
        self.assertEqual(len(lines), 1)


class SupervisionTests(WatcherTestCase):
    def test_a_crashing_thread_is_started_again(self):
        calls = {"count": 0}

        def flaky(stop):
            calls["count"] += 1
            if calls["count"] < 3:
                raise RuntimeError("boom")
            stop.wait()

        watcher = self.make()
        watcher.state = "running"
        watcher.stop_event = threading.Event()
        watcher.launch("flaky", flaky)

        self.assertTrue(wait_until(lambda: calls["count"] >= 3))
        info = watcher.status()["components"]["flaky"]
        self.assertEqual(info["restarts"], 2)
        self.assertIn("boom", info["last_error"])
        self.assertTrue(info["alive"])
        watcher.state = "stopped"
        watcher.stop_event.set()

    def test_a_loop_that_returns_by_itself_is_also_restarted(self):
        calls = {"count": 0}

        def short(stop):
            calls["count"] += 1

        watcher = self.make()
        watcher.state = "running"
        watcher.stop_event = threading.Event()
        watcher.launch("short", short)
        self.assertTrue(wait_until(lambda: calls["count"] >= 3))
        watcher.stop_event.set()

    def test_stop_interrupts_the_pause_between_restarts(self):
        watcher = self.make(docker_factory=mock.Mock(side_effect=ConnectionError("down")))
        with mock.patch.object(watcher_module, "RESTART_DELAY_MIN", 30), \
                mock.patch.object(watcher_module, "RESTART_DELAY_MAX", 30):
            watcher.start()
            self.assertTrue(wait_until(lambda: watcher.status()["components"]["events"]["restarts"] >= 1))
            began = time.monotonic()
            watcher.stop()
            self.assertLess(time.monotonic() - began, 5)


class ProblemTests(WatcherTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("sentinel.watcher.tracker.diagnose_with_history",
                             return_value=[{"cause": "c", "fix": "f", "command": ""}])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_new_problem_is_saved_shown_and_sent_to_recovery_once(self):
        shown = []
        watcher = self.make(on_ticket=lambda *args: shown.append(args))
        watcher.recovery = mock.Mock()

        watcher.on_problem("crashed", evidence())
        watcher.on_problem("crashed", evidence())       # the same failure again

        self.assertEqual(len(store.load_history(10)), 1)
        self.assertEqual(len(shown), 1)
        self.assertEqual(shown[0][2], "crashed")
        watcher.recovery.on_failure.assert_called_once()
        self.assertTrue(any(e["level"] == "ticket" for e in store.load_events(10)))

    def test_a_failing_database_does_not_stop_the_event_stream(self):
        watcher = self.make()
        with mock.patch("sentinel.watcher.store.save_diagnosis", side_effect=RuntimeError("disk full")):
            watcher.on_problem("crashed", evidence())       # must not raise
        # (logging also uses the database; the call above simply must not raise)

    def test_a_failing_ticket_printer_does_not_stop_recovery(self):
        def broken(*arguments):
            raise RuntimeError("terminal closed")

        watcher = self.make(on_ticket=broken)
        watcher.recovery = mock.Mock()
        watcher.on_problem("crashed", evidence())
        watcher.recovery.on_failure.assert_called_once()


class SayTests(WatcherTestCase):
    def test_messages_go_to_the_terminal_and_the_log_with_source_and_level(self):
        printed = []
        watcher = self.make(printer=printed.append)

        watcher.say("[recovery] playbook finished")
        watcher.say("[notify] web crashed")
        watcher.say("[recovery] playbook FAILED: nope")

        self.assertEqual(len(printed), 3)
        events = {e["message"]: e for e in store.load_events(10)}
        self.assertEqual(events["playbook finished"]["source"], "recovery")
        self.assertEqual(events["playbook finished"]["level"], "info")
        self.assertEqual(events["web crashed"]["level"], "alert")
        self.assertEqual(events["playbook FAILED: nope"]["level"], "warning")

    def test_a_broken_printer_never_raises(self):
        watcher = self.make(printer=mock.Mock(side_effect=OSError("closed")))
        watcher.say("hello")


class ExitCodeTests(unittest.TestCase):
    def test_the_exit_code_is_read_from_the_status_text(self):
        self.assertEqual(watcher_module.exit_code_from_status("Exited (137) 5 minutes ago"), 137)
        self.assertEqual(watcher_module.exit_code_from_status("Exited (0) 2 hours ago"), 0)
        self.assertEqual(watcher_module.exit_code_from_status("Exited (-1) 1 second ago"), -1)

    def test_other_statuses_have_none(self):
        for text in ("Up 3 minutes (healthy)", "Created", "Restarting (1) 5 seconds ago", "", None):
            self.assertIsNone(watcher_module.exit_code_from_status(text), text)


class ContainerListTests(WatcherTestCase):
    def test_rows_are_built_from_one_docker_call(self):
        client = mock.Mock()
        client.api.containers.return_value = [
            {"Id": "abcdef1234567890", "Names": ["/web"], "Image": "nginx:1", "State": "running",
             "Status": "Up 3 minutes (healthy)", "Labels": {}},
            {"Id": "0123456789abcdef", "Names": ["/db"], "Image": "pg", "State": "exited",
             "Status": "Exited (1) 2 minutes ago", "Labels": {"com.docker.compose.project": "shop",
                                                              "com.docker.compose.service": "db"}},
        ]
        watcher = self.make()
        with mock.patch("sentinel.watcher.docker.from_env", return_value=client):
            ok, error, rows = watcher.list_containers()

        self.assertTrue(ok)
        self.assertEqual([row["name"] for row in rows], ["db", "web"])
        by_name = {row["name"]: row for row in rows}
        self.assertEqual(by_name["web"]["health"], "healthy")
        self.assertEqual(by_name["web"]["app_key"], "name:web")
        self.assertEqual(by_name["db"]["app_key"], "compose:shop/db")
        self.assertEqual(by_name["web"]["id"], "abcdef123456")
        self.assertIsNone(by_name["web"]["exit_code"])
        self.assertIn("created", by_name["web"])
        self.assertEqual(by_name["db"]["exit_code"], 1)
        self.assertFalse(by_name["web"]["archived"])

    def test_docker_being_down_is_reported_not_raised(self):
        watcher = self.make()
        with mock.patch("sentinel.watcher.docker.from_env", side_effect=ConnectionError("no socket")):
            ok, error, rows = watcher.list_containers()
        self.assertFalse(ok)
        self.assertIn("no socket", error)
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
