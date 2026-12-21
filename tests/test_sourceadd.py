import os
import tempfile
import unittest
from unittest import mock

from sentinel.diagnosis import rules
from sentinel.recovery import sourceadd
from sentinel.recovery.sourcefix import SourceError, fingerprint

DOCKERFILE = 'FROM alpine\nWORKDIR /app\nCOPY app.sh .\nCMD ["sh", "app.sh"]\n'


class SourceAddTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.path = os.path.join(self.folder, "Dockerfile")
        for name, text in (("Dockerfile", DOCKERFILE), ("config.txt", "x")):
            with open(os.path.join(self.folder, name), "w") as file:
                file.write(text)

    def read(self):
        with open(self.path) as file:
            return file.read()

    def test_env_goes_before_cmd_and_is_escaped(self):
        text, edit = sourceadd.plan_env(DOCKERFILE, "DATABASE_URL", 'a"$b')
        self.assertEqual(edit["after"], 'ENV DATABASE_URL="a\\"\\$b"')
        self.assertLess(text.index("ENV "), text.index("CMD "))

    def test_env_replaces_an_earlier_line(self):
        text, _ = sourceadd.plan_env("FROM a\nENV URL=\nCMD x\n", "URL", "new")
        self.assertEqual(text, 'FROM a\nENV URL="new"\nCMD x\n')

    def test_copy_of_the_missing_file(self):
        text, edit = sourceadd.plan_copy(DOCKERFILE, self.folder, "config.txt")
        self.assertEqual(edit["after"], "COPY config.txt ./config.txt")
        self.assertEqual(text.splitlines()[3], edit["after"])

    def test_copy_refuses_what_is_not_there_or_unsafe(self):
        for missing in ("other.txt", "../secret.txt", "a b.txt", ""):
            with self.assertRaises(SourceError):
                sourceadd.plan_copy(DOCKERFILE, self.folder, missing)

    def test_missing_file_is_read_from_the_log(self):
        for log in ("Error: config.txt not found", "sh: can't open 'config.txt': No such file or directory",
                    "FileNotFoundError: [Errno 2] No such file or directory: 'config.txt'"):
            self.assertEqual(rules.find_missing_file(log), "config.txt", log)
        self.assertEqual(rules.find_missing_file("sh: python: not found"), "")

    def apply(self, build_ok):
        client = mock.MagicMock()
        client.containers.get.return_value.attrs = {"Config": {"Image": "demo", "Labels": {}}, "Image": "sha256:a"}
        change = lambda text: sourceadd.plan_env(text, "TOKEN", "s3cret")[0]
        with mock.patch.object(sourceadd.sourcefix, "build_image", return_value=(build_ok, "ENV TOKEN=s3cret")), \
                mock.patch.object(sourceadd.sourcefix, "backup_file", return_value="/b"), \
                mock.patch.object(sourceadd.preflight, "candidate_settings", return_value={}), \
                mock.patch.object(sourceadd.preflight, "run_candidate", return_value={"passed": True}), \
                mock.patch.object(sourceadd.preflight, "replace_container", return_value=(True, "replaced.")):
            return sourceadd.apply(client, "demo", self.folder, change, fingerprint(DOCKERFILE), secret="s3cret")

    def test_apply_changes_the_real_file(self):
        self.apply(True)
        self.assertIn('ENV TOKEN="s3cret"', self.read())

    def test_a_failed_build_puts_the_file_back_and_hides_the_value(self):
        with self.assertRaises(SourceError) as raised:
            self.apply(False)
        self.assertNotIn("s3cret", str(raised.exception))
        self.assertEqual(self.read(), DOCKERFILE)


if __name__ == "__main__":
    unittest.main()
