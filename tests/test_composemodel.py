import isolate  # noqa: F401  (must come first: temporary database)
"""Tests for reading a compose project. `docker compose config` is faked."""

import json
import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sentinel.recovery import composemodel  # noqa: E402

CONFIG = {
    "name": "shop",
    "services": {
        "web": {"image": "nginx:1.25", "depends_on": {"api": {"condition": "service_healthy", "required": True}}},
        "api": {"build": {"context": "/p/api", "dockerfile": "Dockerfile.dev"}, "depends_on": ["db"],
                "environment": {"DB_PASSWORD": "hunter2"}},
        "db": {"image": "postgres:15", "healthcheck": {"test": ["CMD", "true"]}},
        "old": {"image": "alpine", "build": "./old", "healthcheck": {"disable": True}},
    },
}


class ParseModelTests(unittest.TestCase):

    def setUp(self):
        self.model = composemodel.parse_model(CONFIG)

    def test_name_and_images(self):
        self.assertEqual(self.model["name"], "shop")
        self.assertEqual(self.model["services"]["web"]["image"], "nginx:1.25")
        self.assertEqual(self.model["services"]["api"]["image"], "")

    def test_depends_on_in_both_compose_forms(self):
        services = self.model["services"]
        self.assertEqual(services["web"]["depends_on"], {"api": "service_healthy"})
        self.assertEqual(services["api"]["depends_on"], {"db": "service_started"})

    def test_build_paths_are_made_absolute(self):
        self.assertEqual(self.model["services"]["api"]["build"],
                         {"context": "/p/api", "dockerfile": "/p/api/Dockerfile.dev"})
        self.assertEqual(self.model["services"]["old"]["build"]["dockerfile"], os.path.join("./old", "Dockerfile"))

    def test_health_check_flag_respects_disable(self):
        services = self.model["services"]
        self.assertTrue(services["db"]["healthcheck"])
        self.assertFalse(services["old"]["healthcheck"])
        self.assertFalse(services["web"]["healthcheck"])

    def test_environment_values_are_dropped(self):
        self.assertNotIn("hunter2", json.dumps(self.model))

    def test_an_empty_project(self):
        self.assertEqual(composemodel.parse_model({}), {"name": "", "services": {}})


class LoadTests(unittest.TestCase):

    def run_with(self, **result):
        done = mock.Mock(returncode=0, stdout="", stderr="")
        for key, value in result.items():
            setattr(done, key, value)
        runner = mock.Mock(return_value=done)
        return composemodel.load("/p", run=runner), runner

    def test_a_good_answer_gives_the_model_and_asks_for_all_profiles(self):
        (model, why), runner = self.run_with(stdout=json.dumps(CONFIG))
        self.assertEqual((model["name"], why), ("shop", ""))
        command = runner.call_args[0][0]
        self.assertEqual(command[:2], ["docker", "compose"])
        self.assertIn("*", command)
        self.assertEqual(runner.call_args[1]["cwd"], "/p")

    def test_an_error_gives_its_last_line_as_the_reason(self):
        (model, why), _ = self.run_with(returncode=1, stderr="warning\nno configuration file provided: not found\n")
        self.assertIsNone(model)
        self.assertEqual(why, "no configuration file provided: not found")

    def test_garbage_output_is_reported(self):
        (model, why), _ = self.run_with(stdout="not json")
        self.assertIsNone(model)
        self.assertIn("could not be read", why)

    def test_docker_missing_or_slow(self):
        for error, word in ((FileNotFoundError(), "not found"),
                            (subprocess.TimeoutExpired("docker", 30), "did not answer")):
            model, why = composemodel.load("/p", run=mock.Mock(side_effect=error))
            self.assertIsNone(model)
            self.assertIn(word, why)


if __name__ == "__main__":
    unittest.main()
