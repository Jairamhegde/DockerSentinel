"""

import isolate  # noqa: F401  (must come first: temporary database)
Tests for changing the user's source files. Docker is faked.
"""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sentinel.recovery import sourcefix  # noqa: E402
from sentinel.storage import store  # noqa: E402

OLD = {"command": ["shh", "app.sh"], "entrypoint": None}
NEW = {"command": ["sh", "app.sh"], "entrypoint": None}
TEXT = 'FROM alpine\nCOPY app.sh .\nCMD ["shh", "app.sh"]\n'


class PlanChangeTests(unittest.TestCase):

    def test_changes_only_the_command_line(self):
        changed, edits = sourcefix.plan_change(TEXT, True, OLD, NEW)
        self.assertEqual(changed, TEXT.replace('"shh"', '"sh"'))
        self.assertEqual(edits[0]["line"], 3)

    def test_shell_form_stays_shell_form(self):
        old = {"command": ["/bin/sh", "-c", "pyhton app.py"]}
        new = {"command": ["/bin/sh", "-c", "python app.py"]}
        changed, _ = sourcefix.plan_change("FROM a\r\nCMD pyhton app.py\r\n", True, old, new)
        self.assertEqual(changed, "FROM a\r\nCMD python app.py\r\n")

    def test_compose_command_as_text(self):
        changed, _ = sourcefix.plan_change("services:\n  web:\n    command: shh app.sh\n", False, OLD, NEW)
        self.assertIn("    command: sh app.sh\n", changed)

    def test_a_command_typed_in_docker_run_is_not_in_the_file(self):
        with self.assertRaises(sourcefix.SourceError):
            sourcefix.plan_change('FROM alpine\nCMD ["sh", "other.sh"]\n', True, OLD, NEW)

    def test_an_earlier_build_stage_is_ignored(self):
        with self.assertRaises(sourcefix.SourceError):
            sourcefix.plan_change('FROM a\nCMD ["shh", "app.sh"]\nFROM b\n', True, OLD, NEW)

    def test_two_matching_lines_are_left_alone(self):
        text = "services:\n  a:\n    command: shh app.sh\n  b:\n    command: shh app.sh\n"
        with self.assertRaises(sourcefix.SourceError):
            sourcefix.plan_change(text, False, OLD, NEW)

    def test_secrets_are_hidden(self):
        self.assertNotIn("hunter2", sourcefix.redact("ENV DB_PASSWORD=hunter2\n"))


class ApplyTests(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.join(folder.name, "project")
        os.mkdir(self.folder)
        env = mock.patch.dict(os.environ, {"SENTINEL_DB": os.path.join(folder.name, "t.db")})
        env.start()
        self.addCleanup(env.stop)
        self.path = os.path.join(self.folder, "Dockerfile")
        sourcefix.write_file(self.path, TEXT)
        self.client = mock.Mock()
        self.client.containers.get.return_value.attrs = {
            "Name": "/web", "Image": "sha256:a", "HostConfig": {}, "Config": {"Image": "web:1", "Labels": {}}}
        self.client.images.get.return_value.attrs = {"Config": {}}

    def apply(self, built=True, passed=True, expected=None):
        with mock.patch.object(sourcefix, "build_image", return_value=(built, "out")), \
                mock.patch.object(sourcefix.preflight, "run_candidate",
                                  return_value={"passed": passed, "reason": "r"}), \
                mock.patch.object(sourcefix.preflight, "replace_container", return_value=(True, "replaced")) as swap:
            try:
                sourcefix.apply_fix(self.client, "web", self.folder, "Dockerfile",
                                    expected or sourcefix.fingerprint(TEXT), OLD, NEW)
            finally:
                self.swapped = swap.called

    def content(self):
        return sourcefix.read_file(self.folder, "Dockerfile")

    def test_a_good_build_keeps_the_fix_and_replaces_the_container(self):
        self.apply()
        self.assertIn('"sh"', self.content())
        self.assertTrue(self.swapped)
        self.assertEqual(os.listdir(self.folder), ["Dockerfile"])
        self.assertEqual(len(os.listdir(os.path.join(self.folder, "..", "backups"))), 1)

    def test_a_failed_build_or_test_puts_the_file_back(self):
        for options in ({"built": False}, {"passed": False}):
            with self.assertRaises(sourcefix.SourceError):
                self.apply(**options)
            self.assertEqual(self.content(), TEXT)
            self.assertFalse(self.swapped)

    def test_a_file_that_changed_is_not_touched(self):
        with self.assertRaises(sourcefix.SourceError):
            self.apply(expected="stale")
        self.assertEqual(os.listdir(self.folder), ["Dockerfile"])

    def test_only_source_files_can_be_read(self):
        with self.assertRaises(sourcefix.SourceError):
            sourcefix.read_file(self.folder, "../etc/passwd")


COMPOSE = "services:\n  web:\n    image: nginxx:1.25   # the web server\n    ports:\n      - '80:80'\n"


class PlanImageChangeTests(unittest.TestCase):

    def test_compose_image_line_is_replaced_and_the_comment_kept(self):
        changed, edits = sourcefix.plan_image_change(COMPOSE, False, "nginxx:1.25", "nginx:1.25")
        self.assertIn("    image: nginx:1.25   # the web server\n", changed)
        self.assertEqual(edits[0]["line"], 3)
        self.assertEqual(changed.count("\n"), COMPOSE.count("\n"))

    def test_quotes_are_kept(self):
        changed, _ = sourcefix.plan_image_change('services:\n  a:\n    image: "nginxx"\n', False, "nginxx", "nginx")
        self.assertIn('image: "nginx"', changed)

    def test_dockerfile_from_line_with_platform_and_stage(self):
        text = "FROM --platform=linux/amd64 nginxx:1.25 AS web\nCOPY . .\n"
        changed, _ = sourcefix.plan_image_change(text, True, "nginxx:1.25", "nginx:1.25")
        self.assertEqual(changed, "FROM --platform=linux/amd64 nginx:1.25 AS web\nCOPY . .\n")

    def test_the_same_image_written_another_way_still_matches(self):
        changed, _ = sourcefix.plan_image_change("FROM docker.io/library/nginxx\n", True, "nginxx:latest", "nginx")
        self.assertEqual(changed, "FROM nginx\n")

    def test_windows_line_endings_are_kept(self):
        changed, _ = sourcefix.plan_image_change("FROM nginxx\r\nRUN x\r\n", True, "nginxx", "nginx")
        self.assertEqual(changed, "FROM nginx\r\nRUN x\r\n")

    def test_two_lines_with_the_image_are_left_alone(self):
        text = "FROM nginxx AS a\nFROM nginxx\n"
        with self.assertRaises(sourcefix.SourceError):
            sourcefix.plan_image_change(text, True, "nginxx", "nginx")

    def test_a_line_number_picks_one_of_two_lines(self):
        text = "FROM nginxx AS a\nFROM nginxx\n"
        changed, edits = sourcefix.plan_image_change(text, True, "nginxx", "nginx", only_line=2)
        self.assertEqual(changed, "FROM nginxx AS a\nFROM nginx\n")
        self.assertEqual(edits[0]["line"], 2)

    def test_a_line_number_that_names_another_image_changes_nothing(self):
        with self.assertRaises(sourcefix.SourceError):
            sourcefix.plan_image_change("FROM alpine\nFROM nginxx\n", True, "nginxx", "nginx", only_line=1)

    def test_an_image_from_a_variable_is_left_alone(self):
        with self.assertRaises(sourcefix.SourceError):
            sourcefix.plan_image_change("ARG BASE=nginxx\nFROM ${BASE}\n", True, "nginxx", "nginx")

    def test_a_file_without_the_image_is_left_alone(self):
        with self.assertRaises(sourcefix.SourceError):
            sourcefix.plan_image_change("FROM alpine\n", True, "nginxx", "nginx")

    def test_a_file_that_already_has_the_new_image_says_so(self):
        with self.assertRaises(sourcefix.SourceError) as caught:
            sourcefix.plan_image_change("FROM nginx\n", True, "nginxx", "nginx")
        self.assertIn("already uses", str(caught.exception))


class ApplyImageFixTests(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.join(folder.name, "project")
        os.mkdir(self.folder)
        env = mock.patch.dict(os.environ, {"SENTINEL_DB": os.path.join(folder.name, "t.db")})
        env.start()
        self.addCleanup(env.stop)
        self.path = os.path.join(self.folder, "compose.yaml")
        sourcefix.write_file(self.path, COMPOSE)
        self.client = mock.Mock()
        self.labels = {}
        self.client.containers.get.side_effect = lambda name: mock.Mock(attrs={
            "Name": "/web", "Image": "sha256:a", "HostConfig": {}, "Config": {"Image": "nginxx:1.25", "Labels": self.labels}})

    def apply(self, passed=True, name="compose.yaml", expected=None):
        with mock.patch.object(sourcefix.preflight, "run_candidate",
                               return_value={"passed": passed, "reason": "r"}) as test, \
                mock.patch.object(sourcefix.preflight, "replace_container", return_value=(True, "replaced")) as swap:
            try:
                return sourcefix.apply_image_fix(
                    self.client, "web", "nginxx:1.25", "nginx:1.25", self.folder if name else "", name,
                    expected or sourcefix.fingerprint(COMPOSE))
            finally:
                self.tested, self.swapped = test.called, swap.called

    def content(self):
        return sourcefix.read_file(self.folder, "compose.yaml")

    def test_a_compose_project_gets_the_new_image_pulled_and_the_command_to_finish(self):
        message = self.apply()

        self.assertIn("image: nginx:1.25", self.content())
        self.client.images.pull.assert_called_once_with("nginx:1.25")
        self.assertIn("docker compose up -d", message)
        self.assertFalse(self.swapped)
        self.assertEqual(len(os.listdir(os.path.join(self.folder, "..", "backups"))), 1)

    def test_a_pull_failure_changes_nothing(self):
        self.client.images.pull.side_effect = RuntimeError("down")

        with self.assertRaises(sourcefix.SourceError):
            self.apply()
        self.assertEqual(self.content(), COMPOSE)
        self.assertFalse(os.path.exists(os.path.join(self.folder, "..", "backups")))

    def test_a_file_that_changed_is_not_touched(self):
        with self.assertRaises(sourcefix.SourceError):
            self.apply(expected="stale")
        self.assertEqual(self.content(), COMPOSE)
        self.client.images.pull.assert_not_called()

    def test_a_plain_container_is_tested_and_replaced(self):
        message = self.apply(name="")

        self.assertTrue(self.tested and self.swapped)
        self.assertIn("replaced", message)
        self.assertEqual(self.content(), COMPOSE)

    def test_a_failed_test_puts_the_file_back_and_keeps_the_container(self):
        # a Dockerfile is not compose-managed, so the test runs
        sourcefix.write_file(os.path.join(self.folder, "Dockerfile"), "FROM nginxx:1.25\n")
        with mock.patch.object(sourcefix.preflight, "run_candidate", return_value={"passed": False, "reason": "r"}), \
                mock.patch.object(sourcefix.preflight, "replace_container") as swap:
            with self.assertRaises(sourcefix.SourceError):
                sourcefix.apply_image_fix(self.client, "web", "nginxx:1.25", "nginx:1.25", self.folder, "Dockerfile",
                                          sourcefix.fingerprint("FROM nginxx:1.25\n"))
        self.assertEqual(sourcefix.read_file(self.folder, "Dockerfile"), "FROM nginxx:1.25\n")
        swap.assert_not_called()

    def test_a_compose_container_without_a_file_gets_instructions_only(self):
        self.labels["com.docker.compose.project"] = "p"
        message = self.apply(name="")

        self.assertIn("Change the image to nginx:1.25", message)
        self.assertFalse(self.swapped)


class ResolveSourceTests(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = os.path.join(folder.name, "project")
        os.makedirs(os.path.join(self.root, "api"))
        sourcefix.write_file(os.path.join(self.root, "api", "Dockerfile"), "FROM x\n")
        sourcefix.write_file(os.path.join(self.root, "api", "notes.txt"), "x")
        sourcefix.write_file(os.path.join(self.root, "Dockerfile.dev"), "FROM x\n")
        os.symlink("/etc", os.path.join(self.root, "linkdir"))

    def refused(self, name):
        with self.assertRaises(sourcefix.SourceError):
            sourcefix.resolve_source(self.root, name)

    def test_a_dockerfile_in_the_project_is_allowed(self):
        for name in ("api/Dockerfile", "Dockerfile.dev"):
            self.assertTrue(sourcefix.resolve_source(self.root, name).endswith(name))

    def test_anything_else_is_refused(self):
        for name in ("../Dockerfile", "/etc/passwd", "linkdir/Dockerfile", "api/../../x/Dockerfile", "api/notes.txt",
                     "api/missing/Dockerfile", "api\\..\\..\\Dockerfile"):
            self.refused(name)

    def test_a_linked_file_is_refused(self):
        os.symlink(os.path.join(self.root, "api", "Dockerfile"), os.path.join(self.root, "api", "Dockerfile.link"))
        self.refused("api/Dockerfile.link")

    def test_dockerfile_names(self):
        for name in ("Dockerfile", "api/Dockerfile.dev", "app.dockerfile", "x/dockerfile"):
            self.assertTrue(sourcefix.is_dockerfile(name), name)
        for name in ("compose.yaml", "api/notes.txt", "Makefile"):
            self.assertFalse(sourcefix.is_dockerfile(name), name)


class CorrectionStoreTests(unittest.TestCase):

    def test_the_chosen_folder_survives_a_newer_correction(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict(os.environ, {"SENTINEL_DB": os.path.join(folder, "t.db")}):
            store.save_correction("web", "web:1", OLD, NEW, "why")
            store.update_correction("web", folder="/src", applied=1)
            store.save_correction("web", "web:2", OLD, NEW, "again")
            rows = store.load_corrections()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["folder"], rows[0]["applied"], rows[0]["new_command"]), ("/src", False, NEW))


if __name__ == "__main__":
    unittest.main()
