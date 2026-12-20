import isolate  # noqa: F401  (must come first: temporary database)
"""
Tests for turning the Dockerfile issues into one proposed file, the side-by-side view and `sentinel test`.
Docker and Docker Hub are faked.
"""

import io
import os
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sentinel import cli  # noqa: E402
from sentinel.recovery import dockerfix, dockerlint, sourcecheck, sourcefix  # noqa: E402

MESSY = ("FORM python:3.13-alpine\nWORKDI /app\nCOPPY requirments.txt .\nRUN apt-get install curl\n"
         "COPY App.py .\nCMD ['python', 'app.py']\n")
FIXED = ("FROM python:3.13-alpine\nWORKDIR /app\nCOPY requirements.txt .\nRUN apt-get update && apt-get install -y curl\n"
         "COPY app.py .\nCMD [\"python\", \"app.py\"]\n")


class ProjectTestCase(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.join(os.path.realpath(folder.name), "project")
        os.mkdir(self.folder)
        env = mock.patch.dict(os.environ, {"SENTINEL_DB": os.path.join(folder.name, "t.db")})
        env.start()
        self.addCleanup(env.stop)
        for name in ("app.py", "requirements.txt"):
            self.write(name, "x\n")

    def write(self, name, text):
        sourcefix.write_file(os.path.join(self.folder, name), text)

    def relint(self, name="Dockerfile"):
        return lambda text: dockerlint.lint(text, self.folder, name)


class PlanTests(ProjectTestCase):

    def test_every_fix_lands_in_one_proposed_file_in_several_passes(self):
        issues = dockerlint.lint(MESSY, self.folder)
        result = dockerfix.plan(MESSY, issues, self.relint())

        self.assertEqual(result["text"], FIXED)
        self.assertEqual(result["remaining"], [])
        self.assertGreater(len(result["applied"]), len(issues))  # the typos hid two more mistakes

    def test_the_proposed_file_is_clean_so_a_second_run_changes_nothing(self):
        result = dockerfix.plan(MESSY, dockerlint.lint(MESSY, self.folder), self.relint())
        again = dockerfix.plan(result["text"], dockerlint.lint(result["text"], self.folder), self.relint())

        self.assertEqual((again["text"], again["applied"]), (result["text"], []))

    def test_windows_line_endings_and_a_missing_last_newline_are_kept(self):
        text = MESSY.replace("\n", "\r\n").rstrip("\r\n")
        result = dockerfix.plan(text, dockerlint.lint(text, self.folder), self.relint())

        self.assertEqual(result["text"], FIXED.replace("\n", "\r\n").rstrip("\r\n"))

    def test_lines_without_a_problem_are_not_touched(self):
        text = "# my app\n\nFROM   python:3.13  \nENV A=1\nCMD x\nFORM b\n"
        result = dockerfix.plan(text, dockerlint.lint(text, self.folder), self.relint())

        self.assertEqual(result["text"], text.replace("FORM", "FROM"))

    def test_an_insert_goes_before_the_start_command_and_shifts_nothing_else(self):
        text = "FROM python\nWORKDIR /app\nCMD python app.py\nEXPOSE 80\n"
        result = dockerfix.plan(text, dockerlint.lint(text, self.folder), self.relint())

        self.assertEqual(result["text"], "FROM python\nWORKDIR /app\nCOPY app.py /app/app.py\nCMD python app.py\nEXPOSE 80\n")

    def test_a_fix_whose_text_is_not_there_any_more_is_skipped(self):
        issue = {"fix": {"tier": "certain", "note": "n", "edits": [{"line": 1, "col": 0, "old": "ZZZ", "new": "FROM"}]}}
        text, done = dockerfix.apply_fixes("FROM a\n", [issue])

        self.assertEqual((text, done), ("FROM a\n", []))

    def test_two_fixes_on_the_same_words_do_not_both_apply(self):
        edit = {"line": 1, "col": 0, "old": "FORM", "new": "FROM"}
        first = {"fix": {"tier": "certain", "note": "a", "edits": [dict(edit)]}}
        second = {"fix": {"tier": "suggested", "note": "b", "edits": [dict(edit, new="RUN")]}}
        text, done = dockerfix.apply_fixes("FORM a\n", [first, second])

        self.assertEqual((text, done), ("FROM a\n", [first]))

    def test_a_fix_with_one_bad_edit_applies_none_of_its_edits(self):
        good = {"line": 1, "col": 0, "old": "FORM", "new": "FROM"}
        bad = {"line": 2, "col": 0, "old": "nope", "new": "x"}
        text, done = dockerfix.apply_fixes("FORM a\nRUN b\n", [{"fix": {"tier": "certain", "note": "", "edits": [good, bad]}}])

        self.assertEqual((text, done), ("FORM a\nRUN b\n", []))

    def test_problems_without_a_fix_remain(self):
        text = "FROM a\nCOPY nothing.txt .\n"
        result = dockerfix.plan(text, dockerlint.lint(text, self.folder), self.relint())

        self.assertEqual(result["text"], text)
        self.assertEqual([issue["rule"] for issue in result["remaining"]], ["copy-missing"])


class SideBySideTests(unittest.TestCase):

    def test_only_changed_lines_and_one_line_around_them_are_shown(self):
        old = "\n".join("line" + str(number) for number in range(1, 11)) + "\n"
        rows = dockerfix.side_by_side(old, old.replace("line5", "LINE5"), 80)

        text = "\n".join(rows)
        self.assertIn("Your Dockerfile", text)
        self.assertIn("!   5 line5", text)
        self.assertIn("5 LINE5", text)
        self.assertIn("line4", text)
        self.assertIn("line6", text)
        self.assertNotIn("line2", text)
        self.assertIn("...", text)

    def test_added_and_removed_lines_have_an_empty_side(self):
        rows = dockerfix.side_by_side("a\nb\n", "a\nnew\nb\n", 80)
        self.assertTrue(any(row.startswith("!") and row.rstrip().endswith("2 new") for row in rows))

    def test_long_lines_are_cut_and_colors_are_optional(self):
        rows = dockerfix.side_by_side("x" * 300 + "\n", "y" * 300 + "\n", 60, color=True)
        self.assertTrue(all(len(row) < 200 for row in rows))
        self.assertIn("\033[31m", "\n".join(rows))
        self.assertNotIn("\033[", "\n".join(dockerfix.side_by_side("a\n", "b\n", 60)))


class ApplyTests(ProjectTestCase):

    def test_the_file_is_written_with_a_backup(self):
        self.write("Dockerfile", MESSY)
        backup = dockerfix.apply_to_file(self.folder, "Dockerfile", sourcefix.fingerprint(MESSY), FIXED)

        self.assertEqual(sourcefix.read_file(self.folder, "Dockerfile"), FIXED)
        with open(backup, encoding="utf-8") as file:
            self.assertEqual(file.read(), MESSY)

    def test_a_file_that_changed_since_it_was_read_is_not_overwritten(self):
        self.write("Dockerfile", MESSY)
        stale = sourcefix.fingerprint("something else")

        with self.assertRaises(sourcefix.SourceError):
            dockerfix.apply_to_file(self.folder, "Dockerfile", stale, FIXED)
        self.assertEqual(sourcefix.read_file(self.folder, "Dockerfile"), MESSY)

    def test_an_empty_proposal_is_refused(self):
        self.write("Dockerfile", MESSY)
        with self.assertRaises(sourcefix.SourceError):
            dockerfix.apply_to_file(self.folder, "Dockerfile", sourcefix.fingerprint(MESSY), "  \n")

    def test_dockerfiles_are_found_at_the_top_of_the_folder(self):
        for name in ("Dockerfile", "Dockerfile.dev", "web.dockerfile", "notes.txt"):
            self.write(name, "FROM a\n")
        self.assertEqual(dockerfix.find_dockerfiles(self.folder), ["Dockerfile", "Dockerfile.dev", "web.dockerfile"])
        self.assertEqual(dockerfix.find_dockerfiles(self.folder, "x/Dockerfile"), ["x/Dockerfile"])


class ImageIssueTests(ProjectTestCase):

    def check(self, results, text="FROM pyhon:3.13-alpine\nRUN x\n"):
        self.write("Dockerfile", text)
        with mock.patch.object(sourcecheck, "check_images", return_value=results):
            return dockerfix.image_issues(object(), self.folder, "Dockerfile", True)

    def result(self, status, candidates=()):
        return [{"image": "pyhon:3.13-alpine", "status": status, "search": "", "candidates": list(candidates),
                 "where": [{"file": "Dockerfile", "line": 1, "hash": "", "kind": "from", "editable": True}]}]

    def test_a_missing_image_gets_the_nearest_tested_image_as_a_fix(self):
        candidates = [{"image": "pytho:3.13-alpine", "test": {"passed": False}},
                      {"image": "python:3.13-alpine", "test": {"passed": True}}]
        found = self.check(self.result("missing", candidates))

        self.assertEqual(found[0]["rule"], "image-missing")
        self.assertEqual(found[0]["fix"]["edits"], [{"line": 1, "col": 5, "old": "pyhon:3.13-alpine", "new": "python:3.13-alpine"}])
        text, _ = dockerfix.apply_fixes("FROM pyhon:3.13-alpine\nRUN x\n", found)
        self.assertEqual(text, "FROM python:3.13-alpine\nRUN x\n")

    def test_without_a_close_image_there_is_no_fix_and_an_unreachable_registry_only_warns(self):
        self.assertIsNone(self.check(self.result("missing"))[0]["fix"])
        found = self.check(self.result("unknown"))
        self.assertEqual((found[0]["rule"], found[0]["severity"]), ("image-unchecked", "warning"))
        self.assertEqual(self.check(self.result("ok")), [])


class RunTestCommandTests(ProjectTestCase):

    def arguments(self, **options):
        values = {"folder": self.folder, "file": None, "no_images": True, "no_test": True, "yes": False}
        values.update(options)
        return Namespace(**values)

    def run_command(self, arguments, tty=False, answer="n"):
        output = io.StringIO()
        with redirect_stdout(output), mock.patch("sys.stdin.isatty", return_value=tty), \
                mock.patch("builtins.input", return_value=answer), self.assertRaises(SystemExit) as caught:
            cli.run_test(arguments)
        return caught.exception.code, output.getvalue()

    def test_a_clean_file_exits_with_zero(self):
        self.write("Dockerfile", FIXED)
        code, output = self.run_command(self.arguments())
        self.assertEqual(code, 0)
        self.assertIn("no problems found", output)

    def test_without_a_terminal_nothing_is_written_unless_yes_is_given(self):
        self.write("Dockerfile", MESSY)
        code, output = self.run_command(self.arguments())
        self.assertEqual(code, 1)
        self.assertIn("Proposed Dockerfile", output)
        self.assertIn("Not applied", output)
        self.assertEqual(sourcefix.read_file(self.folder, "Dockerfile"), MESSY)

    def test_yes_applies_every_fix_and_the_exit_code_is_zero(self):
        self.write("Dockerfile", MESSY)
        code, output = self.run_command(self.arguments(yes=True))
        self.assertEqual(code, 0)
        self.assertIn("Applied. Backup:", output)
        self.assertEqual(sourcefix.read_file(self.folder, "Dockerfile"), FIXED)

    def test_in_a_terminal_the_owner_is_asked_and_no_changes_nothing(self):
        self.write("Dockerfile", MESSY)
        code, output = self.run_command(self.arguments(), tty=True, answer="n")
        self.assertEqual(code, 1)
        self.assertIn("Nothing was changed.", output)
        self.assertEqual(sourcefix.read_file(self.folder, "Dockerfile"), MESSY)

        code, _ = self.run_command(self.arguments(), tty=True, answer="y")
        self.assertEqual((code, sourcefix.read_file(self.folder, "Dockerfile")), (0, FIXED))

    def test_errors_without_a_fix_keep_the_exit_code_at_one(self):
        self.write("Dockerfile", "FROM a\nCOPY nothing.txt .\nFORM b\n")
        code, output = self.run_command(self.arguments(yes=True))
        self.assertEqual(code, 1)
        self.assertIn("1 problem(s) would remain", output)
        self.assertEqual(sourcefix.read_file(self.folder, "Dockerfile"), "FROM a\nCOPY nothing.txt .\nFROM b\n")

    def test_a_folder_without_a_dockerfile_or_a_missing_folder_exits_with_two(self):
        self.assertEqual(self.run_command(self.arguments())[0], 2)
        self.assertEqual(self.run_command(self.arguments(folder=self.folder + "-nope"))[0], 2)

    def test_the_file_option_checks_that_file_only(self):
        self.write("Dockerfile", "FORM a\n")
        self.write("Dockerfile.dev", FIXED)
        code, output = self.run_command(self.arguments(file="Dockerfile.dev"))
        self.assertEqual(code, 0)
        self.assertNotIn("FORM", output)

    def test_without_docker_the_image_check_is_skipped_with_a_note(self):
        self.write("Dockerfile", FIXED)
        with mock.patch.object(cli, "connect_quietly", return_value=None):
            code, output = self.run_command(self.arguments(no_images=False))
        self.assertEqual(code, 0)
        self.assertIn("Docker is not running", output)


if __name__ == "__main__":
    unittest.main()
