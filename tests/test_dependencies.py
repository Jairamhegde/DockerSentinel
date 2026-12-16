import isolate  # noqa: F401  (must come first: temporary database)
"""Tests for the cross-container root cause in Docker Compose projects. Docker is faked."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sentinel.diagnosis import dependencies as deps  # noqa: E402
from sentinel.recovery import engine  # noqa: E402


def attrs(service, status="running", exit_code=0, health="", depends=""):
    """The parts of `docker inspect` of a compose container that matter here."""
    state = {"Status": status, "ExitCode": exit_code}
    if health:
        state["Health"] = {"Status": health}
    return {"Name": "/shop-" + service + "-1", "Config": {"Labels": {
        "com.docker.compose.project": "shop", "com.docker.compose.service": service,
        "com.docker.compose.depends_on": depends}}, "State": state}


def project(*containers):
    return {info["service"]: info for info in (deps.summarize(item) for item in containers)}


class LabelTests(unittest.TestCase):

    def test_the_label_is_read_as_service_and_condition(self):
        self.assertEqual(deps.parse_label("cache:service_started:false,db:service_healthy:true"),
                         {"cache": "service_started", "db": "service_healthy"})

    def test_empty_or_odd_labels(self):
        self.assertEqual(deps.parse_label(""), {})
        self.assertEqual(deps.parse_label(None), {})
        self.assertEqual(deps.parse_label("db"), {"db": "service_started"})

    def test_summarize_reads_labels_and_state(self):
        info = deps.summarize(attrs("api", "exited", 1, depends="db:service_started:false"))
        self.assertEqual((info["service"], info["status"], info["exit_code"]), ("api", "exited", 1))
        self.assertEqual(info["depends_on"], {"db": "service_started"})


class FailureTests(unittest.TestCase):

    def reason(self, **state):
        return deps.failure_of(deps.summarize(attrs("db", **state)))

    def test_what_counts_as_down(self):
        self.assertEqual(self.reason(status="exited", exit_code=1), "exited with code 1")
        self.assertEqual(self.reason(status="running", health="unhealthy"), "is unhealthy")
        self.assertEqual(self.reason(status="restarting"), "keeps restarting")
        self.assertEqual(self.reason(status="created"), "never started")

    def test_what_does_not(self):
        self.assertEqual(self.reason(status="running"), "")
        self.assertEqual(self.reason(status="running", health="starting"), "")
        self.assertEqual(self.reason(status="running", health="healthy"), "")

    def test_a_job_that_finished_cleanly_is_fine_when_that_was_the_condition(self):
        info = deps.summarize(attrs("migrate", "exited", 0))
        self.assertEqual(deps.failure_of(info, "service_completed_successfully"), "")
        self.assertEqual(deps.failure_of(info, "service_started"), "exited with code 0")


class RootCauseTests(unittest.TestCase):

    def test_the_deepest_failing_dependency_is_the_cause(self):
        summaries = project(
            attrs("web", "exited", 1, depends="api:service_started:false"),
            attrs("api", "exited", 1, depends="db:service_started:false,cache:service_started:false"),
            attrs("db", "exited", 1), attrs("cache"))
        cause = deps.find_root_cause("web", summaries)
        self.assertEqual((cause["service"], cause["reason"], cause["chain"]), ("db", "exited with code 1", ["web", "api", "db"]))

    def test_a_failing_service_with_healthy_dependencies_has_no_outside_cause(self):
        summaries = project(attrs("api", "exited", 1, depends="db:service_healthy:false"),
                            attrs("db", health="healthy"))
        self.assertIsNone(deps.find_root_cause("api", summaries))

    def test_a_dependency_that_is_down_but_whose_own_dependencies_are_fine_is_the_cause(self):
        summaries = project(attrs("api", "exited", 1, depends="db:service_healthy:false"),
                            attrs("db", health="unhealthy", depends="disk:service_started:false"), attrs("disk"))
        self.assertEqual(deps.find_root_cause("api", summaries)["service"], "db")

    def test_services_not_in_the_project_and_cycles_are_ignored(self):
        summaries = project(attrs("a", "exited", 1, depends="b:service_started:false,ghost:service_started:false"),
                            attrs("b", "running", depends="a:service_started:false"))
        self.assertIsNone(deps.find_root_cause("a", summaries))

    def test_a_service_nothing_depends_on_has_no_cause(self):
        self.assertIsNone(deps.find_root_cause("db", project(attrs("db", "exited", 1))))


CAUSE = {"service": "db", "reason": "exited with code 1", "chain": ["api", "db"]}


def evidence(**overrides):
    base = {"id": "x", "name": "shop-api-1", "image": "api", "status": "exited", "exit_code": 1,
            "oom_killed": False, "error": "", "health": "", "restart_count": 0, "logs": "connection refused"}
    base.update(overrides)
    return base


class DecideTests(unittest.TestCase):

    BOX = {"memory": 0, "restart_policy": "no", "image_id": "sha256:a"}

    def decide(self, dependency=CAUSE, **overrides):
        return engine.decide("crashed", evidence(**overrides), [], self.BOX, None, [], dependency)

    def test_a_down_dependency_blocks_any_repair(self):
        result = self.decide()
        self.assertEqual(result["action"], "blocked_by_dependency")
        self.assertIn("'db'", result["reason"])
        self.assertEqual(result["dependency"], CAUSE)

    def test_without_a_dependency_cause_the_normal_rules_apply(self):
        self.assertNotEqual(self.decide(dependency=None)["action"], "blocked_by_dependency")

    def test_an_out_of_memory_kill_is_not_blamed_on_a_dependency(self):
        self.assertNotEqual(self.decide(oom_killed=True, exit_code=137)["action"], "blocked_by_dependency")


class ManagerTests(unittest.TestCase):

    def manager(self, containers):
        notifier = mock.Mock()
        manager = engine.RecoveryManager(notifier, lambda text: None, enabled=True)
        manager.client = mock.Mock()
        manager.client.containers.list.return_value = [mock.Mock(attrs=item) for item in containers]
        return manager

    def test_the_cause_is_read_from_the_whole_compose_project(self):
        api = attrs("api", "exited", 1, depends="db:service_started:false")
        manager = self.manager([api, attrs("db", "exited", 1)])
        self.assertEqual(manager.dependency_cause(api)["service"], "db")
        manager.client.containers.list.assert_called_once_with(all=True, filters={"label": "com.docker.compose.project=shop"})

    def test_a_container_outside_compose_has_no_cause_and_asks_nothing(self):
        manager = self.manager([])
        self.assertIsNone(manager.dependency_cause({"Config": {"Labels": {}}}))
        manager.client.containers.list.assert_not_called()

    def test_a_docker_problem_means_no_cause_found(self):
        manager = self.manager([])
        manager.client.containers.list.side_effect = RuntimeError("down")
        self.assertIsNone(manager.dependency_cause(attrs("api", "exited", 1)))

    def test_a_replica_that_is_down_wins_over_one_that_is_fine(self):
        api = attrs("api", "exited", 1, depends="db:service_started:false")
        manager = self.manager([api, attrs("db"), attrs("db", "exited", 2)])
        self.assertEqual(manager.dependency_cause(api)["reason"], "exited with code 2")

    def test_the_owner_is_told_the_root_cause_and_nothing_is_restarted(self):
        manager = self.manager([])
        incident = engine.Incident("shop-api-1")
        decision = {"action": "blocked_by_dependency", "reason": "r", "dependency": CAUSE}
        with mock.patch.object(engine.store, "save_action") as saved:
            manager.report_dependency(incident, "crashed", attrs("api"), decision, ["Cause: x"], "failed", "t")

        kind, title, lines = manager.notifier.notify.call_args[0]
        self.assertEqual(kind, "failed")
        self.assertIn("'db' is down", title)
        text = "\n".join(lines)
        self.assertIn("'db' exited with code 1 (api needs db)", text)
        self.assertIn("docker compose logs db", text)
        self.assertIn("docker compose restart api", text)
        self.assertEqual(saved.call_args[0][:3], ("shop-api-1", "blocked_by_dependency", "suggested"))
        self.assertIsNotNone(incident.gave_up_at)


if __name__ == "__main__":
    unittest.main()
