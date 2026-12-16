import isolate  # noqa: F401  (must come first: temporary database)
"""
Tests for checking the image names of a project's files. Docker and Docker Hub are faked.
"""

import os
import sys
import tempfile
import unittest
from unittest import mock

import docker

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sentinel import cli  # noqa: E402
from sentinel.recovery import sourcecheck, sourcefix  # noqa: E402

DOCKERFILE = "FROM pyhon:3.13.0-alpine AS build\nRUN x\nFROM build\nFROM scratch\nFROM ${BASE}\nFROM alpine\n"
COMPOSE = ("services:\n  web:\n    image: nginxx:1.25\n  app:\n    build: .\n    image: myapp:1\n"
           "  db:\n    image: \"postgress:15\"  # database\n")

BUILD_ERROR = ("ERROR: failed to build: failed to solve: pyhon:3.13.0-alpine: failed to resolve source metadata for "
               "docker.io/library/pyhon:3.13.0-alpine: pull access denied, repository does not exist or may require "
               "authorization: server message: insufficient_scope: authorization failed")


class ProjectTestCase(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.join(folder.name, "project")
        os.mkdir(self.folder)
        env = mock.patch.dict(os.environ, {"SENTINEL_DB": os.path.join(folder.name, "t.db")})
        env.start()
        self.addCleanup(env.stop)

    def write(self, name, text):
        sourcefix.write_file(os.path.join(self.folder, name), text)


class FindImagesTests(ProjectTestCase):

    def test_reads_from_and_image_lines_and_skips_what_cannot_be_checked(self):
        self.write("Dockerfile", DOCKERFILE)
        self.write("compose.yaml", COMPOSE)
        found = sourcecheck.find_images(self.folder)

        self.assertEqual([(item["file"], item["line"], item["image"]) for item in found], [
            ("Dockerfile", 1, "pyhon:3.13.0-alpine"), ("Dockerfile", 6, "alpine"),
            ("compose.yaml", 3, "nginxx:1.25"), ("compose.yaml", 8, "postgress:15")])
        # not checked: an earlier build stage, scratch, a variable, and an image the service builds itself

    def test_a_folder_without_images_gives_nothing(self):
        self.write("Dockerfile", "FROM scratch\n")
        self.assertEqual(sourcecheck.find_images(self.folder), [])


class BuildOutputTests(unittest.TestCase):

    def test_the_real_error_of_a_wrong_from_line_is_recognised(self):
        self.assertTrue(sourcecheck.looks_like_missing_image(BUILD_ERROR))
        self.assertTrue(sourcecheck.looks_like_missing_image("manifest for nginx:9.9 not found: manifest unknown"))

    def test_other_build_errors_are_not(self):
        self.assertFalse(sourcecheck.looks_like_missing_image("npm ERR! code ELIFECYCLE\nexit code: 1"))

    def test_the_folder_and_dockerfile_of_a_build_command(self):
        parse = sourcecheck.parse_build_arguments
        self.assertEqual(parse(["-t", "demo-app", "."]), (".", ""))
        self.assertEqual(parse(["--no-cache", "-f", "Dockerfile.dev", "-t", "a", "--build-arg", "X=1", "./app"]),
                         ("./app", "Dockerfile.dev"))
        self.assertEqual(parse(["--file=Other", "src"]), ("src", "Other"))
        self.assertEqual(parse([]), (".", ""))


class FakeClient:
    """Docker with a few local images; the registry knowledge is replaced in each test."""

    def __init__(self, local=()):
        self.local = set(local)
        self.images = self

    def get(self, name):
        if name not in self.local:
            raise docker.errors.ImageNotFound("no such image")
        return mock.Mock()


class CheckImagesTests(ProjectTestCase):

    REFS = [
        {"file": "Dockerfile", "line": 1, "image": "pyhon:3", "kind": "FROM", "hash": "h"},
        {"file": "Dockerfile", "line": 5, "image": "alpine", "kind": "FROM", "hash": "h"},
        {"file": "compose.yaml", "line": 3, "image": "pyhon:3", "kind": "image", "hash": "g"},
    ]
    CANDIDATE = {"image": "python:3", "name": "python", "official": True, "stars": 1, "name_score": 91,
                 "name_note": "", "tag_score": 100, "tag_note": "", "tag_changed": False, "major_change": False}

    def check(self, exists, found=None, test=True, local=()):
        found = found or {"status": "found", "candidates": [dict(self.CANDIDATE)]}
        with mock.patch.object(sourcecheck.imagesearch, "image_exists", side_effect=lambda client, ref: exists[ref]), \
                mock.patch.object(sourcecheck.imagesearch, "test_candidate",
                                  return_value={"passed": True, "reason": "ok", "network": True}) as tested:
            results = sourcecheck.check_images(FakeClient(local), self.REFS, test=test,
                                               find=lambda client, image: found)
        self.tested = tested
        return results

    def test_a_missing_image_gets_its_nearest_real_images_tested(self):
        results = self.check({"pyhon:3": False, "alpine": True})
        by_image = {item["image"]: item for item in results}

        self.assertEqual(by_image["alpine"]["status"], "ok")
        missing = by_image["pyhon:3"]
        self.assertEqual(missing["status"], "missing")
        self.assertEqual(len(missing["where"]), 2)                      # both files name it
        self.assertEqual(missing["candidates"][0]["image"], "python:3")
        self.assertTrue(missing["candidates"][0]["test"]["passed"])
        self.assertEqual(sourcecheck.missing_images(results), [missing])

    def test_nothing_is_pulled_without_the_test(self):
        self.check({"pyhon:3": False, "alpine": True}, test=False)
        self.tested.assert_not_called()

    def test_an_image_on_this_machine_is_fine_without_asking_the_registry(self):
        results = self.check({"pyhon:3": True, "alpine": True}, local=["alpine"])
        self.assertEqual({item["image"]: item["status"] for item in results}, {"pyhon:3": "ok", "alpine": "local"})

    def test_no_network_is_unknown_not_missing(self):
        results = self.check({"pyhon:3": None, "alpine": None})
        self.assertEqual({item["status"] for item in results}, {"unknown"})
        self.assertEqual(sourcecheck.missing_images(results), [])

    def test_the_description_lists_scores_notes_and_test_results(self):
        weak = dict(self.CANDIDATE, name_score=55, name_note="This is the nearest name, not the actual match.")
        results = self.check({"pyhon:3": False, "alpine": True}, found={"status": "found", "candidates": [weak]})
        text = "\n".join(sourcecheck.describe(results))

        self.assertIn("pyhon:3 (Dockerfile line 1, compose.yaml line 3): this image does not exist.", text)
        self.assertIn("1. python:3", text)
        self.assertIn("name match 55%", text)
        self.assertIn("nearest name, not the actual match", text)
        self.assertIn("Test: started and stayed up; with network", text)

    def test_no_similar_image_says_to_use_another(self):
        results = self.check({"pyhon:3": False, "alpine": True}, found={"status": "none", "candidates": []})
        self.assertIn("Use another image", "\n".join(sourcecheck.describe(results)))


class ApplyChoiceTests(ProjectTestCase):

    def item(self):
        return {"image": "pyhon:3.13.0-alpine", "where": [{"file": "Dockerfile", "line": 1}],
                "candidates": [{"image": "python:3.13.0-alpine"}]}

    def test_the_line_is_changed_and_a_backup_is_kept(self):
        self.write("Dockerfile", "FROM pyhon:3.13.0-alpine\nRUN x\n")
        backups = sourcecheck.apply_choice(self.folder, self.item(), "python:3.13.0-alpine")

        self.assertEqual(sourcefix.read_file(self.folder, "Dockerfile"), "FROM python:3.13.0-alpine\nRUN x\n")
        self.assertEqual(len(backups), 1)
        self.assertTrue(os.path.exists(backups[0]))

    def test_only_a_suggested_image_can_be_chosen(self):
        self.write("Dockerfile", "FROM pyhon:3.13.0-alpine\n")
        with self.assertRaises(sourcefix.SourceError):
            sourcecheck.apply_choice(self.folder, self.item(), "evil:1")
        self.assertEqual(sourcefix.read_file(self.folder, "Dockerfile"), "FROM pyhon:3.13.0-alpine\n")

    def test_an_image_in_two_files_is_changed_in_both(self):
        self.write("Dockerfile", "FROM nginxx\n")
        self.write("compose.yaml", "services:\n  a:\n    image: nginxx\n")
        item = {"image": "nginxx", "candidates": [{"image": "nginx"}],
                "where": [{"file": "Dockerfile", "line": 1}, {"file": "compose.yaml", "line": 3}]}
        self.assertEqual(len(sourcecheck.apply_choice(self.folder, item, "nginx")), 2)
        self.assertEqual(sourcefix.read_file(self.folder, "compose.yaml"), "services:\n  a:\n    image: nginx\n")


class CliTests(ProjectTestCase):

    def results(self):
        return [{"image": "pyhon:3.13.0-alpine", "status": "missing", "search": "found",
                 "where": [{"file": "Dockerfile", "line": 1}],
                 "candidates": [dict(CheckImagesTests.CANDIDATE, image="python:3.13.0-alpine"),
                                dict(CheckImagesTests.CANDIDATE, image="python:3.13.1-alpine")]}]

    def test_typing_a_number_changes_the_line(self):
        self.write("Dockerfile", "FROM pyhon:3.13.0-alpine\n")
        changed = cli.ask_to_choose(self.results(), self.folder, ask=lambda text: "2")

        self.assertEqual(changed, 1)
        self.assertEqual(sourcefix.read_file(self.folder, "Dockerfile"), "FROM python:3.13.1-alpine\n")

    def test_enter_or_a_wrong_answer_changes_nothing(self):
        self.write("Dockerfile", "FROM pyhon:3.13.0-alpine\n")
        for answer in ("", "x", "0", "3"):
            self.assertEqual(cli.ask_to_choose(self.results(), self.folder, ask=lambda text: answer), 0)
        self.assertEqual(sourcefix.read_file(self.folder, "Dockerfile"), "FROM pyhon:3.13.0-alpine\n")

    def test_a_closed_input_changes_nothing(self):
        def closed(text):
            raise EOFError
        self.assertEqual(cli.ask_to_choose(self.results(), self.folder, ask=closed), 0)

    def run_build(self, outputs, results=None, tty=True, answers=("1",)):
        """Runs `sentinel build` with the builds, checks and prompts faked. Returns (exit code, builds started)."""
        builds = []

        def fake_build(arguments):
            builds.append(arguments)
            return outputs[min(len(builds), len(outputs)) - 1]

        with mock.patch.object(cli, "stream_docker_build", side_effect=fake_build), \
                mock.patch.object(cli, "check_source_folder", return_value=(self.folder, results or [])), \
                mock.patch.object(cli, "ask_to_choose", side_effect=list(answers)), \
                mock.patch.object(cli.sys, "stdin") as stdin, \
                mock.patch("builtins.print"):
            stdin.isatty.return_value = tty
            with self.assertRaises(SystemExit) as caught:
                cli.run_build(["-t", "demo-app", "."])
        return caught.exception.code, builds

    def test_a_good_build_is_left_alone(self):
        code, builds = self.run_build([(0, "done")])
        self.assertEqual((code, len(builds)), (0, 1))

    def test_a_build_that_fails_for_another_reason_is_left_alone(self):
        code, builds = self.run_build([(1, "npm ERR! failed")])
        self.assertEqual((code, len(builds)), (1, 1))

    def test_a_wrong_from_line_is_fixed_and_the_build_runs_again(self):
        code, builds = self.run_build([(1, BUILD_ERROR), (0, "done")], results=self.results(), answers=[1])
        self.assertEqual((code, len(builds)), (0, 2))
        self.assertEqual(builds[0], ["-t", "demo-app", "."])

    def test_no_choice_means_no_second_build(self):
        code, builds = self.run_build([(1, BUILD_ERROR), (0, "done")], results=self.results(), answers=[0])
        self.assertEqual((code, len(builds)), (1, 1))

    def test_without_a_terminal_nothing_is_asked_or_changed(self):
        code, builds = self.run_build([(1, BUILD_ERROR)], results=self.results(), tty=False)
        self.assertEqual((code, len(builds)), (1, 1))

    def test_when_every_image_exists_the_build_error_is_not_ours(self):
        results = [{"image": "alpine", "status": "ok", "search": "", "where": [], "candidates": []}]
        code, builds = self.run_build([(1, BUILD_ERROR)], results=results)
        self.assertEqual((code, len(builds)), (1, 1))

    def test_it_never_builds_more_than_three_times(self):
        code, builds = self.run_build([(1, BUILD_ERROR)], results=self.results(), answers=[1, 1, 1, 1])
        self.assertEqual((code, len(builds)), (1, 3))


if __name__ == "__main__":
    unittest.main()
