import json
import os
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

from sentinel import config
from sentinel.monitoring import tracker
from sentinel.recovery import engine


class ConfigTestCase(unittest.TestCase):
    """Uses a temporary database folder, so the real settings are never touched."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        env = mock.patch.dict(os.environ, {"SENTINEL_DB": os.path.join(self.folder.name, "t.db")})
        env.start()
        self.addCleanup(env.stop)
        applied = mock.patch.dict(config._applied, clear=True)
        applied.start()
        self.addCleanup(applied.stop)
        # the settings written to the environment / modules by apply() must not leak into other tests
        for name in [field["env"] for field in config.FIELDS]:
            os.environ.pop(name, None)
        self.addCleanup(self.restore_limits)
        self.original = (tracker.GOOD_AFTER_SECONDS, engine.RECOVERED_AFTER, engine.INCIDENT_WINDOW,
                         engine.CRASH_THRESHOLD, engine.CRASH_PERIOD)

    def restore_limits(self):
        (tracker.GOOD_AFTER_SECONDS, engine.RECOVERED_AFTER, engine.INCIDENT_WINDOW,
         engine.CRASH_THRESHOLD, engine.CRASH_PERIOD) = self.original


class ValidateTests(ConfigTestCase):
    def field(self, key):
        return config.FIELDS_BY_KEY[key]

    def test_numbers_are_checked_and_converted(self):
        self.assertEqual(config.validate(self.field("crash_threshold"), "7"), 7)
        self.assertEqual(config.validate(self.field("stable_seconds"), 12.5), 12.5)
        self.assertEqual(config.validate(self.field("smtp_port"), ""), "")
        for bad in ("abc", 0, 1000, 2.5, True, float("nan")):
            with self.assertRaises(config.ConfigError):
                config.validate(self.field("crash_threshold"), bad)

    def test_text_and_url(self):
        self.assertEqual(config.validate(self.field("smtp_host"), "  mail.example.com "), "mail.example.com")
        with self.assertRaises(config.ConfigError):
            config.validate(self.field("smtp_host"), "a\nb")
        with self.assertRaises(config.ConfigError):
            config.validate(self.field("smtp_host"), 5)
        self.assertEqual(config.validate(self.field("webhook_url"), "https://x.example/hook"), "https://x.example/hook")
        with self.assertRaises(config.ConfigError):
            config.validate(self.field("webhook_url"), "ftp://x")
        with self.assertRaises(config.ConfigError):
            config.validate(self.field("webhook_url"), "not a url")


class AlertKindsTests(ConfigTestCase):
    def kinds(self, value):
        return config.validate(config.FIELDS_BY_KEY["alert_kinds"], value)

    def test_every_kind_on_is_the_default_and_is_not_stored(self):
        self.assertEqual(self.kinds(""), "")
        self.assertEqual(self.kinds("failed,failed_again,recovered,cannot_recover,memory_leak"), "")
        self.assertEqual(self.kinds("memory_leak, cannot_recover,recovered,failed_again,failed"), "")

    def test_a_subset_is_kept_in_a_fixed_order(self):
        self.assertEqual(self.kinds("recovered,failed"), "failed,recovered")
        self.assertEqual(self.kinds(" FAILED "), "failed")

    def test_none_switches_everything_off(self):
        self.assertEqual(self.kinds("none"), "none")

    def test_unknown_or_wrong_values_are_refused(self):
        for bad in ("failed,rollback", "sms", 5, ["failed"]):
            with self.assertRaises(config.ConfigError):
                self.kinds(bad)

    def test_it_reaches_the_environment_the_notifier_reads(self):
        config.save({"alert_kinds": "failed,cannot_recover"})
        config.apply()
        self.assertEqual(os.environ["SENTINEL_ALERT_KINDS"], "failed,cannot_recover")
        config.save({"alert_kinds": "failed,failed_again,recovered,cannot_recover,memory_leak"})
        config.apply()
        self.assertNotIn("SENTINEL_ALERT_KINDS", os.environ)


class SaveLoadTests(ConfigTestCase):
    def test_round_trip_and_private_file(self):
        config.save({"smtp_host": "mail.example.com", "crash_threshold": 3})
        self.assertEqual(config.load(), {"smtp_host": "mail.example.com", "crash_threshold": 3})
        if os.name != "nt":
            self.assertEqual(oct(os.stat(config.config_path()).st_mode & 0o777), "0o600")
        self.assertFalse(os.path.exists(config.config_path() + ".tmp"))

    def test_empty_clears_and_none_keeps_a_secret(self):
        config.save({"telegram_token": "123:ABC", "smtp_host": "h"})
        config.save({"telegram_token": None, "smtp_host": ""})
        self.assertEqual(config.load(), {"telegram_token": "123:ABC"})
        config.save({"telegram_token": ""})
        self.assertEqual(config.load(), {})

    def test_one_bad_value_saves_nothing(self):
        config.save({"smtp_host": "keep"})
        with self.assertRaises(config.ConfigError):
            config.save({"smtp_host": "changed", "crash_threshold": "many"})
        self.assertEqual(config.load(), {"smtp_host": "keep"})

    def test_unknown_key_is_refused(self):
        with self.assertRaises(config.ConfigError):
            config.save({"nonsense": 1})

    def test_unreadable_file_is_copied_aside_before_it_is_replaced(self):
        with open(config.config_path(), "w") as handle:
            handle.write("{ this is not json")
        self.assertEqual(config.load(), {})
        config.save({"smtp_host": "h"})
        self.assertTrue(os.path.exists(config.config_path() + ".unreadable"))
        self.assertEqual(config.load(), {"smtp_host": "h"})

    def test_old_or_invalid_entries_are_ignored_on_load(self):
        with open(config.config_path(), "w") as handle:
            json.dump({"smtp_host": "ok", "crash_threshold": "bad", "removed_setting": 1}, handle)
        self.assertEqual(config.load(), {"smtp_host": "ok"})


class PublicViewTests(ConfigTestCase):
    def test_secrets_never_leave(self):
        config.save({"telegram_token": "123:SECRET", "webhook_url": "https://x.example/h?key=SECRET",
                     "smtp_password": "SECRET", "smtp_host": "mail.example.com", "stable_seconds": 45})
        view = config.public_view()
        self.assertNotIn("SECRET", json.dumps(view))
        by_key = {item["key"]: item for item in view}
        self.assertTrue(by_key["webhook_url"]["has_value"])
        self.assertIsNone(by_key["webhook_url"]["value"])
        self.assertEqual(by_key["stable_seconds"]["value"], 45)

    def test_the_sending_side_is_not_part_of_the_interface(self):
        view_keys = {item["key"] for item in config.public_view()}
        for key in ("telegram_token", "smtp_host", "smtp_port", "smtp_user", "smtp_password", "smtp_from"):
            self.assertNotIn(key, view_keys, key)
            self.assertIs(config.FIELDS_BY_KEY[key]["gui"], False, key)
        for key in ("webhook_url", "alert_kinds", "stable_seconds", "retention_days"):
            self.assertIn(key, view_keys, key)

    def test_a_value_set_by_hand_in_the_file_still_works(self):
        # an administrator may still put the sender settings in config.json; the interface just never shows them
        config.save({"smtp_host": "mail.example.com"})
        config.apply()
        self.assertEqual(os.environ["SENTINEL_SMTP_HOST"], "mail.example.com")


class ApplyTests(ConfigTestCase):
    def test_apply_sets_environment_and_limits(self):
        config.save({"telegram_token": "123:ABC", "stable_seconds": 45, "crash_threshold": 2,
                     "incident_minutes": 3, "crash_period_minutes": 20})
        config.apply()
        self.assertEqual(os.environ["SENTINEL_TELEGRAM_TOKEN"], "123:ABC")
        self.assertEqual(tracker.GOOD_AFTER_SECONDS, 45.0)
        self.assertEqual(engine.RECOVERED_AFTER, 45.0)
        self.assertEqual(engine.CRASH_THRESHOLD, 2)
        self.assertEqual(engine.INCIDENT_WINDOW, timedelta(minutes=3))
        self.assertEqual(engine.CRASH_PERIOD, timedelta(minutes=20))

    def test_a_real_environment_variable_wins(self):
        os.environ["WEBHOOK_URL"] = "https://from-terminal.example/h"
        config.save({"webhook_url": "https://from-file.example/h"})
        config.apply()
        self.assertEqual(os.environ["WEBHOOK_URL"], "https://from-terminal.example/h")
        item = {i["key"]: i for i in config.public_view()}["webhook_url"]
        self.assertTrue(item["external"])

    def test_an_empty_environment_variable_does_not_count_as_set(self):
        os.environ["WEBHOOK_URL"] = ""
        config.save({"webhook_url": "https://from-file.example/h"})
        config.apply()
        self.assertEqual(os.environ["WEBHOOK_URL"], "https://from-file.example/h")
        item = {i["key"]: i for i in config.public_view()}["webhook_url"]
        self.assertFalse(item["external"])

    def test_changing_and_clearing_a_setting_takes_effect_again(self):
        config.save({"smtp_host": "one"})
        config.apply()
        config.save({"smtp_host": "two"})
        config.apply()
        self.assertEqual(os.environ["SENTINEL_SMTP_HOST"], "two")
        config.save({"smtp_host": ""})
        config.apply()
        self.assertNotIn("SENTINEL_SMTP_HOST", os.environ)

    def test_limits_return_to_defaults_when_cleared(self):
        config.save({"crash_threshold": 2})
        config.apply()
        config.save({"crash_threshold": ""})
        config.apply()
        self.assertEqual(engine.CRASH_THRESHOLD, 5)


if __name__ == "__main__":
    unittest.main()
