import isolate  # noqa: F401  (must come first: temporary database)
"""
Tests for the Dockerfile checker (dockerlint). Only text and a temporary folder are used, no Docker.
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sentinel.recovery import dockerlint  # noqa: E402


class FolderTestCase(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.realpath(folder.name)

    def make(self, name, text="x\n", binary=False):
        path = os.path.join(self.folder, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb" if binary else "w", newline="" if not binary else None) as file:
            file.write(text)

    def lint(self, text, name="Dockerfile"):
        return dockerlint.lint(text, self.folder, name)

    def rules(self, text):
        return [issue["rule"] for issue in self.lint(text)]


class ParseTests(unittest.TestCase):

    def test_continuation_lines_comments_and_heredocs_are_one_instruction(self):
        text = "FROM a\nRUN one \\\n  # a comment\n  && two\n\nRUN <<EOF\necho hi\nEOF\nCMD x\n"
        found = dockerlint.parse(text)["instructions"]
        self.assertEqual([item["keyword"] for item in found], ["FROM", "RUN", "RUN", "CMD"])
        self.assertEqual((found[1]["start"], found[1]["end"]), (1, 3))
        self.assertIn("&& two", found[1]["args"])
        self.assertTrue(found[2]["heredoc"])
        self.assertEqual(found[3]["start"], 8)

    def test_the_escape_directive_changes_the_continuation_character(self):
        found = dockerlint.parse("# escape=`\nFROM a\nRUN one `\n two\n")["instructions"]
        self.assertEqual(found[1]["end"], 3)

    def test_lower_case_keywords_are_understood(self):
        self.assertEqual(dockerlint.parse("from a\nrun b\n")["instructions"][1]["keyword"], "RUN")


class SyntaxTests(FolderTestCase):

    def test_a_good_dockerfile_has_no_issues(self):
        self.make("app.py")
        self.assertEqual(self.lint("FROM python:3.13\nWORKDIR /app\nCOPY . .\nCMD [\"python\", \"app.py\"]\n"), [])

    def test_a_keyword_typo_gets_a_certain_fix_and_a_weak_match_a_suggested_one(self):
        strong = self.lint("FORM a\n")[0]
        self.assertEqual((strong["rule"], strong["fix"]["tier"]), ("unknown-instruction", "certain"))
        self.assertEqual(strong["fix"]["edits"], [{"line": 1, "col": 0, "old": "FORM", "new": "FROM"}])
        self.assertEqual(self.lint("FROM a\nRUM x\n")[0]["fix"]["tier"], "suggested")

    def test_nonsense_has_no_fix_and_a_forgotten_run_is_suggested(self):
        self.assertIsNone(self.lint("FROM a\nzzzzzz x\n")[0]["fix"])
        fix = self.lint("FROM a\npip install flask\n")[0]["fix"]
        self.assertEqual(fix["edits"][0]["new"], "RUN ")

    def test_from_must_come_first_and_only_arg_may_be_before_it(self):
        self.assertEqual(self.rules("RUN x\nFROM a\n"), ["no-from"])
        self.assertEqual(self.rules("ARG V=1\nFROM a\n"), [])

    def test_missing_arguments_duplicate_stages_and_bad_ports(self):
        self.assertEqual(self.rules("FROM a AS x\nRUN\n"), ["missing-argument"])
        self.assertEqual(self.rules("FROM a AS x\nFROM b AS X\n"), ["duplicate-stage"])
        self.assertEqual(self.rules("FROM a\nEXPOSE 80 99999 http\n"), ["bad-port", "bad-port"])
        self.assertEqual(self.rules("FROM a\nEXPOSE 80/tcp 8000-8010 $PORT\n"), [])

    def test_a_second_cmd_in_the_same_stage_warns_on_the_first(self):
        found = self.lint("FROM a\nCMD x\nCMD y\n")
        self.assertEqual((found[0]["rule"], found[0]["line"], found[0]["severity"]), ("repeated-cmd", 2, "warning"))
        self.assertEqual(self.rules("FROM a\nCMD x\nFROM b\nCMD y\n"), [])

    def test_an_empty_file_is_an_error(self):
        self.assertEqual(self.rules("# nothing\n"), ["empty"])


class JsonTests(FolderTestCase):

    def test_single_quotes_and_a_last_comma_are_fixed(self):
        for line in ("CMD ['a', 'b']", 'CMD ["a", "b",]'):
            found = self.lint("FROM a\n" + line + "\n")
            self.assertEqual(found[0]["rule"], "invalid-json")
            edit = found[0]["fix"]["edits"][0]
            self.assertEqual(edit["new"], '["a", "b"]')

    def test_a_shell_test_in_run_is_not_json(self):
        self.assertEqual(self.rules("FROM a\nRUN [ -f /x ] || exit 1\nCMD [ -f x ]\n"), [])

    def test_unfixable_json_is_reported_without_a_fix(self):
        found = self.lint('FROM a\nCMD ["a" "b"]\n')
        self.assertEqual((found[0]["rule"], found[0]["fix"]), ("invalid-json", None))


class AptTests(FolderTestCase):

    def test_install_needs_y_and_an_update(self):
        found = self.lint("FROM debian\nRUN apt-get install curl\n")
        self.assertEqual([issue["rule"] for issue in found], ["apt-no-yes", "apt-no-update"])
        self.assertEqual(found[0]["fix"]["tier"], "certain")
        self.assertEqual(found[0]["fix"]["edits"][0]["new"], " -y")
        self.assertEqual(found[1]["fix"]["edits"][0]["new"], "apt-get update && ")

    def test_a_correct_line_and_the_y_option_variants_are_accepted(self):
        for line in ("apt-get update && apt-get install -y curl", "apt-get update && apt-get -y install curl",
                     "apt-get update && apt-get install -yq curl", "apt-get update && apt-get install --yes curl",
                     "apt-get update && apt-get install -qq curl"):
            self.assertEqual(self.rules("FROM debian\nRUN " + line + "\n"), [], line)

    def test_an_update_in_an_earlier_run_of_the_stage_is_enough(self):
        self.assertEqual(self.rules("FROM debian\nRUN apt-get update\nRUN apt-get install -y curl\n"), [])
        self.assertEqual(self.rules("FROM debian\nRUN apt-get update\nFROM debian\nRUN apt-get install -y x\n"), ["apt-no-update"])

    def test_a_continued_line_gets_an_edit_on_the_right_line(self):
        found = self.lint("FROM debian\nRUN apt-get update && \\\n    apt-get install curl\n")
        self.assertEqual(found[0]["fix"]["edits"][0]["line"], 3)


class CopyTests(FolderTestCase):

    def test_a_missing_file_with_a_close_name_gets_a_suggested_fix(self):
        self.make("requirements.txt")
        found = self.lint("FROM a\nCOPY requirments.txt .\n")[0]
        self.assertEqual((found["rule"], found["fix"]["tier"]), ("copy-missing", "suggested"))
        self.assertEqual(found["fix"]["edits"][0]["new"], "requirements.txt")

    def test_a_missing_file_without_a_close_name_has_no_fix(self):
        found = self.lint("FROM a\nCOPY nothing.txt .\n")[0]
        self.assertEqual((found["rule"], found["fix"]), ("copy-missing", None))

    def test_different_capital_letters_are_a_certain_fix(self):
        self.make("app.py")
        found = self.lint("FROM a\nCOPY App.py .\n")[0]
        self.assertEqual((found["rule"], found["fix"]["tier"], found["fix"]["edits"][0]["new"]),
                         ("copy-case", "certain", "app.py"))

    def test_a_path_in_a_sub_folder_and_a_dot_slash_start_are_kept(self):
        self.make("src/util.py")
        found = self.lint("FROM a\nCOPY ./src/utl.py /app/\n")[0]
        self.assertEqual(found["fix"]["edits"][0]["new"], "./src/util.py")

    def test_wildcards_match_or_do_not(self):
        self.make("package.json")
        self.assertEqual(self.rules("FROM a\nCOPY package*.json ./\n"), [])
        self.assertEqual(self.rules("FROM a\nCOPY pack*.xml ./\n"), ["copy-missing"])

    def test_dockerignore_excludes_a_file(self):
        self.make("secret.txt")
        self.make(".dockerignore", "# c\n*.txt\n!keep.txt\n")
        self.make("keep.txt")
        self.assertEqual(self.rules("FROM a\nCOPY secret.txt .\n"), ["copy-ignored"])
        self.assertEqual(self.rules("FROM a\nCOPY keep.txt .\n"), [])

    def test_a_source_outside_the_folder(self):
        self.assertEqual(self.rules("FROM a\nCOPY ../x.txt .\n"), ["copy-outside"])

    def test_several_files_need_a_destination_that_ends_with_a_slash(self):
        self.make("a.txt")
        self.make("b.txt")
        found = self.lint("FROM a\nCOPY a.txt b.txt /app\n")[0]
        self.assertEqual((found["rule"], found["fix"]["edits"][0]["new"]), ("copy-destination", "/app/"))
        self.assertEqual(self.rules("FROM a\nCOPY a.txt b.txt /app/\nCOPY a.txt b.txt .\n"), [])

    def test_a_typo_in_a_stage_name_is_suggested(self):
        self.make("x")
        found = self.lint("FROM a AS builder\nFROM b\nCOPY --from=buidler /x /x\n")[0]
        self.assertEqual((found["rule"], found["fix"]["edits"][0]["new"]), ("unknown-stage", "builder"))
        self.assertEqual(self.rules("FROM a AS builder\nFROM b\nCOPY --from=0 /x /x\nCOPY --from=nginx /x /y\n"), [])

    def test_variables_and_urls_are_not_judged(self):
        self.assertEqual(self.rules("FROM a\nARG D=x\nCOPY ${D}/f .\nADD https://example.com/f.tgz /x\n"), [])


class StartFileTests(FolderTestCase):

    def test_a_script_that_is_never_copied_gets_a_copy_line(self):
        self.make("app.py")
        found = self.lint('FROM python:3.13\nWORKDIR /app\nCMD ["python", "app.py"]\n')[0]
        self.assertEqual((found["rule"], found["severity"], found["fix"]["tier"]), ("start-not-copied", "error", "suggested"))
        self.assertEqual(found["fix"]["edits"], [{"line": 3, "insert": "COPY app.py /app/app.py"}])

    def test_a_copy_of_the_folder_or_the_file_covers_it(self):
        self.make("app.py")
        self.make("src/main.py")
        for copy in ("COPY . .", "COPY app.py .", "COPY app.py /app/app.py", "COPY app.py ./"):
            self.assertEqual(self.rules("FROM python\nWORKDIR /app\n" + copy + "\nCMD python app.py\n"), [], copy)
        self.assertEqual(self.rules("FROM python\nWORKDIR /app\nCOPY src ./src\nCMD python src/main.py\n"), [])
        self.assertEqual(self.rules("FROM python\nWORKDIR /app\nCOPY src/ .\nCMD python main.py\n"), [])

    def test_a_copy_to_another_folder_does_not_cover_it(self):
        self.make("app.py")
        self.assertEqual(self.rules("FROM python\nWORKDIR /app\nCOPY app.py /srv/\nCMD python app.py\n"), ["start-not-copied"])

    def test_a_typo_in_the_script_name_is_suggested(self):
        self.make("app.py")
        found = self.lint('FROM python\nCOPY . .\nCMD ["python", "ap.py"]\n')[0]
        self.assertEqual((found["rule"], found["fix"]["edits"][0]["new"]), ("start-missing", "app.py"))

    def test_a_script_that_exists_nowhere_has_no_fix(self):
        found = self.lint("FROM python\nCMD python nothing.py\n")[0]
        self.assertEqual((found["rule"], found["fix"]), ("start-missing", None))

    def test_a_dockerignored_script_is_explained(self):
        self.make("app.py")
        self.make(".dockerignore", "app.py\n")
        self.assertEqual(self.rules("FROM python\nCMD python app.py\n"), ["start-ignored"])

    def test_cases_that_cannot_be_judged_are_left_alone(self):
        self.make("app.py")
        for text in ("FROM python\nCOPY --from=x /a /b\nCMD python app.py\n",
                     "FROM python\nRUN git clone x && cp x/app.py .\nCMD python app.py\n",
                     "FROM python\nCMD python -m flask run\n", "FROM python\nCMD python $FILE.py\n",
                     "FROM python\nCMD flask run\n", 'FROM python\nCMD ["sh", "-c", "python app.py"]\n'):
            self.assertEqual(self.rules(text), [], text)

    def test_a_private_base_image_only_warns(self):
        self.make("app.py")
        found = self.lint("FROM myorg/base:1\nCMD python app.py\n")[0]
        self.assertEqual(found["severity"], "warning")

    def test_a_later_stage_built_on_an_earlier_one_keeps_its_files(self):
        self.make("app.py")
        self.assertEqual(self.rules("FROM python AS base\nCOPY app.py /\nFROM base\nCMD python /app.py\n"), [])

    def test_a_script_with_windows_line_endings_warns(self):
        self.make("run.sh", "#!/bin/sh\r\necho hi\r\n", binary=False)
        found = self.lint('FROM alpine\nWORKDIR /app\nCOPY run.sh .\nENTRYPOINT ["./run.sh"]\n')
        self.assertEqual([issue["rule"] for issue in found], ["script-crlf"])


class IgnoreTests(unittest.TestCase):

    def test_patterns(self):
        rules = dockerlint.compile_ignore("node_modules\n**/*.log\n/build/\n!build/keep\ndata/?.csv\n# x\n")
        for path, expected in (("node_modules/a/b.js", True), ("src/a/x.log", True), ("x.log", True),
                               ("build/o.bin", True), ("build/keep", False), ("data/a.csv", True),
                               ("data/ab.csv", False), ("src/app.py", False)):
            self.assertEqual(dockerlint.is_ignored(path, rules), expected, path)


if __name__ == "__main__":
    unittest.main()
