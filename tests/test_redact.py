import os
import tempfile
import unittest

from sentinel.diagnosis.redact import redact, redact_snapshot
from sentinel.storage import store


class RedactTest(unittest.TestCase):
    def test_masks_secret_forms(self):
        for text in ("DB_PASSWORD=hunter2", "api_key: hunter2", "run --password hunter2",
                     "postgres://app:hunter2@db:5432/x"):
            self.assertNotIn("hunter2", redact(text))

    def test_keeps_ordinary_text(self):
        for text in ("password authentication failed", "http://localhost:8080/a@b", "--token-file /run/t"):
            self.assertEqual(redact(text), text)

    def test_snapshot_drops_secret_command(self):
        clean = redact_snapshot({"command": "app --token hunter2", "_argv.command": ["app", "--token", "hunter2"],
                                 "_argv.entrypoint": None, "build: RUN API_KEY=hunter2 make": "no files"})
        self.assertNotIn("hunter2", str(clean))
        self.assertIsNone(clean["_argv.command"])


class StoredTextTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        old = os.environ.get("SENTINEL_DB")
        os.environ["SENTINEL_DB"] = os.path.join(folder.name, "t.db")
        self.addCleanup(lambda: os.environ.pop("SENTINEL_DB") if old is None
                        else os.environ.update(SENTINEL_DB=old))

    def test_nothing_secret_reaches_the_database(self):
        evidence = {"id": "c1", "name": "web", "image": "app", "exit_code": 1, "oom_killed": False,
                    "error": "token=hunter2", "finished_at": "now", "logs": "PASSWORD=hunter2"}
        store.save_diagnosis("crashed", evidence, [{"cause": "secret=hunter2", "details": ["api_key=hunter2"]}])
        store.save_action("web", "restart", "ok", detail="password=hunter2")
        store.save_event("info", "test", "password=hunter2")
        store.save_snapshot("name:web", "c1", {"command": "app --password hunter2"})
        store.save_correction("web", "app", {"command": ["a", "--token", "hunter2"], "entrypoint": None},
                              {"command": ["a"], "entrypoint": None}, "why")
        connection = store.connect()
        dump = "\n".join(connection.iterdump())
        connection.close()
        self.assertNotIn("hunter2", dump)


if __name__ == "__main__":
    unittest.main()
