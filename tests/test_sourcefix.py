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
