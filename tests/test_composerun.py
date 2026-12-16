import isolate  # noqa: F401  (must come first: temporary database)
"""Tests for reading a `docker compose` command line and its failure output (text copied from real runs)."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sentinel import cli  # noqa: E402
from sentinel.recovery import composerun  # noqa: E402

BUILD_OUTPUT = """#9 [api 2/3] RUN echo hi
#9 CACHED
#12 [api 3/3] RUN exit 3
#12 ERROR: process "/bin/sh -c exit 3" did not complete successfully: exit code: 3
#13 [worker internal] load metadata for docker.io/library/pyhon:3.13
#13 CANCELED
target api: failed to solve: process "/bin/sh -c exit 3" did not complete successfully: exit code: 3
"""
MISSING = """#13 [worker internal] load metadata for docker.io/library/pyhon:3.13
#13 ERROR: pull access denied, repository does not exist or may require authorization
"""
SINGLE = 'target api: failed to solve: process "/bin/sh -c x" did not complete successfully: exit code: 127\n'
DEPENDENCY = "dependency failed to start: container shop-db-1 is unhealthy\n"


class ArgumentTests(unittest.TestCase):

    def test_plain_commands(self):
        self.assertEqual(composerun.parse_arguments(["up", "-d", "--build"]), (".", "up"))
        self.assertEqual(composerun.parse_arguments([]), (".", ""))

    def test_the_folder_comes_from_the_file_or_project_directory(self):
        self.assertEqual(composerun.parse_arguments(["-f", "app/compose.yaml", "up"]), ("app", "up"))
        self.assertEqual(composerun.parse_arguments(["--file=app/c.yml", "build"]), ("app", "build"))
        self.assertEqual(composerun.parse_arguments(["-f", "compose.yaml", "up"]), (".", "up"))
        self.assertEqual(composerun.parse_arguments(["-f", "a/c.yml", "--project-directory", "b", "up"]), ("b", "up"))

    def test_option_values_are_not_taken_for_the_subcommand(self):
        self.assertEqual(composerun.parse_arguments(["-p", "shop", "--profile", "debug", "build", "api"]), (".", "build"))


class AnalyzeTests(unittest.TestCase):

    def test_the_failing_step_is_named_with_its_service(self):
        found = composerun.analyze_failure(BUILD_OUTPUT)
        self.assertEqual(len(found["builds"]), 1)
        build = found["builds"][0]
        self.assertEqual((build["service"], build["step"]), ("api", "RUN exit 3"))
        self.assertIn("exit code: 3", build["error"])

    def test_a_missing_image_is_attributed_to_its_service(self):
        build = composerun.analyze_failure(MISSING)["builds"][0]
        self.assertEqual(build["service"], "worker")
        self.assertIn("load metadata", build["step"])

    def test_the_target_line_is_used_when_no_step_has_an_error(self):
        build = composerun.analyze_failure(SINGLE)["builds"][0]
        self.assertEqual((build["service"], build["step"]), ("api", ""))

    def test_a_failed_dependency_is_named(self):
        found = composerun.analyze_failure(DEPENDENCY, services=["web", "db"])
        self.assertEqual(found["dependencies"], [{"needed": "db", "what": "is unhealthy"}])

    def test_container_names_with_dashes_use_the_known_services(self):
        self.assertEqual(composerun.service_of("my-shop-api-db-1", ["db", "api-db"]), "api-db")
        self.assertEqual(composerun.service_of("shop-db-2"), "db")

    def test_nothing_to_report_for_other_output(self):
        self.assertEqual(composerun.analyze_failure("all good\n"), {"builds": [], "dependencies": []})


class DescribeTests(unittest.TestCase):

    def test_a_build_failure_points_at_the_step_and_the_command_to_see_it(self):
        text = "\n".join(composerun.describe_failure(composerun.analyze_failure(BUILD_OUTPUT)))
        self.assertIn("service 'api' failed at step 'RUN exit 3'", text)
        self.assertIn("docker compose build --progress=plain api", text)

    def test_exit_code_127_explains_the_missing_program(self):
        text = "\n".join(composerun.describe_failure(composerun.analyze_failure(SINGLE)))
        self.assertIn("not installed in the image", text)

    def test_a_dependency_failure_says_to_fix_the_dependency_first(self):
        text = "\n".join(composerun.describe_failure(composerun.analyze_failure(DEPENDENCY, ["db"])))
        self.assertIn("dependency 'db' is unhealthy", text)
        self.assertIn("docker compose logs db", text)


MISSING_IMAGE = "failed to resolve source metadata for docker.io/library/pyhon:3: pull access denied, repository does not exist"


class RunComposeTests(unittest.TestCase):

    def run_compose(self, arguments, outputs, fixes=()):
        """Runs `sentinel compose` with docker faked. Returns (exit code, docker runs, printed text)."""
        runs = []

        def fake_docker(command, given):
            runs.append((command, given))
            return outputs[min(len(runs), len(outputs)) - 1]

        printed = []
        with mock.patch.object(cli, "stream_docker", side_effect=fake_docker), \
                mock.patch.object(cli, "offer_source_fix", side_effect=list(fixes)) as offer, \
                mock.patch.object(cli, "compose_services", return_value=["api", "db"]), \
                mock.patch("builtins.print", side_effect=lambda *a: printed.append(" ".join(map(str, a)))):
            with self.assertRaises(SystemExit) as caught:
                cli.run_compose(arguments)
        self.offer = offer
        return caught.exception.code, runs, "\n".join(printed)

    def test_a_good_run_passes_straight_through(self):
        code, runs, _ = self.run_compose(["up", "-d"], [(0, "")])
        self.assertEqual((code, len(runs)), (0, 1))
        self.assertEqual(runs[0], (["docker", "compose"], ["up", "-d"]))

    def test_other_commands_are_not_wrapped(self):
        code, runs, text = self.run_compose(["exec", "api", "sh"], [(0, "")])
        self.assertEqual((code, runs), (2, []))
        self.assertIn("up, build, create, pull", text)

    def test_a_failed_build_is_explained_by_service_and_keeps_the_exit_code(self):
        code, runs, text = self.run_compose(["build"], [(3, BUILD_OUTPUT)])
        self.assertEqual((code, len(runs)), (3, 1))
        self.assertIn("service 'api' failed at step 'RUN exit 3'", text)
        self.offer.assert_not_called()

    def test_a_failed_dependency_is_explained(self):
        code, _, text = self.run_compose(["up"], [(1, DEPENDENCY)])
        self.assertEqual(code, 1)
        self.assertIn("dependency 'db' is unhealthy", text)

    def test_a_missing_image_is_fixed_and_the_command_runs_again(self):
        code, runs, text = self.run_compose(["build"], [(1, MISSING_IMAGE), (0, "")], fixes=[True])
        self.assertEqual((code, len(runs)), (0, 2))
        self.assertIn("Running again", text)

    def test_no_fix_chosen_means_no_second_run(self):
        code, runs, _ = self.run_compose(["build"], [(1, MISSING_IMAGE)], fixes=[False])
        self.assertEqual((code, len(runs)), (1, 1))

    def test_it_never_runs_more_than_three_times(self):
        code, runs, _ = self.run_compose(["up"], [(1, MISSING_IMAGE)], fixes=[True, True, True, True])
        self.assertEqual((code, len(runs)), (1, 3))


if __name__ == "__main__":
    unittest.main()
