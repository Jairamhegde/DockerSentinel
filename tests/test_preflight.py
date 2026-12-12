
import isolate  # noqa: F401  (must come first: temporary database)
"""Tests for the pre-check ("sentinel try-image"): settings, the verdict, the runner, replace, and the CLI exit codes."""

import argparse
import contextlib
import io
import unittest
from unittest import mock

import docker

from sentinel import cli
from sentinel.recovery import preflight

# What Docker really says when an image has no "python" (copied from a real run).
REAL_EXEC_ERROR = ('failed to create task for container: failed to create shim task: OCI runtime create failed: '
                   'runc create failed: unable to start container process: error during container init: '
                   'exec: "python": executable file not found in $PATH')


def attrs(**config):
    """docker inspect of a running container, with the parts the settings code reads."""
    base = {"Cmd": ["sleep", "600"], "Entrypoint": None, "Env": ["PATH=/bin", "DB=postgres://db", "MODE=prod"],
            "WorkingDir": "/srv", "User": "app", "Labels": {"owner": "me"}}
    base.update(config)
    return {
        "Name": "/web", "Image": "sha256:old", "Config": base,
        "HostConfig": {"PortBindings": {"80/tcp": [{"HostIp": "", "HostPort": "8080"}]},
                       "RestartPolicy": {"Name": "always"}, "Memory": 268435456, "NetworkMode": "default"},
        "Mounts": [{"Type": "volume", "Name": "data", "Destination": "/data", "RW": True}],
    }


OLD_IMAGE = {"Cmd": ["/bin/sh"], "Entrypoint": None, "Env": ["PATH=/bin"], "WorkingDir": "", "User": "", "Labels": {}}


class SettingsTests(unittest.TestCase):
    def test_only_what_the_user_gave_is_copied(self):
        settings = preflight.candidate_settings(attrs(), OLD_IMAGE)
        self.assertEqual(settings["command"], ["sleep", "600"])
        self.assertEqual(settings["environment"], {"DB": "postgres://db", "MODE": "prod"})
        self.assertEqual(settings["working_dir"], "/srv")
        self.assertEqual(settings["user"], "app")
        self.assertEqual(settings["mem_limit"], 268435456)

    def test_ports_volumes_restart_policy_and_labels_are_never_copied(self):
        settings = preflight.candidate_settings(attrs(), OLD_IMAGE)
        for key in ("ports", "volumes", "restart_policy", "labels", "publish_all_ports", "mounts", "detach"):
            self.assertNotIn(key, settings)

    def test_image_defaults_are_left_out_so_the_new_image_defaults_apply(self):
        same_as_image = attrs(Cmd=["/bin/sh"], Env=["PATH=/bin"], WorkingDir="", User="")
        self.assertEqual(preflight.candidate_settings(same_as_image, OLD_IMAGE).keys(), {"mem_limit"})

    def test_networks(self):
        def with_network(mode):
            data = attrs()
            data["HostConfig"]["NetworkMode"] = mode
            return preflight.candidate_settings(data, OLD_IMAGE)

        self.assertEqual(with_network("shop_default")["network"], "shop_default")
        for unsafe in ("host", "none", "container:abc123", "default", "bridge", ""):
            self.assertNotIn("network", with_network(unsafe), unsafe)


class JudgeTests(unittest.TestCase):
    def verdict(self, elapsed=0, wait=30, one_shot=False, **state):
        return preflight.judge(state, elapsed, wait, one_shot)[0]

    def test_it_must_keep_running_for_the_whole_wait(self):
        self.assertEqual(self.verdict(elapsed=10, Status="running"), "wait")
        self.assertEqual(self.verdict(elapsed=29.9, Status="running"), "wait")
        self.assertEqual(self.verdict(elapsed=30, Status="running"), "pass")

    def test_crashing_fails_at_once(self):
        verdict, reason = preflight.judge({"Status": "exited", "ExitCode": 1}, 3, 30)
        self.assertEqual(verdict, "fail")
        self.assertIn("exited with code 1 after 3 s", reason)

    def test_a_clean_exit_fails_unless_it_is_a_job(self):
        verdict, reason = preflight.judge({"Status": "exited", "ExitCode": 0}, 2, 30)
        self.assertEqual(verdict, "fail")
        self.assertIn("--one-shot", reason)
        self.assertEqual(self.verdict(one_shot=True, Status="exited", ExitCode=0), "pass")
        self.assertEqual(self.verdict(one_shot=True, Status="exited", ExitCode=2), "fail")

    def test_restarting_and_memory_kills_fail(self):
        self.assertEqual(self.verdict(Status="restarting"), "fail")
        self.assertEqual(self.verdict(Status="running", OOMKilled=True), "fail")
        self.assertEqual(self.verdict(Status="dead", ExitCode=137), "fail")

    def test_health_checks(self):
        self.assertEqual(self.verdict(elapsed=1, Status="running", Health={"Status": "unhealthy"}), "fail")
        self.assertEqual(self.verdict(elapsed=30, Status="running", Health={"Status": "healthy"}), "pass")
        self.assertEqual(self.verdict(elapsed=30, Status="running", Health={"Status": "starting"}), "wait")
        self.assertEqual(self.verdict(elapsed=61, Status="running", Health={"Status": "starting"}), "fail")

    def test_a_container_that_never_leaves_created_eventually_fails(self):
        self.assertEqual(self.verdict(elapsed=5, Status="created"), "wait")
        self.assertEqual(self.verdict(elapsed=100, Status="created"), "fail")

    def test_missing_fields_do_not_crash(self):
        self.assertEqual(preflight.judge({}, 0, 30)[0], "wait")
        self.assertEqual(self.verdict(Status="exited"), "fail")


class FakeClock:
    """Time that only moves when the code sleeps, so tests run instantly."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeCandidate:
    def __init__(self, states, start_error=None, reload_error=None):
        self.name = "web-sentinel-try-20261206-101530-1"
        self.id = "cid"
        self.states = list(states)
        self.attrs = {"State": self.states[0]}
        self.start_error = start_error
        self.reload_error = reload_error
        self.removed = False

    def start(self):
        if self.start_error:
            raise self.start_error

    def reload(self):
        if self.reload_error:
            raise self.reload_error
        if len(self.states) > 1:
            self.states.pop(0)
        self.attrs = {"State": self.states[0]}

    def remove(self, force=False):
        self.removed = True


class FakeClient:
    def __init__(self, candidate=None, has_image=True, create_error=None):
        self.candidate = candidate
        self.has_image = has_image
        self.create_error = create_error
        self.created = []
        self.images = self
        self.containers = self

    def get(self, image):
        if not self.has_image:
            raise docker.errors.ImageNotFound("no such image")
        return mock.Mock()

    def create(self, image, **keywords):
        if self.create_error:
            raise self.create_error
        self.created.append((image, keywords))
        return self.candidate


class RunCandidateTests(unittest.TestCase):
    def run_it(self, client, wait=5, **keywords):
        clock = FakeClock()
        return preflight.run_candidate(client, "web:2", keywords.pop("settings", {}), wait,
                                       sleep=clock.sleep, clock=clock, **keywords)

    def test_a_healthy_image_passes_and_the_copy_is_removed(self):
        candidate = FakeCandidate([{"Status": "running"}])
        client = FakeClient(candidate)
        result = self.run_it(client, settings={"environment": {"A": "1"}})

        self.assertTrue(result["passed"])
        self.assertIn("kept running for 5 s", result["reason"])
        self.assertTrue(candidate.removed)
        image, keywords = client.created[0]
        self.assertEqual(image, "web:2")
        self.assertEqual(keywords["labels"], {"sentinel.try": "1"})
        self.assertEqual(keywords["environment"], {"A": "1"})
        self.assertNotIn("ports", keywords)
        self.assertNotIn("volumes", keywords)
        self.assertTrue(keywords["name"].startswith("web:2".replace(":", "-") + "-sentinel-try-"))

    def test_a_crash_fails_with_the_same_diagnosis_as_a_real_failure(self):
        candidate = FakeCandidate([{"Status": "running"}, {"Status": "exited", "ExitCode": 127}])
        evidence = {"id": "cid", "name": candidate.name, "image": "web:2", "status": "exited", "exit_code": 127,
                    "oom_killed": False, "error": "", "health": "", "restart_count": 0, "finished_at": "",
                    "logs": "/bin/sh: 1: node: not found"}
        with mock.patch.object(preflight.collector, "get_evidence", return_value=evidence):
            result = self.run_it(FakeClient(candidate))

        self.assertFalse(result["passed"])
        self.assertFalse(result["error"])
        self.assertIn("exited with code 127", result["reason"])
        self.assertIn("no 'node' program", result["findings"][0]["cause"])
        self.assertTrue(candidate.removed)

    def test_a_start_failure_is_explained_with_the_real_docker_message(self):
        error = docker.errors.APIError("500 Server Error", explanation=REAL_EXEC_ERROR)
        candidate = FakeCandidate([{"Status": "created"}], start_error=error)
        evidence = {"id": "cid", "name": candidate.name, "image": "web:2", "status": "created", "exit_code": 127,
                    "oom_killed": False, "error": REAL_EXEC_ERROR, "health": "", "restart_count": 0,
                    "finished_at": "", "logs": ""}
        with mock.patch.object(preflight.collector, "get_evidence", return_value=evidence):
            result = self.run_it(FakeClient(candidate))

        self.assertFalse(result["passed"])
        self.assertIn("Docker could not start it", result["reason"])
        self.assertIn("no 'python' program", result["findings"][0]["cause"])
        self.assertTrue(candidate.removed)

    def test_a_clean_exit_is_not_diagnosed_as_a_crash(self):
        candidate = FakeCandidate([{"Status": "exited", "ExitCode": 0}])
        evidence = {"id": "cid", "name": candidate.name, "image": "web:2", "status": "exited", "exit_code": 0,
                    "oom_killed": False, "error": "", "health": "", "restart_count": 0, "finished_at": "", "logs": ""}
        with mock.patch.object(preflight.collector, "get_evidence", return_value=evidence):
            result = self.run_it(FakeClient(candidate))
        self.assertFalse(result["passed"])
        self.assertEqual(result["findings"], [])
        self.assertTrue(self.run_it(FakeClient(FakeCandidate([{"Status": "exited", "ExitCode": 0}])), one_shot=True)["passed"])

    def test_a_missing_image_is_an_error_not_a_verdict(self):
        client = FakeClient(has_image=False)
        result = self.run_it(client)
        self.assertTrue(result["error"])
        self.assertIn("not on this machine", result["reason"])
        self.assertEqual(client.created, [])

    def test_docker_refusing_to_create_the_copy_is_an_error(self):
        result = self.run_it(FakeClient(create_error=docker.errors.APIError("boom")))
        self.assertTrue(result["error"])

    def test_the_copy_is_removed_even_when_something_unexpected_breaks(self):
        candidate = FakeCandidate([{"Status": "running"}], reload_error=RuntimeError("socket closed"))
        with self.assertRaises(RuntimeError):
            self.run_it(FakeClient(candidate))
        self.assertTrue(candidate.removed)

    def test_the_copy_disappearing_is_reported(self):
        candidate = FakeCandidate([{"Status": "running"}], reload_error=docker.errors.NotFound("gone"))
        with mock.patch.object(preflight.collector, "get_evidence", return_value=None):
            result = self.run_it(FakeClient(candidate))
        self.assertFalse(result["passed"])
        self.assertIn("disappeared", result["reason"])

    def test_progress_is_reported_during_a_long_wait(self):
        ticks = []
        self.run_it(FakeClient(FakeCandidate([{"Status": "running"}])), wait=12, progress=ticks.append)
        self.assertEqual([int(tick) for tick in ticks], [5, 10])

    def test_a_removal_failure_never_hides_the_result(self):
        candidate = FakeCandidate([{"Status": "running"}])
        candidate.remove = mock.Mock(side_effect=RuntimeError("busy"))
        self.assertTrue(self.run_it(FakeClient(candidate))["passed"])


class ReplaceTests(unittest.TestCase):
    def make_client(self, container_attrs=None):
        client = mock.Mock()
        client.containers.get.return_value = mock.Mock(attrs=container_attrs or attrs())
        client.images.get.return_value = mock.Mock(attrs={"Config": OLD_IMAGE})
        return client

    def test_success_keeps_the_old_container_and_says_how_to_go_back(self):
        client = self.make_client()
        kept = {"name": "web-previous-20261206-101530", "original": "web", "policy": {"Name": "always"}}
        with mock.patch.object(preflight.archive, "archive_container", return_value=(kept, "kept")) as archived, \
                mock.patch.object(preflight.automation, "run_playbook", return_value=(True, "ok")) as playbook:
            ok, message = preflight.replace_container(client, "web", "web:2")

        self.assertTrue(ok)
        archived.assert_called_once_with(client, "web", marker="previous")
        action, variables = playbook.call_args[0]
        self.assertEqual(action, "rollback")
        self.assertEqual(variables["image"], "web:2")
        self.assertEqual(variables["container_name"], "web")
        self.assertEqual(variables["ports"], ["8080:80"])              # the user's ports and volumes survive
        self.assertEqual(variables["volumes"], ["data:/data"])
        self.assertIn("web-previous-20261206-101530", message)
        self.assertIn("docker update --restart=always web", message)

    def test_a_failed_replacement_puts_the_old_container_back(self):
        client = self.make_client()
        kept = {"name": "web-previous-x", "original": "web", "policy": {"Name": "no"}}
        with mock.patch.object(preflight.archive, "archive_container", return_value=(kept, "kept")), \
                mock.patch.object(preflight.automation, "run_playbook", return_value=(False, "line1\nImage pull failed")), \
                mock.patch.object(preflight.archive, "restore", return_value="put the failed container back as web") as restore:
            ok, message = preflight.replace_container(client, "web", "web:2")
        self.assertFalse(ok)
        restore.assert_called_once()
        self.assertIn("Image pull failed", message)
        self.assertIn("put the failed container back", message)

    def test_nothing_happens_when_the_old_container_cannot_be_kept(self):
        client = self.make_client()
        with mock.patch.object(preflight.archive, "archive_container", return_value=(None, "boom")), \
                mock.patch.object(preflight.automation, "run_playbook") as playbook:
            ok, message = preflight.replace_container(client, "web", "web:2")
        self.assertFalse(ok)
        playbook.assert_not_called()
        self.assertIn("Nothing was changed", message)

    def test_compose_containers_are_never_replaced(self):
        compose = attrs(Labels={"com.docker.compose.project": "shop", "com.docker.compose.service": "web"})
        with mock.patch.object(preflight.automation, "run_playbook") as playbook, \
                mock.patch.object(preflight.archive, "archive_container") as archived:
            ok, message = preflight.replace_container(self.make_client(compose), "web", "web:2")
        self.assertFalse(ok)
        self.assertIn("docker compose up -d", message)
        playbook.assert_not_called()
        archived.assert_not_called()

    def test_an_unreadable_container_is_reported(self):
        client = mock.Mock()
        client.containers.get.side_effect = docker.errors.NotFound("no")
        ok, message = preflight.replace_container(client, "web", "web:2")
        self.assertFalse(ok)
        self.assertIn("Nothing was changed", message)


class CliTests(unittest.TestCase):
    def arguments(self, **overrides):
        values = dict(image="web:2", container=None, wait=5.0, one_shot=False, replace=False, yes=False)
        values.update(overrides)
        return argparse.Namespace(**values)

    def run_cli(self, arguments, result=None, replace=(True, "done"), answer="yes", ansible=True):
        output = io.StringIO()
        client = mock.Mock()
        client.containers.get.return_value = mock.Mock(attrs=attrs())
        client.images.get.return_value = mock.Mock(attrs={"Config": OLD_IMAGE})
        calls = {}

        def fake_run(*args, **keywords):
            calls["run"] = (args, keywords)
            return result

        with contextlib.redirect_stdout(output), \
                mock.patch.object(cli.docker, "from_env", return_value=client), \
                mock.patch.object(preflight, "run_candidate", side_effect=fake_run), \
                mock.patch.object(preflight, "replace_container", return_value=replace) as replacer, \
                mock.patch.object(cli.automation, "ansible_available", return_value=ansible), \
                mock.patch("builtins.input", **({"return_value": answer} if answer is not None
                                               else {"side_effect": AssertionError("must not ask")})), \
                mock.patch.object(cli, "print_ticket") as ticket:
            try:
                cli.run_try_image(arguments)
                code = None
            except SystemExit as stop:
                code = stop.code
        return code, output.getvalue(), calls, replacer, ticket

    PASS = {"passed": True, "reason": "it kept running for 5 s", "error": False, "findings": [], "evidence": None}
    FAIL = {"passed": False, "reason": "it exited with code 127 after 2 s", "error": False, "findings": [{"cause": "c", "fix": "f", "command": ""}],
            "evidence": {"name": "t", "exit_code": 127, "error": "", "logs": ""}}
    ERROR = {"passed": False, "reason": "the image is missing", "error": True, "findings": [], "evidence": None}

    def test_exit_codes(self):
        self.assertEqual(self.run_cli(self.arguments(), self.PASS)[0], 0)
        self.assertEqual(self.run_cli(self.arguments(), self.FAIL)[0], 1)
        self.assertEqual(self.run_cli(self.arguments(), self.ERROR)[0], 2)

    def test_a_failed_test_shows_the_diagnosis_and_changes_nothing(self):
        code, text, calls, replacer, ticket = self.run_cli(self.arguments(container="web", replace=True), self.FAIL)
        self.assertEqual(code, 1)
        self.assertIn("FAILED: it exited with code 127", text)
        self.assertIn("Nothing was changed", text)
        ticket.assert_called_once()
        replacer.assert_not_called()

    def test_the_running_containers_settings_are_used_for_the_test(self):
        code, text, calls, *_ = self.run_cli(self.arguments(container="web"), self.PASS)
        settings = calls["run"][0][2]
        self.assertEqual(settings["environment"], {"DB": "postgres://db", "MODE": "prod"})
        self.assertIn("settings of 'web'", text)

    def test_replace_asks_first_and_cancel_changes_nothing(self):
        code, text, calls, replacer, _ = self.run_cli(self.arguments(container="web", replace=True), self.PASS, answer="no")
        self.assertEqual(code, 0)
        self.assertIn("Cancelled", text)
        replacer.assert_not_called()

    def test_replace_after_a_pass_and_a_yes(self):
        code, text, calls, replacer, _ = self.run_cli(self.arguments(container="web", replace=True), self.PASS)
        self.assertEqual(code, 0)
        replacer.assert_called_once()
        self.assertIn("Done: done", text)

    def test_yes_skips_the_question(self):
        code, _, _, replacer, _ = self.run_cli(self.arguments(container="web", replace=True, yes=True), self.PASS, answer=None)
        self.assertEqual(code, 0)
        replacer.assert_called_once()

    def test_a_failed_replacement_exits_1(self):
        code, text, *_ = self.run_cli(self.arguments(container="web", replace=True, yes=True), self.PASS,
                                      replace=(False, "the replacement failed"))
        self.assertEqual(code, 1)
        self.assertIn("NOT replaced", text)

    def test_bad_options_exit_2_before_anything_runs(self):
        self.assertEqual(self.run_cli(self.arguments(replace=True), self.PASS)[0], 2)             # no --container
        self.assertEqual(self.run_cli(self.arguments(wait=0), self.PASS)[0], 2)
        self.assertEqual(self.run_cli(self.arguments(wait=601), self.PASS)[0], 2)
        code, text, calls, *_ = self.run_cli(self.arguments(container="web", replace=True), self.PASS, ansible=False)
        self.assertEqual(code, 2)
        self.assertIn("needs Ansible", text)
        self.assertNotIn("run", calls)

    def test_an_unknown_container_exits_2(self):
        client = mock.Mock()
        client.containers.get.side_effect = docker.errors.NotFound("no")
        output = io.StringIO()
        with contextlib.redirect_stdout(output), mock.patch.object(cli.docker, "from_env", return_value=client):
            with self.assertRaises(SystemExit) as stop:
                cli.run_try_image(self.arguments(container="ghost"))
        self.assertEqual(stop.exception.code, 2)
        self.assertIn("no container called 'ghost'", output.getvalue())

    def test_docker_being_down_exits_2(self):
        with contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(cli.docker, "from_env", side_effect=docker.errors.DockerException("down")):
            with self.assertRaises(SystemExit) as stop:
                cli.run_try_image(self.arguments())
        self.assertEqual(stop.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
