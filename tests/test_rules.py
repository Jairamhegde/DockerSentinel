import isolate  # noqa: F401  (must come first: temporary database)
"""Tests for the diagnosis rules (sentinel/diagnosis/rules.py): they only read a dictionary, no Docker."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sentinel.recovery import engine as recovery  # noqa: E402
from sentinel.diagnosis import rules  # noqa: E402


def make_evidence(**changes):
    """
    A normal "crashed with exit 1" container. Each test overrides only the
    fields it cares about, so the tests stay short and easy to read.
    """
    evidence = {
        "id": "abc123",
        "name": "web",
        "image": "myapp:1.0",
        "status": "exited",
        "exit_code": 1,
        "oom_killed": False,
        "error": "",
        "health": "",
        "restart_count": 0,
        "finished_at": "",
        "logs": "",
    }
    evidence.update(changes)

    return evidence


def causes(findings):
    """All the cause texts of a list of findings, joined (easy to search)."""
    return " | ".join(finding["cause"] for finding in findings)


class EnvironmentVariableTests(unittest.TestCase):
    """Missing or invalid environment variable."""

    def find(self, text):
        return rules.find_env_problem(text)

    # -- missing -----------------------------------------------------------

    def test_python_keyerror_with_capital_name(self):
        text = 'Traceback (most recent call last):\n  File "app.py", line 3\nKeyError: \'DATABASE_URL\''
        self.assertEqual(self.find(text), {"kind": "missing", "name": "DATABASE_URL"})

    def test_python_keyerror_of_an_ordinary_dictionary_is_ignored(self):
        # KeyError: 'user' is a normal dictionary bug, not an environment variable.
        self.assertIsNone(self.find("KeyError: 'user'"))

    def test_python_keyerror_is_trusted_when_the_traceback_mentions_environ(self):
        text = 'File "app.py", line 3, in <module>\n    os.environ["port"]\nKeyError: \'port\''
        self.assertEqual(self.find(text), {"kind": "missing", "name": "port"})

    def test_environment_variable_is_not_set(self):
        problem = self.find("Fatal: environment variable DATABASE_URL is not set")
        self.assertEqual(problem, {"kind": "missing", "name": "DATABASE_URL"})

    def test_quoted_name_and_required_wording(self):
        problem = self.find("Error: Environment variable 'API_KEY' is required")
        self.assertEqual(problem, {"kind": "missing", "name": "API_KEY"})

    def test_missing_required_environment_variable_colon_form(self):
        problem = self.find("missing required environment variable: SECRET_KEY")
        self.assertEqual(problem, {"kind": "missing", "name": "SECRET_KEY"})

    def test_env_var_short_form(self):
        self.assertEqual(self.find("env var DB_HOST not set"), {"kind": "missing", "name": "DB_HOST"})

    def test_compose_style_message(self):
        self.assertEqual(self.find("The API_KEY variable is not set."), {"kind": "missing", "name": "API_KEY"})

    def test_shell_unbound_variable(self):
        problem = self.find("app.sh: line 4: DB_HOST: unbound variable")
        self.assertEqual(problem, {"kind": "missing", "name": "DB_HOST"})

    def test_database_image_without_password(self):
        text = ("Error: Database is uninitialized and superuser password is not specified.\n"
                "       You must specify POSTGRES_PASSWORD to a non-empty value.")
        self.assertEqual(self.find(text), {"kind": "missing", "name": "POSTGRES_PASSWORD"})

    def test_database_image_message_without_a_known_variable(self):
        text = "error: database is uninitialized and password option is not specified"
        self.assertEqual(self.find(text), {"kind": "missing", "name": ""})

    def test_problem_is_real_but_name_is_unknown(self):
        # "variable" is not a name, so the name stays empty but the problem is still reported.
        self.assertEqual(self.find("environment variable is not set"), {"kind": "missing", "name": ""})

    # -- invalid -----------------------------------------------------------

    def test_invalid_value_for_environment_variable(self):
        problem = self.find("invalid value for environment variable PORT: 'abc'")
        self.assertEqual(problem, {"kind": "invalid", "name": "PORT"})

    def test_environment_variable_is_invalid(self):
        problem = self.find("environment variable LOG_LEVEL has an invalid value")
        self.assertEqual(problem, {"kind": "invalid", "name": "LOG_LEVEL"})

    # -- no false alarms and no crashes -------------------------------------

    def test_unrelated_errors_are_not_reported(self):
        for text in ("Error: config.txt not found", "connection refused", "Segmentation fault", "App is running"):
            self.assertIsNone(self.find(text), text)

    def test_empty_and_none_text_do_not_crash(self):
        self.assertIsNone(self.find(""))
        self.assertIsNone(self.find(None))

    def test_very_long_name_is_not_trusted(self):
        self.assertIsNone(self.find("KeyError: '" + "A" * 200 + "'"))

    def test_huge_log_is_handled_quickly(self):
        text = ("INFO starting worker\n" * 50000) + "environment variable TOKEN is not set"
        self.assertEqual(self.find(text), {"kind": "missing", "name": "TOKEN"})

    # -- the finding shown to the user ---------------------------------------

    def test_finding_for_missing_variable(self):
        evidence = make_evidence(logs="KeyError: 'DATABASE_URL'")
        findings = rules.check_environment(evidence)

        self.assertEqual(len(findings), 1)
        self.assertIn("DATABASE_URL", findings[0]["cause"])
        self.assertIn("-e DATABASE_URL=value", findings[0]["fix"])

    def test_finding_for_invalid_variable(self):
        evidence = make_evidence(logs="invalid value for environment variable PORT")
        findings = rules.check_environment(evidence)

        self.assertIn("PORT", findings[0]["cause"])
        self.assertIn("cannot accept", findings[0]["cause"])

    def test_suggested_command_leaves_the_value_to_the_user(self):
        command = rules.check_environment(make_evidence(logs="KeyError: 'DATABASE_URL'"))[0]["command"]

        self.assertIn("docker run -d --name web-fixed -e DATABASE_URL='<value>'", command)

    def test_suggested_command_lists_names_only_never_values(self):
        findings = rules.check_environment(make_evidence(logs="environment variable is not set"))

        # "cut -d= -f1" keeps only what is before the "=", so secrets are not printed.
        self.assertIn("cut -d= -f1", findings[0]["command"])

    def test_container_name_is_quoted_in_the_command(self):
        evidence = make_evidence(name="a; rm -rf x", logs="KeyError: 'DATABASE_URL'")
        command = rules.check_environment(evidence)[0]["command"]

        self.assertIn("'a; rm -rf x-fixed'", command)

    def test_check_survives_missing_or_none_fields(self):
        self.assertEqual(rules.check_environment({}), [])
        self.assertEqual(rules.check_environment({"logs": None, "error": None}), [])

    def test_diagnose_reports_it_and_not_the_generic_fallback(self):
        findings = rules.diagnose(make_evidence(logs="environment variable DATABASE_URL is not set"))

        self.assertIn("DATABASE_URL", causes(findings))
        self.assertFalse(any(finding.get("generic") for finding in findings))

    # -- recovery must not keep restarting it ---------------------------------

    def test_recovery_treats_it_as_permanent(self):
        evidence = make_evidence(logs="environment variable DATABASE_URL is not set")
        self.assertTrue(recovery.is_permanent("crashed", evidence))

    def test_recovery_still_restarts_an_unknown_crash(self):
        evidence = make_evidence(logs="something odd happened")
        self.assertFalse(recovery.is_permanent("crashed", evidence))



class ImagePullTests(unittest.TestCase):
    """Image pull failure."""

    # Real messages, as Docker prints them.
    NOT_FOUND = ("Error response from daemon: pull access denied for myorg/app, repository does not exist "
                 "or may require 'docker login': denied: requested access to the resource is denied")
    RESOLVE_NOT_FOUND = ('failed to resolve reference "docker.io/library/nginx:latestt": '
                         'docker.io/library/nginx:latestt: not found')
    TAG_MISSING = "manifest for nginx:nope not found: manifest unknown: manifest unknown"
    RATE_LIMIT = "toomanyrequests: You have reached your pull rate limit. You may increase the limit by authenticating"
    PLATFORM = "no matching manifest for linux/arm64/v8 in the manifest list entries"
    UNAUTHORIZED = ('Error response from daemon: Head "https://registry.example.com/v2/team/app/manifests/1": '
                    "unauthorized: authentication required")
    NETWORK = ('failed to resolve reference "ghcr.io/team/app:1": failed to do request: '
               'Head "https://ghcr.io/v2/team/app/manifests/1": dial tcp: lookup ghcr.io: no such host')

    def find(self, text, default=""):
        return rules.find_pull_failure(text, default)

    def test_kinds_and_image_names(self):
        cases = [
            (self.NOT_FOUND, "not_found", "myorg/app"),
            (self.RESOLVE_NOT_FOUND, "not_found", "docker.io/library/nginx:latestt"),
            (self.TAG_MISSING, "tag_missing", "nginx:nope"),
            (self.RATE_LIMIT, "rate_limit", ""),
            (self.UNAUTHORIZED, "denied", ""),
            (self.NETWORK, "network", "ghcr.io/team/app:1"),
        ]

        for text, kind, image in cases:
            result = self.find(text)
            self.assertIsNotNone(result, text)
            self.assertEqual(result["kind"], kind, text)
            self.assertEqual(result["image"], image, text)

    def test_platform_problem_uses_the_container_image_name(self):
        result = self.find(self.PLATFORM, default="myapp:1.0")
        self.assertEqual(result, {"kind": "platform", "image": "myapp:1.0"})

    def test_message_seen_in_a_real_docker_run(self):
        # The exact text Docker printed for an unreachable registry.
        text = ('Error response from daemon: failed to resolve reference "localhost:1/none:v0": failed to do request: '
                'Head "https://localhost:1/v2/none/manifests/v0": dial tcp 127.0.0.1:1: connect: connection refused')
        result = self.find(text)

        self.assertEqual(result, {"kind": "network", "image": "localhost:1/none:v0"})

    def test_an_app_that_cannot_reach_the_network_is_not_a_pull_failure(self):
        # "connection refused" and "no such host" alone are an app problem, not an image problem.
        for text in ("connection refused", "dial tcp: lookup db: no such host", "i/o timeout"):
            self.assertIsNone(self.find(text), text)

    def test_unrelated_text_empty_and_none(self):
        self.assertIsNone(self.find("App is running"))
        self.assertIsNone(self.find(""))
        self.assertIsNone(self.find(None))

    def test_unknown_reason_still_reports_the_pull_error(self):
        result = self.find("error pulling image: something strange happened", default="myapp:1.0")
        self.assertEqual(result["kind"], "unknown")

    def test_finding_text_for_every_kind(self):
        # Every kind must produce one finding with a cause, a fix and a pull/login command.
        texts = [self.NOT_FOUND, self.TAG_MISSING, self.RATE_LIMIT, self.PLATFORM, self.UNAUTHORIZED,
                 self.NETWORK, "error pulling image: strange"]

        for text in texts:
            findings = rules.check_image_pull(make_evidence(status="created", image="myapp:1.0", error=text))

            self.assertEqual(len(findings), 1, text)
            self.assertNotEqual(findings[0]["cause"], "", text)
            self.assertNotEqual(findings[0]["fix"], "", text)
            self.assertTrue(findings[0]["command"].startswith("docker "), text)

    def test_pull_command_quotes_a_strange_image_name(self):
        text = "manifest for evil;rm:1 not found: manifest unknown"
        command = rules.check_image_pull(make_evidence(error=text))[0]["command"]

        self.assertEqual(command, "docker pull 'evil;rm:1'")

    def test_check_survives_missing_or_none_fields(self):
        self.assertEqual(rules.check_image_pull({}), [])
        self.assertEqual(rules.check_image_pull({"logs": None, "error": None, "image": None}), [])

    def test_diagnose_explains_a_container_that_never_started(self):
        evidence = make_evidence(status="created", exit_code=0, error=self.NOT_FOUND)
        findings = rules.diagnose(evidence)

        self.assertIn("myorg/app", causes(findings))
        self.assertFalse(any(finding.get("generic") for finding in findings))

    def test_recovery_does_not_retry_permanent_pull_errors(self):
        for text in (self.NOT_FOUND, self.TAG_MISSING, self.UNAUTHORIZED, self.PLATFORM):
            self.assertTrue(recovery.is_permanent("crashed", make_evidence(error=text)), text)

    def test_recovery_may_retry_temporary_pull_errors(self):
        for text in (self.NETWORK, self.RATE_LIMIT):
            self.assertFalse(recovery.is_permanent("crashed", make_evidence(error=text)), text)



class ExitCodeTests(unittest.TestCase):
    """Exit codes 143, 1 and 2."""

    def diagnose(self, **changes):
        return rules.diagnose(make_evidence(**changes))

    # -- 143 ---------------------------------------------------------------

    def test_143_is_explained_as_a_stop_request_not_a_crash(self):
        findings = self.diagnose(exit_code=143)
        text = causes(findings)

        self.assertIn("SIGTERM", text)
        self.assertIn("not a crash", text)
        self.assertFalse(any(finding.get("generic") for finding in findings))

    def test_143_suggests_looking_at_docker_events(self):
        command = self.diagnose(exit_code=143, name="web")[0]["command"]

        self.assertEqual(command, "docker events --since 1h --until 0s --filter container=web")

    def test_143_container_name_is_quoted(self):
        command = self.diagnose(exit_code=143, name="a b; x")[0]["command"]

        self.assertIn("'a b; x'", command)

    def test_143_with_oom_is_not_called_a_stop_request(self):
        findings = self.diagnose(exit_code=143, oom_killed=True)

        self.assertNotIn("SIGTERM", causes(findings))

    # -- 1 -----------------------------------------------------------------

    def test_exit_1_quotes_the_last_log_line(self):
        findings = self.diagnose(exit_code=1, logs="starting...\nloading config\nError: cannot open database\n")

        self.assertEqual(len(findings), 1)
        self.assertIn("exit code 1", findings[0]["cause"])
        self.assertIn("Error: cannot open database", findings[0]["cause"])
        self.assertEqual(findings[0]["command"], "docker logs --tail 50 web")

    def test_exit_1_without_logs_says_so(self):
        finding = self.diagnose(exit_code=1, logs="")[0]

        self.assertIn("wrote nothing to its logs", finding["cause"])
        self.assertIn("stdout", finding["fix"])

    def test_exit_1_is_generic_so_better_explanations_replace_it(self):
        self.assertTrue(self.diagnose(exit_code=1, logs="boom")[0]["generic"])

    def test_exit_1_with_a_specific_cause_has_no_generic_finding(self):
        findings = self.diagnose(exit_code=1, logs="Error: environment variable TOKEN is not set")

        self.assertIn("TOKEN", causes(findings))
        self.assertNotIn("general 'something went wrong'", causes(findings))

    # -- 2 -----------------------------------------------------------------

    def test_exit_2_is_explained_as_wrong_usage(self):
        findings = self.diagnose(exit_code=2, logs="usage: app.py [-h] --port PORT\napp.py: error: the following arguments are required: --port")

        self.assertEqual(len(findings), 1)
        self.assertIn("exit code 2", findings[0]["cause"])
        self.assertIn("arguments", findings[0]["cause"])
        self.assertIn("--port", findings[0]["cause"])
        self.assertTrue(findings[0]["generic"])

    def test_exit_2_without_logs_still_explains(self):
        finding = self.diagnose(exit_code=2, logs="")[0]

        self.assertIn("used wrongly", finding["cause"])
        self.assertNotIn("last log line", finding["cause"])

    # -- other codes keep the old behaviour ---------------------------------

    def test_other_unknown_exit_code_keeps_the_old_message(self):
        finding = self.diagnose(exit_code=42)[0]

        self.assertIn("exit code 42", finding["cause"])
        self.assertIn("not a known pattern", finding["cause"])

    def test_docker_start_error_keeps_the_old_message(self):
        finding = self.diagnose(exit_code=1, error="some new docker error")[0]

        self.assertEqual(finding["cause"], "Docker could not start the container.")

    def test_known_exit_codes_still_work(self):
        self.assertIn("does not exist", causes(self.diagnose(exit_code=127)))
        self.assertIn("not allowed to run", causes(self.diagnose(exit_code=126)))
        self.assertIn("force-killed", causes(self.diagnose(exit_code=137)))


class LastLogLineTests(unittest.TestCase):
    """The helper that picks the last useful log line."""

    def test_skips_blank_lines_at_the_end(self):
        self.assertEqual(rules.last_log_line("a\nreal error\n\n   \n"), "real error")

    def test_removes_colour_codes(self):
        self.assertEqual(rules.last_log_line("\x1b[31mERROR\x1b[0m: failed"), "ERROR: failed")

    def test_shortens_a_very_long_line(self):
        line = rules.last_log_line("x" * 5000)

        self.assertEqual(len(line), rules.MAX_LOG_LINE)
        self.assertTrue(line.endswith("..."))

    def test_empty_none_and_only_blank_lines(self):
        self.assertEqual(rules.last_log_line(""), "")
        self.assertEqual(rules.last_log_line(None), "")
        self.assertEqual(rules.last_log_line("\n  \n\t\n"), "")

    def test_a_single_line_without_newline(self):
        self.assertEqual(rules.last_log_line("only line"), "only line")


class HealthCheckAdviceTest(unittest.TestCase):
    def advice(self, command, exit_code=1, output=""):
        return rules.explain_health_check("web", {"command": command, "exit_code": exit_code, "output": output})

    def test_check_that_can_never_pass(self):
        finding = self.advice("exit 1")
        self.assertIn("can never pass", finding["fix"])
        self.assertEqual(finding["command"], "")

    def test_missing_program(self):
        finding = self.advice("curl -f localhost", 127, "sh: curl: not found")
        self.assertIn("does not have", finding["fix"])
        self.assertEqual(finding["command"], "docker exec web sh -c 'curl -f localhost'")

    def test_nothing_listening(self):
        finding = self.advice("wget localhost:81", 1, "wget: can't connect to remote host: Connection refused")
        self.assertIn("port", finding["fix"])

    def test_secrets_are_hidden(self):
        finding = self.advice("check --password=hunter2")
        self.assertNotIn("hunter2", finding["cause"] + finding["command"])


if __name__ == "__main__":
    unittest.main()


class MissingProgramTests(unittest.TestCase):
    """'executable file not found': say which program is missing and how to add it."""

    # The real message Docker printed for `docker run` of an image without Python.
    DOCKER = ('failed to create task for container: failed to create shim task: OCI runtime create failed: '
              'runc create failed: unable to start container process: error during container init: '
              'exec: "python": executable file not found in $PATH')

    def diagnose(self, **changes):
        base = {"status": "created", "exit_code": 127, "error": self.DOCKER, "image": "test1"}
        base.update(changes)
        return rules.diagnose(make_evidence(**base))

    def test_python_is_named_and_the_dockerfile_fix_is_given(self):
        findings = self.diagnose()
        first = findings[0]
        self.assertIn("no 'python' program", first["cause"])
        for expected in ("FROM python:3.12-slim", "apt-get install", "apk add --no-cache python3", "python3"):
            self.assertIn(expected, first["fix"])
        self.assertIn("not inside the running container", first["fix"])
        self.assertEqual(first["command"],
                         "docker run --rm --entrypoint sh test1 -c 'command -v python python3 || echo \"not installed\"'")

    def test_the_vague_exit_127_message_is_not_repeated(self):
        causes_text = causes(self.diagnose())
        self.assertNotIn("does not exist inside the image", causes_text)

    def test_exit_127_without_a_clear_message_still_gets_the_general_help(self):
        findings = rules.diagnose(make_evidence(exit_code=127, logs="something odd"))
        self.assertIn("does not exist inside the image", causes(findings))

    def test_shell_style_messages(self):
        for logs in ("/bin/sh: 1: node: not found", "sh: node: not found", "bash: node: command not found",
                     "/bin/sh: node: not found"):
            findings = rules.diagnose(make_evidence(exit_code=127, logs=logs))
            self.assertIn("no 'node' program", findings[0]["cause"], logs)
            self.assertIn("FROM node:20-slim", findings[0]["fix"])
            self.assertIn("command -v node nodejs", findings[0]["command"])

    def test_an_unknown_program_gets_general_install_advice(self):
        findings = self.diagnose(error='exec: "mytool": executable file not found in $PATH')
        self.assertIn("no 'mytool' program", findings[0]["cause"])
        self.assertIn("install 'mytool'", findings[0]["fix"])
        self.assertIn("command -v mytool ||", findings[0]["command"])

    def test_alpine_and_debian_advice_are_both_given(self):
        fix = self.diagnose()[0]["fix"]
        self.assertIn("Debian/Ubuntu", fix)
        self.assertIn("Alpine", fix)

    def test_a_hostile_program_name_never_reaches_the_advice(self):
        for name in ("x; rm -rf /", "$(reboot)", "a b", "`id`", "../../bin/sh", "x\\ny", "-rf", ""):
            text = 'exec: "' + name + '": executable file not found in $PATH'
            self.assertIsNone(rules.find_missing_program(text), name)
            findings = rules.diagnose(make_evidence(status="created", exit_code=127, error=text))
            self.assertNotIn("no '", causes(findings), name)
            for finding in findings:
                self.assertNotIn("rm -rf", finding["command"])

    def test_the_image_name_is_quoted_in_the_command(self):
        findings = self.diagnose(image="evil'; reboot; echo '")
        command = findings[0]["command"]
        self.assertTrue(command.startswith("docker run --rm --entrypoint sh "))
        self.assertNotIn("sh evil'; reboot", command)
        self.assertEqual(len(__import__("shlex").split(command)), 8)    # still exactly one image argument

    def test_a_missing_image_name_does_not_break_it(self):
        findings = self.diagnose(image=None)
        self.assertIn("IMAGE", findings[0]["command"])

    def test_python3_alone_is_not_confused_with_python(self):
        findings = self.diagnose(error='exec: "python3": executable file not found in $PATH')
        self.assertIn("no 'python3' program", findings[0]["cause"])
        self.assertNotIn("change the command to python3", findings[0]["fix"])

    def test_the_decision_is_still_to_ask_a_human(self):
        ev = make_evidence(status="created", exit_code=127, error=self.DOCKER, image="test1")
        decision = recovery.decide("failed to start", ev, [], {"memory": 0, "restart_policy": "no", "image_id": "sha256:a"},
                                   None, [])
        self.assertEqual(decision["action"], "give_up")


class MissingProgramHintTests(unittest.TestCase):
    """Typos get a "did you mean" hint; the old tip about option order is kept."""

    def fix_for(self, program):
        text = 'exec: "' + program + '": executable file not found in $PATH'
        return rules.diagnose(make_evidence(status="created", exit_code=127, error=text))[0]["fix"]

    def test_close_typos_are_corrected(self):
        self.assertIn("Did you mean 'sh'?", self.fix_for("shh"))
        self.assertIn("Did you mean 'python'?", self.fix_for("pyhton"))
        self.assertIn("Did you mean 'node'?", self.fix_for("nod"))

    def test_a_typo_gets_short_advice_without_install_instructions(self):
        fix = self.fix_for("shh")
        self.assertNotIn("apt-get", fix)
        self.assertNotIn("FROM ", fix)
        self.assertIn("must come BEFORE the image name", fix)

    def test_real_programs_and_unrelated_names_are_not_corrected(self):
        self.assertIsNone(rules.suggest_program("python"))
        self.assertIsNone(rules.suggest_program("sh"))
        self.assertIsNone(rules.suggest_program("no-such-command"))
        self.assertIsNone(rules.suggest_program("zzzzzz"))
        self.assertNotIn("Did you mean", self.fix_for("python"))

    def test_the_option_order_tip_is_given_for_unknown_programs(self):
        fix = self.fix_for("no-such-command")
        self.assertIn("must come BEFORE the image name", fix)
        self.assertIn("docker run ... IMAGE no-such-command", fix)
