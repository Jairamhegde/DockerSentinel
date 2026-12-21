import unittest

from sentinel.recovery import healthfix
from sentinel.recovery.sourcefix import SourceError

DOCKERFILE = 'FROM alpine\nHEALTHCHECK --interval=5s --retries=2 CMD exit 1\nCMD ["sleep", "3600"]\n'


class HealthFixTest(unittest.TestCase):
    def test_new_command_keeps_the_options(self):
        text, edit = healthfix.plan_change(DOCKERFILE, "true")
        self.assertEqual(edit["after"], "HEALTHCHECK --interval=5s --retries=2 CMD true")
        self.assertEqual(text, DOCKERFILE.replace("exit 1", "true"))

    def test_turn_off(self):
        self.assertEqual(healthfix.plan_change(DOCKERFILE, "")[1]["after"], "HEALTHCHECK NONE")

    def test_refuses_what_is_not_safe(self):
        for text, command in (("FROM alpine\n", "true"), (DOCKERFILE, "a\nRUN b"), (DOCKERFILE, "exit 1"),
                              ("FROM a\nHEALTHCHECK CMD x \\\n  y\n", "true")):
            with self.assertRaises(SourceError):
                healthfix.plan_change(text, command)

    def test_suggestion_from_exposed_port(self):
        self.assertEqual(healthfix.suggest_command({"80/tcp": {}}), "nc -z 127.0.0.1 80 || exit 1")
        self.assertEqual(healthfix.suggest_command(None), "")


if __name__ == "__main__":
    unittest.main()
