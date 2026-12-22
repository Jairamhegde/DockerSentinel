import unittest

from sentinel.diagnosis import changes, dockerview, rules
from sentinel.recovery import engine, preflight


class ReviewFixTests(unittest.TestCase):
    def test_env_removed_from_the_image_still_rolls_back(self):
        good = {"env.URL": changes.hash_env(["URL=x"])["URL"], "_image_env": changes.hash_env(["URL=x"])}
        diffs = changes.mark_image_env([{"kind": "removed", "key": "env.URL", "old": "a", "new": None},
                                        {"kind": "changed", "key": "image.id", "old": "a", "new": "b"}],
                                       good, {"_image_env": {}})
        evidence = {"logs": "environment variable URL is not set", "error": "", "oom_killed": False,
                    "exit_code": 1, "restart_count": 0}
        box = {"memory": 0, "restart_policy": "no", "image_id": "new"}
        self.assertEqual(engine.decide("crashed", evidence, diffs, box, "old", [], match=100)["action"], "rollback")

    def test_env_given_to_docker_run_stays_a_user_setting(self):
        good = {"env.URL": "hash:1", "_image_env": {}}
        diffs = changes.mark_image_env([{"kind": "removed", "key": "env.URL"}], good, {"_image_env": {}})
        self.assertTrue(engine.is_setting_change(diffs[0]))

    def test_entrypoint_only_apps_leave_out_the_base(self):
        self.assertEqual(changes.base_end(["ADD", "CMD", "ENTRYPOINT"]), 1)

    def test_hosts_and_modules_are_not_missing_files(self):
        for log in ("getaddrinfo: api.example.com not found", "api.example.com not found",
                    "module app.py not found"):
            self.assertEqual(rules.find_missing_file(log), "", log)
        self.assertEqual(rules.find_missing_file("Error: config.txt not found"), "config.txt")

    def test_continued_env_lines_are_hidden(self):
        shown = dockerview.mask_file("ENV A=1 \\\n    DB_PASS=hunter2 \\\n    C=hunter3\nRUN echo ok")
        self.assertNotIn("hunter", shown)
        self.assertIn("RUN echo ok", shown)

    def test_one_variable_can_be_dropped(self):
        attrs = {"Config": {"Env": ["URL=", "KEEP=1"]}}
        self.assertEqual(preflight.without_env(attrs, "URL")["Config"]["Env"], ["KEEP=1"])
        self.assertEqual(attrs["Config"]["Env"], ["URL=", "KEEP=1"])


if __name__ == "__main__":
    unittest.main()
