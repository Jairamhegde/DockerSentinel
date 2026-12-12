"""

import isolate  # noqa: F401  (must come first: temporary database)
Tests for the start-command repair. No Docker, no Ansible, no network.
"""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.pop("WEBHOOK_URL", None)

from sentinel.diagnosis import changes  # noqa: E402
from sentinel.recovery import automation, engine as recovery, repairs  # noqa: E402

NOT_FOUND = 'exec: "shh": executable file not found in $PATH'
GOOD = {"_argv.command": ["sh", "app.sh"], "_argv.entrypoint": None}
ATTRS = {"Name": "/web", "Image": "sha256:new", "HostConfig": {},
         "Config": {"Cmd": ["shh", "app.sh"], "Entrypoint": None}}


def evidence(error=NOT_FOUND, logs=""):
    return {"name": "web", "error": error, "logs": logs, "oom_killed": False}


def first_repair(config, good, ev, files=()):
    found = repairs.command_repairs(config, good, ev, lambda directory: list(files))
    return found[0] if found else None


class CommandRepairTests(unittest.TestCase):

    def test_restores_the_last_good_command(self):
        repair = first_repair(ATTRS["Config"], GOOD, evidence())
        self.assertEqual(repair["command"], ["sh", "app.sh"])
        self.assertTrue(repair["trusted"])

    def test_restores_after_a_wrong_file_name(self):
        config = {"Cmd": ["sh", "ap.sh"]}
        repair = first_repair(config, GOOD, evidence("", "sh: can't open 'ap.sh'"))
        self.assertEqual(repair["command"], ["sh", "app.sh"])

    def test_typo_without_a_good_run_is_only_a_guess(self):
        repair = first_repair(ATTRS["Config"], None, evidence())
        self.assertEqual(repair["command"], ["sh", "app.sh"])
        self.assertFalse(repair["trusted"])

    def test_other_failures_are_left_alone(self):
        self.assertIsNone(first_repair(ATTRS["Config"], GOOD, evidence("", "KeyError: 'X'")))

    def test_stored_argv_is_not_reported_as_a_change(self):
        self.assertEqual(changes.compare({"command": "a"}, {"command": "a", "_argv.command": ["a"]}), [])

    def test_variables_keep_the_image_and_use_the_new_command(self):
        variables = automation.fix_command_vars(ATTRS, {}, ["sh", "app.sh"], None)
        self.assertEqual(variables["image"], "sha256:new")
        self.assertEqual(variables["command"], ["sh", "app.sh"])
        self.assertNotIn("entrypoint", variables)


class FileNameTests(unittest.TestCase):

    CONFIG = {"Cmd": ["python", "ap.py"], "WorkingDir": "/app"}
    ERROR = "python: can't open file '/app/ap.py': [Errno 2] No such file or directory"

    def test_suggests_the_closest_file_of_the_same_kind(self):
        repair = first_repair(self.CONFIG, None, evidence("", self.ERROR), ["app.sh", "readme.md", "app.py"])
        self.assertEqual(repair["command"], ["python", "app.py"])
        self.assertFalse(repair["trusted"])

    def test_keeps_the_folder_of_the_argument(self):
        config = {"Cmd": ["node", "src/sever.js"], "WorkingDir": "/app"}
        asked = []
        found = repairs.command_repairs(config, None, evidence("", "Cannot find module '/app/src/sever.js'"),
                                        lambda directory: asked.append(directory) or ["server.js"])
        self.assertEqual(asked, ["/app/src"])
        self.assertEqual(found[0]["command"], ["node", "src/server.js"])

    def test_nothing_alike_means_no_guess(self):
        self.assertIsNone(first_repair(self.CONFIG, None, evidence("", self.ERROR), ["main.py"]))

    def test_an_existing_file_is_not_replaced(self):
        self.assertIsNone(first_repair(self.CONFIG, None, evidence("", self.ERROR), ["ap.py", "app.py"]))

    def test_another_missing_file_does_not_change_the_command(self):
        ev = evidence("", "FileNotFoundError: No such file or directory: 'data.csv'")
        self.assertIsNone(first_repair(self.CONFIG, None, ev, ["app.py"]))


class TryRepairTests(unittest.TestCase):

    def try_repair(self, good, passed=True, enabled=True, tried=()):
        manager = recovery.RecoveryManager(None, printer=lambda *_: None, enabled=enabled)
        manager.image_config = lambda image_id: {}
        snapshot = {"data": good} if good else None
        with mock.patch.object(recovery.tracker, "load_runs", return_value=(snapshot, {})), \
                mock.patch.object(recovery.preflight, "run_candidate",
                                  return_value={"passed": passed, "reason": "r"}) as test:
            return manager.try_repair(ATTRS, evidence(), list(tried)), test

    def test_verified_good_command_is_applied(self):
        decision, test = self.try_repair(GOOD)
        self.assertEqual(decision["action"], "fix_command")
        self.assertEqual(test.call_args[0][2]["command"], ["sh", "app.sh"])

    def test_verified_guess_is_only_reported(self):
        decision, _ = self.try_repair(None)
        self.assertEqual(decision["action"], "give_up")
        self.assertIn("sh app.sh", decision["reason"])

    def test_a_guess_is_tested_without_a_network(self):
        _, test = self.try_repair(None)
        self.assertEqual(test.call_args[0][2]["network_mode"], "none")

    def test_failed_test_falls_back_to_the_normal_rules(self):
        self.assertIsNone(self.try_repair(GOOD, passed=False)[0])

    def test_monitor_only_and_second_attempt_start_no_test_copy(self):
        for options in ({"enabled": False}, {"tried": ["fix_command"]}):
            decision, test = self.try_repair(GOOD, **options)
            self.assertIsNone(decision)
            test.assert_not_called()


if __name__ == "__main__":
    unittest.main()
