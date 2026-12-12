
import isolate  # noqa: F401  (must come first: temporary database)
"""Tests for kept (archived) containers: naming rules, the archive module, and the watchers ignoring them."""

import unittest
from datetime import datetime
from unittest import mock

from sentinel.monitoring import collector, naming, tracker
from sentinel.recovery import archive
from sentinel.recovery import engine as recovery

NOW = datetime(2026, 12, 6, 10, 15, 30)


class NamingTests(unittest.TestCase):
    def test_archive_name_and_owner_round_trip(self):
        name = naming.archive_name("web", NOW)
        self.assertEqual(name, "web-failed-20261206-101530")
        self.assertEqual(naming.archive_owner(name), "web")
        self.assertTrue(naming.is_archived(name))

    def test_a_number_is_added_when_the_name_is_taken(self):
        self.assertEqual(naming.archive_name("web", NOW, 2), "web-failed-20261206-101530-2")
        self.assertEqual(naming.archive_owner("web-failed-20261206-101530-2"), "web")
        self.assertEqual(naming.archive_name("web", NOW, 1), "web-failed-20261206-101530")

    def test_owner_may_contain_dashes_and_the_marker(self):
        self.assertEqual(naming.archive_owner("my-failed-app-failed-20261206-101530"), "my-failed-app")

    def test_ordinary_names_are_not_archived(self):
        for name in ("web", "my-failed-app", "web-failed-2026", "web-failed-20261206-10153",
                     "web-failed-20261206-101530x", "failed-20261206-101530", "", None):
            self.assertFalse(naming.is_archived(name), name)
            self.assertFalse(naming.is_sentinel_made(name), name)

    def test_candidate_names(self):
        name = naming.candidate_name("ghcr.io/me/app:1.2", NOW)
        self.assertEqual(name, "ghcr.io-me-app-1.2-sentinel-try-20261206-101530")
        self.assertTrue(naming.is_candidate(name))
        self.assertTrue(naming.is_sentinel_made(name))
        self.assertFalse(naming.is_archived(name))
        self.assertFalse(naming.is_candidate("web-sentinel-try"))

    def test_clean_name_is_always_a_valid_docker_name(self):
        self.assertEqual(naming.clean_name("a b/c:d"), "a-b-c-d")
        self.assertEqual(naming.clean_name("///"), "container")
        self.assertEqual(naming.clean_name(None), "container")


class FakeContainer:
    """Just enough of docker's Container for the archive code."""

    def __init__(self, name, status="running", labels=None, policy=None, fail=None):
        self.name = name
        self.status = status
        self.removed = False
        self.calls = []
        self.fail = fail or {}
        self.attrs = {"Config": {"Labels": labels or {}},
                      "HostConfig": {"RestartPolicy": policy or {"Name": "always", "MaximumRetryCount": 0}}}

    def _maybe_fail(self, step):
        if step in self.fail:
            raise self.fail[step]

    def update(self, restart_policy=None):
        self._maybe_fail("update")
        self.calls.append(("update", restart_policy))

    def reload(self):
        self.calls.append(("reload",))

    def stop(self, timeout=10):
        self._maybe_fail("stop")
        self.calls.append(("stop", timeout))
        self.status = "exited"

    def rename(self, new_name):
        self._maybe_fail("rename")
        self.calls.append(("rename", new_name))
        self.name = new_name

    def remove(self):
        self.removed = True


class FakeClient:
    def __init__(self, containers):
        self.all = containers
        self.containers = self

    def get(self, name):
        for item in self.all:
            if item.name == name:
                return item
        raise KeyError(name)

    def list(self, all=False, filters=None):
        needle = (filters or {}).get("name", "")
        return [item for item in self.all if needle in item.name and not item.removed]


class ArchiveTests(unittest.TestCase):
    def test_a_running_container_is_stopped_made_harmless_and_renamed(self):
        web = FakeContainer("web")
        kept, message = archive.archive_container(FakeClient([web]), "web", NOW)

        self.assertEqual(kept["name"], "web-failed-20261206-101530")
        self.assertEqual(kept["original"], "web")
        self.assertEqual(kept["policy"]["Name"], "always")
        self.assertEqual(web.name, "web-failed-20261206-101530")
        steps = [call[0] for call in web.calls]
        self.assertEqual(steps, ["update", "reload", "stop", "rename"])      # policy first, then stop, then rename
        self.assertEqual(web.calls[0][1], {"Name": "no"})
        self.assertIn("kept the failed container as web-failed-", message)

    def test_a_container_that_never_started_is_not_stopped(self):
        web = FakeContainer("web", status="created")
        kept, _ = archive.archive_container(FakeClient([web]), "web", NOW)
        self.assertIsNotNone(kept)
        self.assertNotIn("stop", [call[0] for call in web.calls])

    def test_compose_containers_are_left_alone(self):
        web = FakeContainer("shop-web-1", labels={"com.docker.compose.project": "shop",
                                                   "com.docker.compose.service": "web"})
        kept, message = archive.archive_container(FakeClient([web]), "shop-web-1", NOW)
        self.assertIsNone(kept)
        self.assertIn("Docker Compose", message)
        self.assertEqual(web.calls, [])
        self.assertEqual(web.name, "shop-web-1")

    def test_a_missing_container_is_reported_not_raised(self):
        kept, message = archive.archive_container(FakeClient([]), "ghost", NOW)
        self.assertIsNone(kept)
        self.assertIn("ghost", message)

    def test_any_docker_failure_means_not_kept_and_never_raises(self):
        for step in ("update", "stop", "rename"):
            web = FakeContainer("web", fail={step: RuntimeError("boom")})
            kept, message = archive.archive_container(FakeClient([web]), "web", NOW)
            self.assertIsNone(kept, step)
            self.assertIn("could not keep web", message)
            self.assertEqual(web.name, "web")

    def test_the_restart_policy_is_put_back_when_keeping_fails_halfway(self):
        web = FakeContainer("web", fail={"rename": RuntimeError("boom")})
        archive.archive_container(FakeClient([web]), "web", NOW)
        updates = [call[1] for call in web.calls if call[0] == "update"]
        self.assertEqual(updates[0], {"Name": "no"})
        self.assertEqual(updates[-1]["Name"], "always")

    def test_a_taken_name_gets_a_number(self):
        web = FakeContainer("web")
        taken = FakeContainer("web-failed-20261206-101530", status="exited")

        class PickyContainer(FakeContainer):
            def rename(self, new_name):
                if new_name == "web-failed-20261206-101530":
                    raise RuntimeError("Conflict. The name is already in use")
                super().rename(new_name)

        web = PickyContainer("web")
        kept, _ = archive.archive_container(FakeClient([web, taken]), "web", NOW, keep=10)
        self.assertEqual(kept["name"], "web-failed-20261206-101530-2")

    def test_only_the_newest_ones_are_kept(self):
        old = [FakeContainer("web-failed-2026120" + str(day) + "-101530", status="exited") for day in range(1, 5)]
        other_app = FakeContainer("webshop-failed-20261201-101530", status="exited")
        ordinary = FakeContainer("web-failed-notes", status="exited")        # not our naming: never touched
        running = FakeContainer("web-failed-20261100-101530", status="running")
        web = FakeContainer("web")

        client = FakeClient(old + [other_app, ordinary, running, web])
        kept, message = archive.archive_container(client, "web", NOW, keep=3)

        self.assertIsNotNone(kept)
        removed = sorted(item.name for item in old if item.removed)
        # 4 old + the new one = 5 candidates; the 3 newest stay, so the 2 oldest of the 4 old go.
        self.assertEqual(removed, ["web-failed-20261201-101530", "web-failed-20261202-101530"])
        self.assertFalse(other_app.removed)
        self.assertFalse(ordinary.removed)
        self.assertFalse(running.removed)       # never removes something that is running
        self.assertIn("removed 2 older ones", message)

    def test_restore_puts_the_container_back(self):
        web = FakeContainer("web")
        client = FakeClient([web])
        kept, _ = archive.archive_container(client, "web", NOW)

        message = archive.restore(client, kept)

        self.assertEqual(web.name, "web")
        self.assertEqual(web.calls[-1], ("update", {"Name": "always", "MaximumRetryCount": 0}))
        self.assertIn("put the failed container back", message)

    def test_restore_does_nothing_when_the_name_is_taken(self):
        web = FakeContainer("web")
        client = FakeClient([web])
        kept, _ = archive.archive_container(client, "web", NOW)
        replacement = FakeContainer("web")      # the rollback did create a new "web"
        client.all.append(replacement)

        message = archive.restore(client, kept)

        self.assertIn("already in use", message)
        self.assertEqual(web.name, "web-failed-20261206-101530")


class WatchersIgnoreKeptContainersTests(unittest.TestCase):
    def evidence(self, name, **overrides):
        base = {"name": name, "status": "exited", "exit_code": 1, "error": "", "health": ""}
        base.update(overrides)
        return base

    def test_a_kept_container_is_never_a_problem(self):
        self.assertEqual(collector.get_trigger(self.evidence("web")), "crashed")
        self.assertIsNone(collector.get_trigger(self.evidence("web-failed-20261206-101530")))
        self.assertIsNone(collector.get_trigger(self.evidence("web-sentinel-try-20261206-101530")))
        self.assertIsNone(collector.get_trigger(
            self.evidence("web-failed-20261206-101530", status="created", error="could not start")))
        self.assertEqual(collector.get_trigger(self.evidence("my-failed-app")), "crashed")

    def test_a_die_event_of_a_kept_container_raises_no_problem(self):
        event = {"Action": "die", "Actor": {"ID": "abc", "Attributes": {"exitCode": "1", "name": "x"}}, "timeNano": 1}
        found = []
        evidence = self.evidence("web-failed-20261206-101530")
        with mock.patch.object(collector, "get_evidence", return_value=evidence):
            collector.handle_one_event(None, event, set(), lambda *a: found.append(a), lambda *a: None, lambda *a: None)
        self.assertEqual(found, [])

        with mock.patch.object(collector, "get_evidence", return_value=self.evidence("web")):
            collector.handle_one_event(None, event, set(), lambda *a: found.append(a), lambda *a: None, lambda *a: None)
        self.assertEqual(len(found), 1)

    def test_no_snapshot_is_recorded_for_kept_containers(self):
        client = mock.Mock()
        client.containers.get.return_value = mock.Mock(name="c")
        client.containers.get.return_value.name = "web-sentinel-try-20261206-101530"
        with mock.patch.object(tracker.store, "save_snapshot") as save:
            tracker.record_start(client, "abc")
        save.assert_not_called()


class EngineKeepsFailedContainerTests(unittest.TestCase):
    """The recovery manager archives before a rollback and restores if the rollback fails."""

    def make_manager(self):
        sent = []

        class Notifier:
            def notify(self, kind, title, lines, container=None):
                sent.append((kind, title, lines))

        manager = recovery.RecoveryManager(Notifier(), printer=lambda *_: None)
        manager.client = mock.Mock()
        manager.sent = sent
        manager.record = mock.Mock()
        return manager

    def test_keep_failed_container_uses_the_archive_module(self):
        manager = self.make_manager()
        kept = {"name": "web-failed-x", "original": "web", "policy": {"Name": "no"}}
        with mock.patch.object(archive, "archive_container", return_value=(kept, "kept it")) as run:
            self.assertEqual(manager.keep_failed_container("web"), kept)
        run.assert_called_once_with(manager.client, "web")

    def test_without_a_docker_client_nothing_is_kept_and_nothing_breaks(self):
        manager = self.make_manager()
        manager.client = None
        self.assertIsNone(manager.keep_failed_container("web"))

    def run_rollback(self, playbook_ok):
        """Drive RecoveryManager.handle() through a rollback with everything outside faked."""
        manager = self.make_manager()
        order = []
        kept = {"name": "web-failed-20261206-101530", "original": "web", "policy": {"Name": "always"}}
        evidence = {"name": "web", "id": "abc", "exit_code": 1, "logs": "", "error": "", "oom_killed": False,
                    "restart_count": 0, "image": "web:2", "status": "exited", "health": ""}
        manager.read_container = lambda *_: {"attrs": {"Image": "sha256:bad", "Name": "/web"},
                                             "info": {"memory": 0, "restart_policy": "no", "image_id": "sha256:bad"}}
        manager.image_exists = lambda *_: True
        manager.image_config = lambda *_: {}

        def fake_archive(client, name):
            order.append("archive")
            return kept, "kept it"

        def fake_playbook(action, variables):
            order.append("playbook")
            return playbook_ok, "output"

        def fake_restore(client, record):
            order.append("restore")
            return "put it back"

        with mock.patch.object(recovery.tracker, "change_analysis", return_value=([], "sha256:good")), \
                mock.patch.object(recovery, "decide", return_value=recovery.plan("rollback", "it worked before", image="sha256:good")), \
                mock.patch("sentinel.recovery.automation.rollback_vars", return_value={}), \
                mock.patch("sentinel.recovery.automation.run_playbook", side_effect=fake_playbook), \
                mock.patch.object(archive, "archive_container", side_effect=fake_archive), \
                mock.patch.object(archive, "restore", side_effect=fake_restore):
            manager.handle("failed to start", evidence, [{"cause": "c", "fix": "f", "command": ""}])
        return manager, order

    def test_a_rollback_keeps_the_failed_container_before_replacing_it(self):
        manager, order = self.run_rollback(playbook_ok=True)
        self.assertEqual(order, ["archive", "playbook"])
        self.assertEqual(manager.incidents["web"].kept, "web-failed-20261206-101530")
        detail = manager.record.call_args_list[-1][0][4]
        self.assertIn("kept as web-failed-20261206-101530", detail)

    def test_a_failed_rollback_puts_the_container_back(self):
        manager, order = self.run_rollback(playbook_ok=False)
        self.assertEqual(order, ["archive", "playbook", "restore"])
        self.assertIsNone(manager.incidents["web"].kept)

    def test_the_recovered_alert_tells_where_the_failed_container_is(self):
        manager = self.make_manager()
        incident = recovery.Incident("web")
        incident.tried = ["rollback"]
        incident.waiting = True
        incident.kept = "web-failed-20261206-101530"
        manager.incidents["web"] = incident
        manager.is_running_well = lambda *_: True

        manager.on_tick(mock.Mock())

        kind, title, lines = manager.sent[0]
        self.assertEqual(kind, "recovered")
        text = " ".join(lines)
        self.assertIn("web-failed-20261206-101530", text)
        self.assertIn("docker logs web-failed-20261206-101530", text)

    def test_no_extra_line_when_nothing_was_kept(self):
        manager = self.make_manager()
        incident = recovery.Incident("web")
        incident.tried = ["restart"]
        incident.waiting = True
        manager.incidents["web"] = incident
        manager.is_running_well = lambda *_: True
        manager.on_tick(mock.Mock())
        self.assertEqual(len(manager.sent[0][2]), 1)


if __name__ == "__main__":
    unittest.main()
