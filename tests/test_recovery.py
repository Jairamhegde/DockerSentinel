import isolate  # noqa: F401  (must come first: temporary database)
"""Tests for the recovery decision, the memory-leak check and the Ansible variables (no Docker, no network)."""

import os
import sys
import unittest

from sentinel.diagnosis import changes
from unittest import mock
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# Tests must never post to a real webhook that is set in the developer's shell.
os.environ.pop("WEBHOOK_URL", None)

from sentinel.recovery import automation, engine as recovery  # noqa: E402
from sentinel.monitoring import memory  # noqa: E402
from sentinel.notifications import notifier  # noqa: E402

MB = 1024 * 1024


def evidence(**overrides):
    base = {
        "id": "abc", "name": "web", "image": "web", "status": "exited", "exit_code": 1,
        "oom_killed": False, "error": "", "health": "", "restart_count": 0, "logs": "",
    }
    base.update(overrides)
    return base


def container(memory_limit=0, policy="no", image_id="sha256:new"):
    return {"memory": memory_limit, "restart_policy": policy, "image_id": image_id}


def diff(kind, key, old="a", new="b"):
    return {"kind": kind, "key": key, "old": old, "new": new}


class DecideTests(unittest.TestCase):

    def decide(self, trigger="crashed", ev=None, diffs=(), box=None, good=None, tried=()):
        return recovery.decide(trigger, ev or evidence(), list(diffs), box or container(), good, list(tried))

    def test_oom_with_limit_raises_memory_by_half(self):
        result = self.decide(ev=evidence(oom_killed=True, exit_code=137), box=container(256 * MB))
        self.assertEqual(result["action"], "raise_memory")
        self.assertEqual(result["memory"], 384 * MB)

    def test_oom_raised_twice_gives_up_as_leak(self):
        result = self.decide(ev=evidence(oom_killed=True), box=container(256 * MB),
                             tried=["raise_memory", "raise_memory"])
        self.assertEqual(result["action"], "give_up")
        self.assertIn("memory leak", result["reason"])

    def test_oom_without_limit_restarts_once(self):
        ev = evidence(oom_killed=True)
        self.assertEqual(self.decide(ev=ev)["action"], "restart")
        self.assertEqual(self.decide(ev=ev, tried=["restart"])["action"], "give_up")

    def test_removed_dockerfile_step_rolls_back(self):
        diffs = [diff("removed", "build: COPY config.txt .", "3fa2", None)]
        ev = evidence(logs="Error: config.txt not found")
        result = self.decide(ev=ev, diffs=diffs, good="sha256:old")
        self.assertEqual(result["action"], "rollback")
        self.assertEqual(result["image"], "sha256:old")

    def test_changed_cmd_in_new_image_rolls_back(self):
        diffs = [diff("changed", "command", "sh app.sh", "sh app2.sh"), diff("changed", "image.id")]
        self.assertEqual(self.decide(diffs=diffs, good="sha256:old")["action"], "rollback")

    def test_no_rollback_without_good_image(self):
        diffs = [diff("removed", "build: COPY config.txt .")]
        ev = evidence(logs="cat: can't open 'config.txt': No such file or directory")
        self.assertEqual(self.decide(ev=ev, diffs=diffs, good=None)["action"], "give_up")

    def test_rollback_tried_already_then_gives_up(self):
        diffs = [diff("removed", "build: COPY config.txt .")]
        ev = evidence(exit_code=127)
        self.assertEqual(self.decide(ev=ev, diffs=diffs, good="sha256:old", tried=["rollback"])["action"], "give_up")

    def test_removed_env_var_needs_a_human(self):
        diffs = [diff("removed", "env.API_KEY"), diff("changed", "image.id")]
        result = self.decide(diffs=diffs, good="sha256:old")
        self.assertEqual(result["action"], "give_up")
        self.assertIn("API_KEY", result["reason"])

    def test_permanent_errors_are_not_restarted(self):
        for ev in (evidence(exit_code=127), evidence(error="Bind for 0.0.0.0:80 failed: port is already allocated"),
                   evidence(logs="ModuleNotFoundError: No module named 'flask'")):
            self.assertEqual(self.decide(ev=ev)["action"], "give_up")
        self.assertEqual(self.decide(trigger="failed to start", ev=evidence(error="boom"))["action"], "give_up")

    def test_connection_refused_restarts(self):
        result = self.decide(ev=evidence(logs="connect: connection refused"))
        self.assertEqual(result["action"], "restart")

    def test_nothing_changed_restarts_then_gives_up(self):
        self.assertEqual(self.decide()["action"], "restart")
        self.assertEqual(self.decide(tried=["restart"])["action"], "restart")
        self.assertEqual(self.decide(tried=["restart", "restart"])["action"], "give_up")

    def test_restart_policy_means_wait(self):
        self.assertEqual(self.decide(box=container(policy="always"))["action"], "wait")

    def test_crash_loop_gives_up(self):
        self.assertEqual(self.decide(trigger="restart loop", ev=evidence(restart_count=6))["action"], "give_up")

    def test_max_attempts(self):
        tried = ["restart", "rollback", "restart"]
        self.assertEqual(self.decide(tried=tried)["action"], "give_up")


class LeakTests(unittest.TestCase):

    def test_steady_growth_near_limit_is_a_leak(self):
        samples = [100 * MB + i * 40 * MB for i in range(10)]   # 100 -> 460 MB
        self.assertIsNotNone(memory.check_leak(samples, 600 * MB, True))

    def test_growth_far_from_limit_is_not_a_leak(self):
        samples = [100 * MB + i * 10 * MB for i in range(10)]   # 100 -> 190 MB of 2 GB
        self.assertIsNone(memory.check_leak(samples, 2048 * MB, True))

    def test_flat_or_noisy_memory_is_not_a_leak(self):
        flat = [300 * MB] * 10
        noisy = [300 * MB, 350 * MB] * 5
        self.assertIsNone(memory.check_leak(flat, 400 * MB, True))
        self.assertIsNone(memory.check_leak(noisy, 400 * MB, True))

    def test_no_limit_needs_fifty_percent_growth(self):
        self.assertIsNone(memory.check_leak([100 * MB + i * 4 * MB for i in range(10)], 16000 * MB, False))
        self.assertIsNotNone(memory.check_leak([100 * MB + i * 10 * MB for i in range(10)], 16000 * MB, False))

    def test_warning_only_once_per_cooldown(self):
        watcher = memory.LeakWatcher()
        now = datetime(2026, 1, 1, 12, 0)
        warnings = []
        for i in range(12):
            warnings.append(watcher.add_sample("c1", 100 * MB + i * 40 * MB, 600 * MB, True, now))
        self.assertEqual(len([w for w in warnings if w]), 1)
        later = now + timedelta(minutes=31)
        self.assertIsNotNone(watcher.add_sample("c1", 600 * MB, 700 * MB, True, later))

    def test_working_set_subtracts_cache(self):
        stats = {"memory_stats": {"usage": 500, "limit": 1000, "stats": {"inactive_file": 200}}}
        self.assertEqual(memory.working_set(stats), (300, 1000))


class AnsibleVarsTests(unittest.TestCase):

    def attrs(self):
        return {
            "Name": "/web",
            "Image": "sha256:new",
            "Config": {
                "Cmd": ["sh", "app2.sh"], "Entrypoint": None, "WorkingDir": "/app", "User": "",
                "Env": ["PATH=/usr/bin", "API_KEY=secret"], "Labels": {"from.image": "x", "team": "shop"},
            },
            "HostConfig": {
                "PortBindings": {"80/tcp": [{"HostIp": "", "HostPort": "8080"}], "53/udp": [{"HostIp": "127.0.0.1", "HostPort": "5353"}]},
                "RestartPolicy": {"Name": "unless-stopped"}, "Memory": 256 * MB, "MemorySwap": 512 * MB,
                "NetworkMode": "shopnet",
            },
            "Mounts": [{"Type": "bind", "Source": "/srv/cfg", "Destination": "/app/cfg", "RW": False},
                       {"Type": "volume", "Name": "data", "Destination": "/data", "RW": True}],
        }

    def test_rollback_keeps_user_settings_and_drops_new_image_defaults(self):
        image_config = {"Cmd": ["sh", "app2.sh"], "Env": ["PATH=/usr/bin"], "WorkingDir": "/app",
                        "Labels": {"from.image": "x"}}
        result = automation.rollback_vars(self.attrs(), image_config, "sha256:old")
        self.assertEqual(result["image"], "sha256:old")
        self.assertNotIn("command", result)          # came from the new image
        self.assertNotIn("working_dir", result)
        self.assertEqual(result["env"], {"API_KEY": "secret"})
        self.assertEqual(sorted(result["ports"]), ["127.0.0.1:5353:53/udp", "8080:80"])
        self.assertEqual(result["volumes"], ["/srv/cfg:/app/cfg:ro", "data:/data"])
        self.assertEqual(result["restart_policy"], "unless-stopped")
        self.assertEqual(result["network_mode"], "shopnet")
        self.assertEqual(result["labels"], {"team": "shop"})

    def test_rollback_keeps_command_given_to_docker_run(self):
        result = automation.rollback_vars(self.attrs(), {"Cmd": ["sh", "app.sh"]}, "sha256:old")
        self.assertEqual(result["command"], ["sh", "app2.sh"])

    def test_raise_memory_vars(self):
        result = automation.raise_memory_vars(self.attrs(), 384 * MB)
        self.assertEqual(result["memory"], str(384 * MB))
        self.assertEqual(result["memory_swap"], str(768 * MB))
        attrs = self.attrs()
        attrs["HostConfig"]["MemorySwap"] = -1
        self.assertNotIn("memory_swap", automation.raise_memory_vars(attrs, 384 * MB))

    def test_playbooks_exist(self):
        for name in automation.PLAYBOOKS.values():
            self.assertTrue(os.path.exists(os.path.join(automation.PLAYBOOK_DIR, name)), name)


class NotifierTests(unittest.TestCase):

    def test_message_format(self):
        text = notifier.format_message("recovered", "web recovered", ["line 1", "", "line 2"])
        self.assertTrue(text.startswith("✅ DockerSentinel: web recovered"))
        self.assertEqual(text.count("\n"), 2)

    def test_not_configured_does_not_send(self):
        printed = []
        notifier.Notifier(printer=printed.append).notify("failed", "web crashed", ["Cause: x"])
        self.assertEqual(len(printed), 1)
        self.assertIn("web crashed", printed[0])


class DockerTimeTests(unittest.TestCase):

    def test_parse(self):
        parsed = recovery.parse_docker_time("2026-11-24T10:15:30.123456789Z")
        self.assertEqual(parsed.microsecond, 123456)
        self.assertIsNone(recovery.parse_docker_time("0001-01-01T00:00:00Z"))


class CrashThresholdTests(unittest.TestCase):
    def test_only_crashes_inside_the_period_count(self):
        now = datetime(2026, 12, 1, 12, 0)
        times = [now - timedelta(minutes=m) for m in (90, 50, 10, 1)]
        self.assertEqual(len(recovery.recent_crashes(times, now, timedelta(minutes=60))), 3)

    def test_over_threshold(self):
        now = datetime(2026, 12, 1, 12, 0)
        times = [now - timedelta(minutes=m) for m in range(6)]
        self.assertTrue(recovery.over_threshold(times, now, threshold=5, period=timedelta(minutes=60)))
        self.assertFalse(recovery.over_threshold(times[:5], now, threshold=5, period=timedelta(minutes=60)))

    def test_manager_alerts_owner_and_stops_repairing(self):
        sent = []

        class FakeNotifier:
            def notify(self, kind, title, lines, container=None):
                sent.append((kind, title, lines))

        manager = recovery.RecoveryManager(FakeNotifier(), printer=lambda *_: None)
        manager.read_container = lambda *_: self.fail("must not try to repair")
        now = datetime.now()
        manager.crash_times[("web", "")] = [now - timedelta(minutes=m) for m in (40, 30, 20, 15, 12)]
        evidence = {"name": "web", "id": "abc", "exit_code": 1, "logs": "", "error": ""}
        manager.handle("crashed", evidence, [{"cause": "x", "fix": "y", "command": ""}])

        self.assertEqual(len(sent), 1)
        kind, title, lines = sent[0]
        self.assertEqual(kind, "cannot_recover")
        self.assertEqual(title, "web is crashing too often")
        self.assertTrue(any("6 times in the last 60 minutes" in line for line in lines))



class QuietPeriodTests(unittest.TestCase):
    """After giving up Sentinel stays quiet - until the app has worked again."""

    def failures_reported(self, good_run_after_giving_up):
        manager = recovery.RecoveryManager(mock.Mock(), printer=lambda *_: None)
        manager.record = lambda *args: None
        manager.read_container = lambda *_: None      # makes every handled failure give up
        ev = {"name": "web", "id": "abc", "exit_code": 1, "logs": "", "error": ""}
        with mock.patch.object(recovery.tracker, "load_runs", return_value=(None, None)):
            manager.handle("crashed", ev, [])
        good = None
        if good_run_after_giving_up:
            good = {"taken_at": (datetime.now() + timedelta(minutes=1)).isoformat()}
        with mock.patch.object(recovery.tracker, "load_runs", return_value=(good, None)):
            manager.handle("crashed", ev, [])
        return manager.notifier.notify.call_count

    def test_a_repeat_failure_stays_quiet(self):
        self.assertEqual(self.failures_reported(False), 1)

    def test_a_failure_after_a_good_run_is_reported_again(self):
        self.assertEqual(self.failures_reported(True), 2)


class RollbackMatchTests(unittest.TestCase):
    """Missing variables are only reported; rollback needs a close enough match with the last good version."""

    BASE = ["build: ADD alpine /"]

    def version(self, command, *steps):
        snapshot = {"command": command, "entrypoint": "", "workdir": "/", "_base": self.BASE}
        snapshot.update({"build: " + step: "f" for step in steps})
        snapshot["build: ADD alpine /"] = "base"
        return snapshot

    def match(self, old, new):
        return changes.similarity(self.version(old), self.version(new))

    def test_a_typo_in_a_two_line_dockerfile_matches(self):
        self.assertGreater(self.match("/bin/sh -c sleep 3600", "/bin/sh -c slep 3600"), 60)
        self.assertGreater(self.match("sh app.sh", "shh app.sh"), 60)

    def test_a_different_command_does_not_match(self):
        self.assertLessEqual(self.match("sh app.sh", "python main.py"), 60)
        script = 'if [ -z "$DATABASE_URL" ]; then echo "not set"; exit 1; fi; sleep 3600'
        self.assertLessEqual(self.match("sleep 3600", "/bin/sh -c " + script), 60)

    def test_the_base_image_is_marked_and_not_counted(self):
        history = [{"Size": 0, "CreatedBy": 'CMD ["sh" "app.sh"]'}, {"Size": 0, "CreatedBy": 'CMD ["/bin/sh"]'},
                   {"Size": 1, "CreatedBy": "ADD alpine / # buildkit"}]
        self.assertEqual(changes.build_steps(history, ["sha256:a"])["_base"], self.BASE)

    def decide(self, match, logs=""):
        diffs = [diff("changed", "command"), diff("changed", "image.id")]
        return recovery.decide("crashed", evidence(logs=logs), diffs, container(), "sha256:old", [], match=match)

    def test_rollback_needs_more_than_the_threshold(self):
        self.assertEqual(self.decide(61)["action"], "rollback")
        self.assertEqual(self.decide(60)["action"], "give_up")

    MISSING = "environment variable DATABASE_URL is not set"

    def test_a_missing_variable_rolls_back_only_above_80(self):
        self.assertEqual(self.decide(81, self.MISSING)["action"], "rollback")
        for match in (80, 70, 60, 15, None):
            result = self.decide(match, self.MISSING)
            self.assertEqual(result["action"], "give_up", match)
            self.assertIn("Missing environment variable: DATABASE_URL", result["reason"])

    def test_without_a_missing_variable_above_60_is_enough(self):
        self.assertEqual(self.decide(70)["action"], "rollback")


class NewVersionTests(unittest.TestCase):
    """A rebuild or a new command is a new problem; the same broken version is not."""

    def setUp(self):
        class FakeNotifier:
            def notify(self, *args, **kwargs):
                pass

        self.manager = recovery.RecoveryManager(FakeNotifier(), lambda text: None)
        self.reasons = []
        self.manager.give_up = lambda incident, trigger, reason, *rest, **kw: self.reasons.append(reason)
        self.manager.read_container = lambda *args: None    # so a fresh problem gives up with "was removed"

    def fail(self, version):
        self.manager.handle("crashed", dict(evidence(), name="web", version=version), [])

    def fill_crash_count(self, version):
        self.manager.crash_times[("web", version)] = [datetime.now()] * recovery.CRASH_THRESHOLD

    def test_the_same_version_still_pauses(self):
        self.fill_crash_count("old")
        self.fail("old")
        self.assertIn("auto-recovery is paused", self.reasons[0])

    def test_a_new_version_starts_a_fresh_count(self):
        self.fill_crash_count("old")
        self.fail("new")
        self.assertIn("was removed", self.reasons[0])

    def test_a_new_version_starts_a_new_incident(self):
        incident = self.manager.get_incident("web", datetime.now())
        incident.version = "old"
        incident.tried = ["rollback"]
        incident.gave_up_at = datetime.now()
        self.fail("new")
        self.assertEqual(self.manager.incidents["web"].tried, [])
        self.assertEqual(len(self.reasons), 1)    # not muted as "already reported"


class PullRetryDecisionTests(unittest.TestCase):
    """The retry_pull action: temporary image download failures."""

    NETWORK = ('failed to resolve reference "docker.io/library/nginx:1.25": failed to do request: '
               'Head "https://registry-1.docker.io/v2/library/nginx/manifests/1.25": dial tcp: lookup '
               'registry-1.docker.io: no such host')
    RATE_LIMIT = "toomanyrequests: You have reached your pull rate limit."
    NOT_FOUND = ("pull access denied for myorg/app, repository does not exist or may require 'docker login'")

    def decide(self, trigger="failed to start", tried=(), **overrides):
        base = {"status": "created", "exit_code": 0, "image": "nginx:1.25", "error": self.NETWORK}
        base.update(overrides)

        return recovery.decide(trigger, evidence(**base), [], container(), None, list(tried))

    def test_network_error_retries_the_pull(self):
        result = self.decide()

        self.assertEqual(result["action"], "retry_pull")
        self.assertIn("could not be reached", result["reason"])
        self.assertIn("nginx:1.25", result["reason"])

    def test_rate_limit_retries_the_pull(self):
        result = self.decide(error=self.RATE_LIMIT)

        self.assertEqual(result["action"], "retry_pull")
        self.assertIn("rate limit", result["reason"])

    def test_works_when_the_message_is_in_the_logs(self):
        result = self.decide(trigger="crashed", error="", logs=self.NETWORK, status="exited", exit_code=1)

        self.assertEqual(result["action"], "retry_pull")

    def test_gives_up_after_the_retry_limit(self):
        result = self.decide(tried=["retry_pull"] * recovery.MAX_PULL_RETRIES)

        self.assertEqual(result["action"], "give_up")
        self.assertIn("did not help", result["reason"])

    def test_one_earlier_retry_is_still_allowed(self):
        self.assertEqual(self.decide(tried=["retry_pull"])["action"], "retry_pull")

    def test_a_pull_of_a_different_image_is_not_retried(self):
        # The log is about "nginx", but this container runs "myapp:1.0": pulling nginx would not fix it.
        result = self.decide(image="myapp:1.0")

        self.assertEqual(result["action"], "give_up")
        self.assertIn("not for this container", result["reason"])

    def test_different_spellings_of_the_same_image_match(self):
        # The log says docker.io/library/nginx:1.25, the container says nginx:1.25.
        self.assertEqual(self.decide(image="library/nginx:1.25")["action"], "retry_pull")

    def test_image_started_from_an_id_cannot_be_pulled(self):
        result = self.decide(image="sha256:abcdef")

        self.assertEqual(result["action"], "give_up")
        self.assertIn("no image name", result["reason"])

    def test_wrong_name_or_login_is_never_retried(self):
        # These need a human; a retry cannot fix a wrong name or a missing login.
        result = self.decide(error=self.NOT_FOUND)

        self.assertEqual(result["action"], "give_up")

    def test_ordinary_connection_refused_is_still_a_normal_restart(self):
        # No pull wording, so this is an app that cannot reach its database, not an image problem.
        result = self.decide(trigger="crashed", error="", logs="connection refused", status="exited", exit_code=1)

        self.assertEqual(result["action"], "restart")

    def test_action_has_a_readable_label(self):
        self.assertEqual(recovery.label("retry_pull"), "pull the image again")


class NormalizeImageTests(unittest.TestCase):

    def test_equivalent_names_become_equal(self):
        names = ["nginx", "nginx:latest", "library/nginx", "docker.io/library/nginx:latest", "NGINX"]

        for name in names:
            self.assertEqual(recovery.normalize_image(name), "nginx:latest", name)

    def test_tags_and_registries_are_kept(self):
        self.assertEqual(recovery.normalize_image("myorg/app:2"), "myorg/app:2")
        self.assertEqual(recovery.normalize_image("ghcr.io/team/app"), "ghcr.io/team/app:latest")

    def test_registry_port_is_not_mistaken_for_a_tag(self):
        self.assertEqual(recovery.normalize_image("localhost:5000/app"), "localhost:5000/app:latest")
        self.assertEqual(recovery.normalize_image("localhost:5000/app:3"), "localhost:5000/app:3")

    def test_digest_is_ignored(self):
        self.assertEqual(recovery.normalize_image("nginx@sha256:abc"), "nginx:latest")

    def test_different_images_are_not_the_same(self):
        self.assertFalse(recovery.same_image("nginx:1.25", "nginx:1.24"))
        self.assertFalse(recovery.same_image("nginx", "redis"))

    def test_empty_names_never_match(self):
        self.assertFalse(recovery.same_image("", ""))
        self.assertFalse(recovery.same_image(None, "nginx"))
        self.assertEqual(recovery.normalize_image(None), "")


class PullRetryVarsTests(unittest.TestCase):

    def test_variables_use_the_container_image_name(self):
        attrs = {"Name": "/web", "Image": "sha256:abc", "Config": {"Image": "myapp:1.0"}}
        result = automation.pull_retry_vars(attrs)

        self.assertEqual(result, {"container_name": "web", "container_image": "sha256:abc",
                                  "image_reference": "myapp:1.0"})

    def test_container_started_from_an_id_is_refused(self):
        for image in ("sha256:abc", "", None):
            attrs = {"Name": "/web", "Image": "sha256:abc", "Config": {"Image": image}}

            with self.assertRaises(ValueError, msg=repr(image)):
                automation.pull_retry_vars(attrs)

    def test_missing_config_does_not_crash(self):
        with self.assertRaises(ValueError):
            automation.pull_retry_vars({"Name": "/web", "Image": "sha256:abc"})

    def test_playbook_is_registered_and_file_exists(self):
        self.assertEqual(automation.PLAYBOOKS["retry_pull"], "pull_retry.yml")
        self.assertTrue(os.path.exists(os.path.join(automation.PLAYBOOK_DIR, "pull_retry.yml")))


if __name__ == "__main__":
    unittest.main()


class AlertFilterTests(unittest.TestCase):
    """Alerts the user switched off in Settings are not sent on any channel."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("SENTINEL_ALERT_KINDS", None)
        os.environ.pop("WEBHOOK_URL", None)

    def test_alert_enabled(self):
        self.assertTrue(notifier.alert_enabled("failed"))
        os.environ["SENTINEL_ALERT_KINDS"] = "failed,recovered"
        self.assertTrue(notifier.alert_enabled("failed"))
        self.assertFalse(notifier.alert_enabled("memory_leak"))
        os.environ["SENTINEL_ALERT_KINDS"] = "none"
        self.assertFalse(notifier.alert_enabled("failed"))

    def test_system_messages_are_never_switched_off(self):
        os.environ["SENTINEL_ALERT_KINDS"] = "none"
        self.assertTrue(notifier.alert_enabled("info"))

    def send(self, kind):
        shown = []
        sender = notifier.Notifier(printer=shown.append)
        try:
            sender.notify(kind, "web crashed", ["Cause: x"], container="web")
        finally:
            sender.close()
        return shown

    def test_a_switched_off_alert_is_dropped_before_any_channel(self):
        os.environ["SENTINEL_ALERT_KINDS"] = "recovered"
        with mock.patch.object(notifier.webhook, "is_configured", return_value=True):
            self.assertEqual(self.send("failed"), [])           # dropped: nothing shown, nothing queued
        self.assertNotEqual(self.send("recovered"), [])         # still sent

    def test_everything_is_sent_by_default(self):
        self.assertNotEqual(self.send("failed"), [])


class SuggestImageDecisionTests(unittest.TestCase):
    """The suggest_image action: an image name or tag that does not exist."""

    TAG_MISSING = 'manifest for nginx:1.25.99 not found: manifest unknown: manifest unknown'
    NOT_FOUND = "pull access denied for nginxx, repository does not exist or may require 'docker login'"

    def decide(self, image="nginxx:1.25", error=NOT_FOUND, tried=()):
        ev = evidence(status="created", exit_code=0, image=image, error=error)
        return recovery.decide("failed to start", ev, [], container(), None, list(tried))

    def test_a_missing_name_looks_for_nearby_images(self):
        result = self.decide()

        self.assertEqual(result["action"], "suggest_image")
        self.assertEqual(result["image"], "nginxx:1.25")
        self.assertIn("Nothing is changed until you choose", result["reason"])

    def test_a_missing_tag_looks_for_nearby_images_too(self):
        result = self.decide(image="nginx:1.25.99", error=self.TAG_MISSING)

        self.assertEqual(result["action"], "suggest_image")
        self.assertIn("tag", result["reason"])

    def test_it_only_suggests_once(self):
        result = self.decide(tried=["suggest_image"])

        self.assertEqual(result["action"], "give_up")
        self.assertIn("already suggested", result["reason"])

    def test_another_registry_is_left_to_a_human(self):
        result = self.decide(image="ghcr.io/me/app:1", error="pull access denied for ghcr.io/me/app")

        self.assertEqual(result["action"], "give_up")
        self.assertIn("Docker Hub", result["reason"])

    def test_an_image_id_has_no_name_to_look_for(self):
        result = self.decide(image="sha256:abc")

        self.assertEqual(result["action"], "give_up")

    def test_a_pull_of_a_different_image_is_not_suggested_for(self):
        result = self.decide(image="myapp:1.0", error="pull access denied for nginxx, repository does not exist")

        self.assertEqual(result["action"], "give_up")

    def test_a_login_problem_is_not_treated_as_a_typo(self):
        result = self.decide(error="unauthorized: authentication required while pulling nginxx")

        self.assertNotEqual(result["action"], "suggest_image")


class SuggestImagesTests(unittest.TestCase):
    """The recovery manager's handling of a suggestion: search, test, save, alert. Nothing is applied."""

    CANDIDATE = {"image": "nginx:1.25", "name": "nginx", "official": True, "stars": 1, "name_score": 91,
                 "name_note": "", "tag": "1.25", "tag_score": 100, "tag_note": "", "tag_changed": False,
                 "major_change": False}

    def manager(self, enabled=True):
        sent = []
        notifier_ = mock.Mock()
        notifier_.notify.side_effect = lambda *args, **kwargs: sent.append((args, kwargs))
        manager = recovery.RecoveryManager(notifier_, lambda text: None, enabled=enabled)
        manager.client = mock.Mock()
        manager.sent = sent
        return manager

    def run_suggest(self, manager, found, tested=None):
        incident = recovery.Incident("web")
        decision = {"action": "suggest_image", "reason": "r", "image": "nginxx:1.25"}
        tested = tested or {"passed": True, "reason": "it kept running for 10 s", "network": True}
        with mock.patch.object(recovery.imagesearch, "find_alternatives", return_value=found), \
                mock.patch.object(recovery.imagesearch, "test_candidate", return_value=tested) as test, \
                mock.patch.object(recovery.store, "save_image_suggestion") as save:
            manager.suggest_images(incident, "failed to start", {}, decision, ["Problem: x"], [], "failed", "web x")
        return incident, test, save

    def found(self):
        return {"status": "found", "wanted": "nginxx:1.25", "candidates": [dict(self.CANDIDATE)]}

    def test_candidates_are_tested_saved_and_the_owner_is_told(self):
        manager = self.manager()
        incident, test, save = self.run_suggest(manager, self.found())

        test.assert_called_once()
        save.assert_called_once()
        saved = save.call_args[0]
        self.assertEqual((saved[0], saved[1]), ("web", "nginxx:1.25"))
        self.assertTrue(saved[2][0]["test"]["passed"])
        self.assertIsNotNone(incident.gave_up_at)
        self.assertEqual(manager.sent[0][1]["container"], "web")
        kind, lines = manager.sent[0][0][0], manager.sent[0][0][2]
        self.assertEqual(kind, "cannot_recover")
        self.assertTrue(any("nginx:1.25" in line and "91%" in line for line in lines))
        self.assertTrue(any("only when you press Apply" in line for line in lines))

    def test_monitor_only_mode_pulls_and_starts_nothing(self):
        manager = self.manager(enabled=False)
        _, test, save = self.run_suggest(manager, self.found())

        test.assert_not_called()
        save.assert_not_called()
        self.assertEqual(len(manager.sent), 1)

    def test_no_match_tells_the_owner_to_use_another_image(self):
        manager = self.manager()
        _, test, save = self.run_suggest(manager, {"status": "none", "wanted": "x", "candidates": []})

        test.assert_not_called()
        save.assert_not_called()
        lines = " ".join(manager.sent[0][0][2])
        self.assertIn("no similar image was found", lines)
        self.assertIn("Use another image", lines)

    def test_no_network_says_so(self):
        manager = self.manager()
        self.run_suggest(manager, {"status": "offline", "wanted": "x", "candidates": []})

        self.assertIn("could not be reached", " ".join(manager.sent[0][0][2]))

    def test_a_weak_match_keeps_its_note_in_the_alert(self):
        manager = self.manager()
        weak = dict(self.CANDIDATE, name_score=55, name_note="This is the nearest name, not the actual match.")
        self.run_suggest(manager, {"status": "found", "wanted": "x", "candidates": [weak]})

        self.assertIn("nearest name, not the actual match", " ".join(manager.sent[0][0][2]))

    def test_a_failed_search_never_crashes_the_recovery(self):
        manager = self.manager()
        incident = recovery.Incident("web")
        decision = {"action": "suggest_image", "reason": "r", "image": "nginxx"}
        with mock.patch.object(recovery.imagesearch, "find_alternatives", side_effect=RuntimeError("boom")):
            manager.suggest_images(incident, "failed to start", {}, decision, [], [], "failed", "t")

        self.assertIn("cannot be pulled", " ".join(manager.sent[0][0][2]))
