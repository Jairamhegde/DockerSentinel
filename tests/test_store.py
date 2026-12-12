import os
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from unittest import mock

from sentinel.storage import store


def evidence(name="web", finished="2026-01-01T00:00:00Z"):
    return {"id": name + "-id", "name": name, "image": "img", "exit_code": 1, "oom_killed": False,
            "error": "", "finished_at": finished, "logs": "log"}


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.folder.name, "t.db")
        patcher = mock.patch.dict(os.environ, {"SENTINEL_DB": self.path})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.folder.cleanup)

    def raw(self, sql, args=()):
        connection = sqlite3.connect(self.path)
        connection.execute(sql, args)
        connection.commit()
        connection.close()


class MigrationTests(StoreTestCase):
    def test_new_database_is_at_latest_version_with_wal(self):
        connection = store.connect()
        self.assertEqual(store.schema_version(connection), len(store.MIGRATIONS))
        self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        connection.close()
        self.assertTrue({"diagnoses", "snapshots", "subscribers", "users", "settings"} <= tables)

    def test_old_database_keeps_its_data_and_gets_a_safety_copy(self):
        # a database made before versioning existed: tables, data, user_version 0
        connection = sqlite3.connect(self.path)
        for statement in store.MIGRATIONS[0]:
            connection.execute(statement)
        connection.execute("INSERT INTO snapshots (app_key, container_id, taken_at, status, data) "
                           "VALUES ('a', 'c1', '2026-01-01T00:00:00', 'good', '{}')")
        connection.execute("PRAGMA user_version = 1")
        connection.commit()
        connection.close()

        connection = store.connect()
        self.assertEqual(store.schema_version(connection), len(store.MIGRATIONS))
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0], 1)
        indexes = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        connection.close()
        self.assertIn("idx_snapshots_app", indexes)
        self.assertTrue(os.path.exists(self.path + ".before-v2"))

    def test_failed_migration_rolls_back(self):
        broken = store.MIGRATIONS + [["CREATE TABLE ok_table (x)", "THIS IS NOT SQL"]]
        with mock.patch.object(store, "MIGRATIONS", broken):
            with self.assertRaises(sqlite3.Error):
                store.connect()
        with mock.patch.object(store, "MIGRATIONS", store.MIGRATIONS):
            connection = store.connect()
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            version = store.schema_version(connection)
            connection.close()
        self.assertNotIn("ok_table", tables)
        self.assertEqual(version, len(store.MIGRATIONS))


class PruneTests(StoreTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"SENTINEL_RETENTION_DAYS": "30"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def snapshot(self, container_id, app, status, when):
        store.connect().close()
        self.raw("INSERT INTO snapshots (app_key, container_id, taken_at, status, data) VALUES (?, ?, ?, ?, '{}')",
                 (app, container_id, when.isoformat(timespec="seconds"), status))

    def test_prune_removes_old_but_keeps_newest_good_per_app(self):
        now = datetime(2026, 6, 1)
        old = now - timedelta(days=90)
        newer_old = now - timedelta(days=60)
        recent = now - timedelta(days=1)
        self.snapshot("a-good-old", "a", "good", old)
        self.snapshot("a-good-newer", "a", "good", newer_old)      # newest good of app a: must stay
        self.snapshot("a-bad-old", "a", "bad", old)
        self.snapshot("a-cand-old", "a", "candidate", old)
        self.snapshot("b-good-old", "b", "good", old)              # only good of app b: must stay
        self.snapshot("b-bad-recent", "b", "bad", recent)

        store.save_diagnosis("crashed", evidence("web"), [])
        self.raw("UPDATE diagnoses SET detected_at = ?", (old.isoformat(timespec="seconds"),))

        removed = store.prune(30, now=now)

        self.assertEqual(removed, {"diagnoses": 1, "snapshots": 3})
        connection = store.connect()
        left = {row[0] for row in connection.execute("SELECT container_id FROM snapshots")}
        connection.close()
        self.assertEqual(left, {"a-good-newer", "b-good-old", "b-bad-recent"})
        self.assertEqual(store.load_history(10), [])

    def test_prune_off_when_days_is_zero(self):
        self.snapshot("x", "a", "bad", datetime(2000, 1, 1))
        self.assertEqual(store.prune(0), {"diagnoses": 0, "snapshots": 0})

    def test_retention_days_from_environment(self):
        with mock.patch.dict(os.environ, {"SENTINEL_RETENTION_DAYS": "7"}):
            self.assertEqual(store.retention_days(), 7)
        with mock.patch.dict(os.environ, {"SENTINEL_RETENTION_DAYS": "abc"}):
            self.assertEqual(store.retention_days(), store.DEFAULT_RETENTION_DAYS)


class PersistenceTests(StoreTestCase):
    def test_nothing_is_deleted_by_default(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("SENTINEL_RETENTION_DAYS", None)
            self.assertEqual(store.retention_days(), 0)
            self.snapshot_old()
            self.assertEqual(store.prune(), {"diagnoses": 0, "snapshots": 0})
        connection = store.connect()
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0], 1)
        connection.close()

    def snapshot_old(self):
        store.connect().close()
        self.raw("INSERT INTO snapshots (app_key, container_id, taken_at, status, data) "
                 "VALUES ('a', 'c', '2000-01-01T00:00:00', 'bad', '{}')")

    def test_data_survives_reopening(self):
        store.save_diagnosis("crashed", evidence("web"), ["x"])
        self.assertEqual(len(store.load_history(10)), 1)
        self.assertEqual(len(store.load_history(10)), 1)

    def test_truncate_clears_only_what_is_asked_and_restarts_numbering(self):
        from sentinel.accounts import users
        store.save_diagnosis("crashed", evidence("web"), [])
        store.save_snapshot("app", "c1", {})
        connection = users.connect()
        connection.execute("INSERT INTO settings (key, value) VALUES ('k', 'v')")
        connection.commit()
        connection.close()

        removed = store.truncate(tickets=True, snapshots=False)
        self.assertEqual(removed, {"diagnoses": 1, "actions": 0, "events": 0, "corrections": 0})
        self.assertEqual(store.load_history(10), [])
        self.assertIsNotNone(store.get_snapshot("c1"))

        ticket_id, _ = store.save_diagnosis("crashed", evidence("web"), [])
        self.assertEqual(ticket_id, 1)

        store.truncate(tickets=True, snapshots=True)
        self.assertIsNone(store.get_snapshot("c1"))
        connection = store.connect()
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM settings").fetchone()[0], 1)
        connection.close()

        store.truncate(tickets=False, snapshots=False, accounts=True)
        connection = store.connect()
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM settings").fetchone()[0], 0)
        connection.close()

    def test_path_warning_for_temporary_folder(self):
        with mock.patch.dict(os.environ, {"SENTINEL_DB": "/tmp/x/s.db"}):
            self.assertIn("/tmp", store.path_warning())
        with mock.patch.dict(os.environ, {"SENTINEL_DB": os.path.expanduser("~/.docker-sentinel/s.db")}):
            self.assertIsNone(store.path_warning())


class TruncateCommandTests(StoreTestCase):
    def run_truncate(self, **flags):
        import argparse
        from sentinel import cli
        values = dict(tickets=False, snapshots=False, all=False, everything=False, yes=False, no_backup=False)
        values.update(flags)
        cli.run_truncate(argparse.Namespace(**values))

    def test_needs_a_target(self):
        with self.assertRaises(SystemExit):
            self.run_truncate()

    def test_cancel_deletes_nothing(self):
        store.save_diagnosis("crashed", evidence("web"), [])
        with mock.patch("builtins.input", return_value="no"):
            self.run_truncate(all=True)
        self.assertEqual(len(store.load_history(10)), 1)

    def test_confirmed_truncate_saves_a_backup_first(self):
        store.save_diagnosis("crashed", evidence("web"), [])
        with mock.patch("builtins.input", return_value="yes"):
            self.run_truncate(all=True)
        self.assertEqual(store.load_history(10), [])
        backups = [name for name in os.listdir(self.folder.name) if ".backup-" in name]
        self.assertEqual(len(backups), 1)


class ActivityTests(StoreTestCase):
    def test_actions_are_saved_newest_first(self):
        store.save_action("web", "restart", "ok", 1, "Looked temporary")
        store.save_action("web", "incident", "recovered", 1, "Running fine")
        actions = store.load_actions(10)
        self.assertEqual([a["result"] for a in actions], ["recovered", "ok"])
        self.assertEqual(actions[1]["container"], "web")
        self.assertEqual(actions[1]["attempt"], 1)

    def test_events_can_be_read_incrementally(self):
        store.save_event("info", "watcher", "one")
        store.save_event("error", "docker", "two")
        everything = store.load_events(10)
        self.assertEqual([e["message"] for e in everything], ["two", "one"])
        newer = store.load_events(10, after_id=everything[1]["id"])
        self.assertEqual([e["message"] for e in newer], ["two"])

    def test_event_log_is_capped(self):
        with mock.patch.object(store, "MAX_EVENTS", 5):
            for number in range(12):
                store.save_event("info", "test", "line " + str(number))
        lines = [e["message"] for e in store.load_events(100)]
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[0], "line 11")

    def test_get_ticket(self):
        ticket_id, _ = store.save_diagnosis("crashed", evidence("web"), [{"cause": "x", "fix": "y", "command": ""}])
        ticket = store.get_ticket(ticket_id)
        self.assertEqual(ticket["container_name"], "web")
        self.assertEqual(ticket["findings"][0]["cause"], "x")
        self.assertIsNone(store.get_ticket(9999))

    def test_truncating_tickets_clears_recovery_history_and_log(self):
        store.save_action("web", "restart", "ok")
        store.save_event("info", "test", "x")
        store.truncate(tickets=True, snapshots=False)
        self.assertEqual(store.load_actions(), [])
        self.assertEqual(store.load_events(), [])

    def test_old_actions_and_events_are_pruned(self):
        store.save_action("web", "restart", "ok")
        store.save_event("info", "test", "x")
        self.raw("UPDATE actions SET at = '2000-01-01T00:00:00'")
        self.raw("UPDATE events SET at = '2000-01-01T00:00:00'")
        store.prune(30)
        self.assertEqual(store.load_actions(), [])
        self.assertEqual(store.load_events(), [])

    def test_data_folder_is_per_platform(self):
        with mock.patch.object(os, "name", "nt"), mock.patch.dict(os.environ, {"LOCALAPPDATA": "C:\\Users\\x\\AppData\\Local"}):
            self.assertIn("DockerSentinel", store.default_data_dir())
        with mock.patch.object(os, "name", "posix"):
            self.assertTrue(store.default_data_dir().endswith(".docker-sentinel"))


class BackupAndCheckTests(StoreTestCase):
    def test_backup_is_a_readable_private_copy_and_never_overwrites(self):
        store.save_diagnosis("crashed", evidence("web"), ["x"])
        target = os.path.join(self.folder.name, "copy.db")
        self.assertEqual(store.backup(target), target)
        self.assertEqual(oct(os.stat(target).st_mode & 0o777), "0o600")

        copy = sqlite3.connect(target)
        self.assertEqual(copy.execute("SELECT COUNT(*) FROM diagnoses").fetchone()[0], 1)
        copy.close()

        with self.assertRaises(FileExistsError):
            store.backup(target)

    def test_check_reports_health(self):
        store.save_diagnosis("crashed", evidence("web"), [])
        report = store.check()
        self.assertEqual(report["integrity"], "ok")
        self.assertEqual(report["version"], len(store.MIGRATIONS))
        self.assertEqual(report["rows"]["diagnoses"], 1)


class ConcurrencyTests(StoreTestCase):
    def test_many_threads_can_write_at_once(self):
        store.connect().close()
        errors = []

        def work(number):
            try:
                for index in range(15):
                    store.save_diagnosis("crashed", evidence("c" + str(number), "t" + str(index)), [])
                    store.save_snapshot("app", "id-" + str(number) + "-" + str(index), {"k": 1})
            except Exception as error:
                errors.append(error)

        threads = [threading.Thread(target=work, args=(number,)) for number in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertEqual(len(store.load_history(1000)), 8 * 15)


if __name__ == "__main__":
    unittest.main()
