"""
Recovery: after a diagnosis, decide() (pure logic) picks the action (restart, raise_memory, rollback, retry_pull, fix_command,
suggest_image or give_up to a human) and RecoveryManager runs it with Ansible and sends the alerts: failed,
failed again, recovered, cannot recover. See docs/DETAILS.md for the table of causes and actions.
"""

import os
import queue
import threading
from datetime import datetime, timedelta

from sentinel.diagnosis import changes, dependencies, rules
from sentinel.monitoring import collector, tracker
from sentinel.recovery import archive, imagematch, imagesearch, preflight, repairs
from sentinel.storage import store


MAX_ATTEMPTS = 3
MAX_MEMORY_RAISES = 2
MAX_PULL_RETRIES = 2
# Pull failures that waiting cannot fix, but a nearby real image might.
SUGGEST_PULL_KINDS = ("not_found", "tag_missing")
MEMORY_FACTOR = 1.5
# Roll back only when the failing version is more than this many percent like the last good one.
ROLLBACK_MATCH = int(os.environ.get("SENTINEL_ROLLBACK_MATCH") or 60)
# The stricter limit when the log reports a missing or invalid environment variable.
ROLLBACK_MATCH_ENV = int(os.environ.get("SENTINEL_ROLLBACK_MATCH_ENV") or 80)
# How long a test copy must run before a repaired start command is trusted.
REPAIR_TEST_SECONDS = 10
# Same stability window as the tracker uses for "good" (SENTINEL_STABLE_SECONDS).
RECOVERED_AFTER = tracker.GOOD_AFTER_SECONDS
# A failure within this time of the previous one belongs to the same incident
# ("failed again", attempts keep counting). Later failures start a new incident.
# SENTINEL_INCIDENT_MINUTES shortens it, e.g. for a live demo.
INCIDENT_WINDOW = timedelta(minutes=float(os.environ.get("SENTINEL_INCIDENT_MINUTES") or 10))
MUTE_AFTER_GIVE_UP = timedelta(minutes=30)

# More than CRASH_THRESHOLD crashes within CRASH_PERIOD: stop repairing and tell the owner at once,
# because each crash alone would look like a new incident.
CRASH_THRESHOLD = int(os.environ.get("SENTINEL_CRASH_THRESHOLD") or 5)
CRASH_PERIOD = timedelta(minutes=float(os.environ.get("SENTINEL_CRASH_PERIOD_MINUTES") or 60))

AUTO_RESTART_POLICIES = ("always", "unless-stopped", "on-failure")

# Error text that a restart can never fix: the image or the settings are wrong.
PERMANENT_PATTERNS = [
    "port is already allocated",
    "address already in use",
    "exec format error",
    "modulenotfounderror",
    "cannot find module",
    "permission denied",
    "no such file or directory",
    "file not found",
    "command not found",
]

PERMANENT_EXIT_CODES = (126, 127, 139)

# Changes the user made to the container settings. Rolling back the image
# does not undo these, and Sentinel cannot guess the right value.
SETTING_PREFIXES = ("env.", "mount.", "port.", "network.", "limit.cpus")


def recent_crashes(crash_times, now, period=None):
    """
    The crash times that fall inside the period ending now (pure logic).
    """
    period = CRASH_PERIOD if period is None else period
    return [time for time in crash_times if now - time <= period]


def over_threshold(crash_times, now, threshold=None, period=None):
    threshold = CRASH_THRESHOLD if threshold is None else threshold
    return len(recent_crashes(crash_times, now, period)) > threshold


def minutes_text(delta):
    minutes = delta.total_seconds() / 60
    return str(int(minutes)) if minutes == int(minutes) else str(round(minutes, 1))


def plan(action, reason, **extra):
    result = {"action": action, "reason": reason}
    result.update(extra)
    return result


def label(action):
    return {
        "restart": "restart the container",
        "raise_memory": "raise the memory limit",
        "rollback": "roll back to the last good image",
        "retry_pull": "pull the image again",
        "suggest_image": "suggest a nearby image",
        "blocked_by_dependency": "wait for the service it depends on",
        "fix_command": "fix the start command",
    }.get(action, action)


def image_was_rebuilt(differences):
    for difference in differences:
        if difference["key"] == "image.id" or difference["key"].startswith("build: "):
            return True
    return False


def is_setting_change(difference):
    return difference["key"].startswith(SETTING_PREFIXES) and not difference.get("from_image")


def normalize_image(name):
    """
    Writes an image name in one standard form so two spellings of the same
    image compare equal:  "nginx", "library/nginx:latest" and
    "docker.io/library/nginx:latest"  ->  "nginx:latest".
    """
    name = (name or "").strip().lower().split("@")[0]

    if name == "":
        return ""

    for prefix in ("docker.io/", "index.docker.io/", "registry-1.docker.io/"):
        if name.startswith(prefix):
            name = name[len(prefix):]

    if name.startswith("library/"):
        name = name[len("library/"):]

    # No tag after the last "/" means Docker uses "latest". (A colon before
    # the last "/" belongs to a registry port, like localhost:5000/app.)
    if ":" not in name.rsplit("/", 1)[-1]:
        name += ":latest"

    return name


def same_image(first, second):
    """
    True if both names are the same image. Two empty names are not "the
    same": there is nothing to compare.
    """
    first = normalize_image(first)

    return first != "" and first == normalize_image(second)


def is_permanent(trigger, evidence):
    if trigger == "failed to start":
        return True
    if evidence["exit_code"] in PERMANENT_EXIT_CODES:
        return True
    text = (evidence["logs"] + " " + evidence["error"]).lower()
    for pattern in PERMANENT_PATTERNS:
        if pattern in text:
            return True

    # A missing or invalid environment variable stays missing after a
    # restart, so restarting can never fix it. The original upper/lower case
    # text is used here, because variable names are case-sensitive.
    if rules.find_env_problem(rules.get_text(evidence)) is not None:
        return True

    # Same for an image that cannot be pulled because its name, tag, login
    # or CPU type is wrong. A network error or a rate limit is temporary, so
    # for those a restart may still work.
    pull_failure = rules.find_pull_failure(rules.get_text(evidence))
    if pull_failure is not None and pull_failure["kind"] in rules.PERMANENT_PULL_KINDS:
        return True

    return False


def variable_problem(problem):
    """The report line for a missing or invalid environment variable."""
    name = problem["name"] or "(the log does not name it)"
    if problem["kind"] == "missing":
        return "Missing environment variable: " + name + ". Please check that it exists and has a value."
    return "Invalid environment variable: " + name + ". Please check its value."


def different_app(match, evidence):
    """The report line when the failing version is too unlike the last good one to roll back."""
    text = ("The new image looks like a different app: its Dockerfile matches the last good one by " + str(match) + "% (a "
            "rollback needs more than " + str(ROLLBACK_MATCH) + "%). Nothing was rolled back; fix the error in "
            "the new image and rebuild.")
    problem = rules.find_env_problem(rules.get_text(evidence))
    return text if problem is None else variable_problem(problem) + " " + text


def decide(trigger, evidence, differences, container, good_image_id, tried, dependency=None, match=None):
    """
    Choose the recovery action from the trigger, evidence, ranked changes, container, last good image, the actions already
    tried and `dependency` (a down service it depends on, or None). Returns {"action", "reason", ...extra}: restart, raise_memory,
    rollback, retry_pull, suggest_image, blocked_by_dependency, wait or give_up.
    """
    if len(tried) >= MAX_ATTEMPTS:
        return plan("give_up", "Tried " + str(len(tried)) + " times (" + ", ".join(label(a) for a in tried) +
                    ") and it still fails.")

    # 0. A service it depends on is down: restarting this one cannot help, the dependency is the problem.
    if dependency is not None and not evidence["oom_killed"]:
        return plan("blocked_by_dependency", "It depends on '" + dependency["service"] + "', which " + dependency["reason"] +
                    ". Restarting it cannot help until '" + dependency["service"] + "' works.", dependency=dependency)

    # 1. Out of memory -> more memory.
    if evidence["oom_killed"] or trigger == "process killed (OOM)":
        limit = container["memory"]
        if limit <= 0:
            if "restart" in tried:
                return plan("give_up", "It ran out of memory without a memory limit, so the whole machine "
                            "is short of memory. Restarting did not help.")
            return plan("restart", "It ran out of memory without a memory limit (the machine was short of "
                        "memory). A restart frees the memory.")
        if tried.count("raise_memory") >= MAX_MEMORY_RAISES:
            return plan("give_up", "It still runs out of memory after the limit was raised " +
                        str(MAX_MEMORY_RAISES) + " times. This looks like a memory leak in the app.")
        new_limit = int(limit * MEMORY_FACTOR)
        new_limit = (new_limit // (1024 * 1024)) * 1024 * 1024
        return plan("raise_memory", "It was killed for using more than its " + str(limit // (1024 * 1024)) +
                    " MB memory limit. Raising it to " + str(new_limit // (1024 * 1024)) + " MB.",
                    memory=new_limit)

    top = differences[0] if differences else None
    can_roll_back = (good_image_id is not None and good_image_id != container["image_id"]
                     and image_was_rebuilt(differences))
    unused = "rollback" not in tried and not (top and is_setting_change(top))

    # 2. Similarity is checked first: a different app is only reported.
    if can_roll_back and unused and match is not None and match <= ROLLBACK_MATCH:
        return plan("give_up", different_app(match, evidence))

    # 3. A missing or wrong variable: roll back only a very similar version, otherwise report.
    problem = rules.find_env_problem(rules.get_text(evidence))
    if problem is not None:
        report = variable_problem(problem)
        if can_roll_back and unused and match is not None and match > ROLLBACK_MATCH_ENV:
            return plan("rollback", report + " Its Dockerfile is " + str(match) + "% like the last good one, so it "
                        "is rolled back.", image=good_image_id)
        if can_roll_back and match is not None and match <= ROLLBACK_MATCH_ENV:
            report += (" Nothing was rolled back: its Dockerfile is " + str(match) + "% like the last good one and "
                       "needs more than " + str(ROLLBACK_MATCH_ENV) + "%.")
        return plan("give_up", report)

    # A new image build broke it -> roll back to the image that worked.
    if can_roll_back and unused:
        cause = changes.describe(top) if top else "The image changed."
        return plan("rollback", "It worked with the previous image. Most likely cause: " + cause,
                    image=good_image_id)

    # 3. The user changed a setting -> only a human knows the right value.
    if top is not None and is_setting_change(top):
        return plan("give_up", "A container setting changed since it last worked: " + changes.describe(top) +
                    " Sentinel cannot safely guess the right value.")

    # 3b. The image could not be downloaded for a temporary reason (registry unreachable, rate limit):
    #     pull again after a pause. Checked before the "permanent" test, because a failed pull means the
    #     container never started ("failed to start").
    pull = rules.find_pull_failure(rules.get_text(evidence), evidence.get("image") or "")

    if pull is not None and pull["kind"] in rules.RETRYABLE_PULL_KINDS:
        image = evidence.get("image") or ""

        if image == "" or image.startswith("sha256:"):
            return plan("give_up", "The image could not be downloaded, but the container was started from an "
                        "image ID, so there is no image name to pull again.")

        # The failing pull must be this container's own image. Pulling a
        # different image would not fix it.
        if pull["image"] != "" and not same_image(pull["image"], image):
            return plan("give_up", "The failed download is for the image " + pull["image"] +
                        ", not for this container's image (" + image + "), so pulling again would not fix it.")

        if tried.count("retry_pull") >= MAX_PULL_RETRIES:
            return plan("give_up", "Pulling the image again " + str(MAX_PULL_RETRIES) +
                        " times did not help. The registry or the network is down for longer than a short wait.")

        what = "the registry refused the download (rate limit)" if pull["kind"] == "rate_limit" \
            else "the registry could not be reached"

        return plan("retry_pull", "The image " + image + " could not be downloaded: " + what +
                    ". That is usually temporary, so Sentinel will pull it again (up to 3 tries, 15 s apart) "
                    "and start the container.")

    # 3c. The image name or tag does not exist (usually a typo). Waiting cannot fix it,
    #     but Sentinel can look for the nearest real images and let the owner choose.
    #     Nothing is changed here: this only decides to look.
    if pull is not None and pull["kind"] in SUGGEST_PULL_KINDS:
        image = evidence.get("image") or ""

        if image == "" or image.startswith("sha256:"):
            return plan("give_up", "The image could not be downloaded, but the container was started from an "
                        "image ID, so there is no image name to look for.")

        if pull["image"] != "" and not imagematch.same_repository(pull["image"], image):
            return plan("give_up", "The failed download is for the image " + pull["image"] +
                        ", not for this container's image (" + image + "), so a different image would not fix it.")

        registry = imagematch.split_reference(image)["registry"]
        if registry:
            return plan("give_up", "The image " + image + " is on " + registry + ". Sentinel can only look for "
                        "similar images on Docker Hub, so check the name and your login for that registry yourself.")

        if "suggest_image" in tried:
            return plan("give_up", "Similar images were already suggested for this container. "
                        "A human has to choose one.")

        what = "its tag (version) does not exist" if pull["kind"] == "tag_missing" else \
            "no image with that name was found (a spelling mistake, or a private image)"
        return plan("suggest_image", "The image " + image + " cannot be pulled: " + what + ". Sentinel will look "
                    "for the nearest real images and test them. Nothing is changed until you choose one.", image=image)

    # 4. Errors a restart can never fix.
    if is_permanent(trigger, evidence):
        return plan("give_up", "Restarting will not fix this: the image or its settings are wrong "
                    "(see the cause and fix below).")

    if trigger == "restart loop" or evidence["restart_count"] > 3:
        return plan("give_up", "It is stuck in a crash loop (" + str(evidence["restart_count"]) +
                    " restarts). Restarting again will not help.")

    # 5. Docker's own restart policy already restarts it.
    if container["restart_policy"] in AUTO_RESTART_POLICIES and trigger == "crashed":
        return plan("wait", "Docker's restart policy (" + container["restart_policy"] +
                    ") restarts it automatically. Watching whether that works.")

    # 6. Temporary problem -> restart.
    if tried.count("restart") >= 2:
        return plan("give_up", "Restarted twice and it failed again each time.")

    text = (evidence["logs"] + " " + evidence["error"]).lower()
    if "connection refused" in text:
        reason = "It could not reach a service it needs. That service may just not have been ready - restarting."
    elif trigger == "unhealthy":
        reason = "Its health check keeps failing - restarting it."
    elif top is None:
        reason = "Nothing changed since it last worked, so this looks temporary - restarting."
    else:
        reason = "No known permanent cause found - restarting."
    return plan("restart", reason)


def worked_since(evidence, moment, *, host_id="local"):
    """True when a run of this app that started after `moment` worked."""
    good, _ = tracker.load_runs(evidence, host_id=host_id)
    return good is not None and datetime.fromisoformat(good["taken_at"]) > moment


class Incident:
    """
    One container that failed, and what Sentinel did about it.
    """

    def __init__(self, name):
        self.name = name
        self.version = None         # image and command expected to run (collector.version_of)
        self.tried = []
        self.last_failure = None
        self.action_at = None
        self.waiting = False
        self.recovered_at = None
        self.gave_up_at = None
        self.kept = None            # name of the failed container kept for debugging after a rollback


class RecoveryManager:
    """
    Receives every diagnosed failure, decides, runs Ansible, notifies.
    """

    def __init__(self, notifier, printer, enabled=True, *, host_id="local", host_name=None,
                 expected_engine=None, docker_host=None, docker_factory=None):
        self.notifier = notifier
        self.printer = printer
        self.enabled = enabled
        self.host_id = host_id
        self.host_name = host_name or ""
        self.expected_engine = expected_engine or ""
        self.docker_host = docker_host
        self.docker_factory = docker_factory
        self.active_host = docker_host
        self.active_client = None
        self.endpoint_lock = threading.Lock()
        self.incidents = {}
        self.crash_times = {}      # (name, version) -> times it failed (within CRASH_PERIOD)
        self.lock = threading.Lock()
        self.jobs = queue.Queue()
        self.client = None
        self.stop_event = threading.Event()     # set by stop(): the worker thread ends

    def set_endpoint(self, docker_host, client):
        """Attach or clear the active Docker endpoint (used by SSH watchers on reconnect)."""
        with self.endpoint_lock:
            self.active_host = docker_host
            self.active_client = client
            self.docker_host = docker_host
            self.client = client

    def target_matches(self, client):
        """Verify that a remote Docker client still points to the expected Engine ID."""
        if not self.expected_engine:
            return self.host_id == "local"
        if client is None:
            return False
        try:
            return client.info().get("ID") == self.expected_engine
        except Exception:
            return False

    def notify(self, container, kind, title, lines):
        if self.host_name:
            title = "[" + self.host_name + "] " + title
        self.notifier.notify(kind, title, lines, container=container)

    def record(self, container, action, result, attempt=0, detail=""):
        """
        Save what Sentinel did to the database, so the interface can show the
        recovery history. A database problem must never stop a recovery, so
        errors are only printed.
        """
        try:
            store.save_action(container, action, result, attempt, detail, host_id=self.host_id)
        except Exception as error:
            self.printer("[recovery] could not save the action history: " + str(error))

    # -- called from the watching threads ---------------------------------

    def start(self):
        """
        Start the background worker that handles queued failures.
        """
        self.stop_event.clear()
        thread = threading.Thread(target=self.work, daemon=True)
        thread.start()

    def stop(self):
        """
        Ask the worker to end. A job that is running finishes first.
        """
        self.stop_event.set()

    def on_failure(self, trigger, evidence, findings):
        self.jobs.put((trigger, evidence, findings))

    def on_tick(self, client):
        """
        Called every few seconds: confirm recoveries.
        """
        if not self.target_matches(client):
            return
        with self.lock:
            waiting = [incident for incident in self.incidents.values() if incident.waiting]

        for incident in waiting:
            if self.is_running_well(client, incident):
                with self.lock:
                    incident.waiting = False
                    incident.recovered_at = datetime.now()
                how = label(incident.tried[-1]) + " (Ansible)" if incident.tried else "Docker's restart policy"
                self.record(incident.name, incident.tried[-1] if incident.tried else "incident", "recovered",
                            len(incident.tried), "Running fine for " + str(RECOVERED_AFTER) + " s after: " + how + ".")
                lines = ["It has been running fine for " + str(RECOVERED_AFTER) + " s after: " + how + "."]
                if incident.kept:
                    lines.append("The failed container was kept for debugging as '" + incident.kept +
                                 "'. Look inside: docker logs " + incident.kept +
                                 "   (remove it when done: docker rm " + incident.kept + ")")
                self.notify(incident.name, "recovered", incident.name + " recovered", lines)

    # -- background worker --------------------------------------------------

    def work(self):
        import docker

        if self.host_id == "local":
            self.client = self.docker_factory() if self.docker_factory else docker.from_env()
        while not self.stop_event.is_set():
            if self.host_id != "local":
                with self.endpoint_lock:
                    docker_host, client = self.active_host, self.active_client
                if not docker_host or client is None:
                    self.stop_event.wait(0.5)
                    continue
                self.docker_host = docker_host
                self.client = client
            try:
                trigger, evidence, findings = self.jobs.get(timeout=1)
            except queue.Empty:
                continue        # nothing to do: look at stop_event again
            if self.host_id != "local":
                with self.endpoint_lock:
                    docker_host, client = self.active_host, self.active_client
                if not docker_host or client is None:
                    self.jobs.put((trigger, evidence, findings))
                    self.stop_event.wait(0.5)
                    continue
                self.docker_host = docker_host
                self.client = client
            try:
                self.handle(trigger, evidence, findings)
            except Exception as error:  # never let one failure stop recovery
                self.printer("[recovery] error while handling " + evidence["name"] + ": " + str(error))

    def get_incident(self, name, now):
        with self.lock:
            incident = self.incidents.get(name)
            if incident is not None and incident.last_failure is not None:
                if now - incident.last_failure > INCIDENT_WINDOW:
                    incident = None
            if incident is None:
                incident = Incident(name)
                self.incidents[name] = incident
            return incident

    def handle(self, trigger, evidence, findings):
        from sentinel.recovery import automation

        now = datetime.now()
        name = evidence["name"]
        version = evidence.get("version", "")
        incident = self.get_incident(name, now)
        # A new image or command, or a good run since giving up: a new problem, not the one already handled.
        changed = version != "" and incident.version not in (None, "", version)
        if changed or incident.gave_up_at is not None and worked_since(evidence, incident.gave_up_at, host_id=self.host_id):
            with self.lock:
                incident = self.incidents[name] = Incident(name)
        incident.version = version

        failed_again = len(incident.tried) > 0 or incident.recovered_at is not None
        incident.last_failure = now
        incident.waiting = False

        with self.lock:
            times = recent_crashes(self.crash_times.get((name, version), []) + [now], now)
            self.crash_times[(name, version)] = times

        if incident.gave_up_at is not None and now - incident.gave_up_at < MUTE_AFTER_GIVE_UP:
            self.printer("[recovery] " + name + " failed again; already reported as needing a human.")
            return

        cause_lines = describe_findings(findings)

        if over_threshold(times, now):
            self.printer("[recovery] " + name + " crashed " + str(len(times)) + " times in " +
                         minutes_text(CRASH_PERIOD) + " min - over the threshold, stopping auto-recovery.")
            self.give_up(incident, trigger,
                         "It crashed " + str(len(times)) + " times in the last " + minutes_text(CRASH_PERIOD) +
                         " minutes (threshold: " + str(CRASH_THRESHOLD) + "). Repairing it again and again "
                         "only hides the problem, so auto-recovery is paused for this container.",
                         cause_lines, findings, headline=name + " is crashing too often")
            return
        attempt = len(incident.tried) + 1

        container = self.read_container(evidence["id"], name)
        if container is None:
            self.give_up(incident, trigger, "The container was removed, so it cannot be recovered "
                         "(was it started with --rm?).", cause_lines, findings)
            return

        docker_host = self.docker_host
        if self.host_id != "local" and (not docker_host or not self.target_matches(self.client)):
            self.give_up(incident, trigger, "Docker Engine identity changed or SSH tunnel unavailable.",
                         cause_lines, findings)
            return

        differences, good_image_id = tracker.change_analysis(evidence, host_id=self.host_id)
        if good_image_id is not None and not self.image_exists(good_image_id):
            good_image_id = None

        dependency = self.dependency_cause(container["attrs"])
        match = tracker.version_match(evidence, host_id=self.host_id)
        report_only = (dependency or rules.find_env_problem(rules.get_text(evidence)) is not None
                       or match is not None and match <= ROLLBACK_MATCH and good_image_id != container["info"]["image_id"]
                       and image_was_rebuilt(differences))
        decision = None if report_only else self.try_repair(container["attrs"], evidence, incident.tried)
        if decision is None:
            decision = decide(trigger, evidence, differences, container["info"], good_image_id, incident.tried,
                              dependency, match)
        action = decision["action"]

        kind = "failed_again" if failed_again else "failed"
        title = name + (" FAILED AGAIN after recovery" if failed_again else " " + trigger)

        if action == "give_up":
            self.give_up(incident, trigger, decision["reason"], cause_lines, findings, kind, title)
            return

        if action == "blocked_by_dependency":
            self.report_dependency(incident, trigger, container["attrs"], decision, cause_lines, kind, title)
            return

        if action == "suggest_image":
            self.suggest_images(incident, trigger, container["attrs"], decision, cause_lines, findings, kind, title)
            return

        if action == "wait":
            incident.waiting = True
            self.record(name, "incident", "suggested", 0, "No action needed. " + decision["reason"])
            self.notify(name, kind, title, cause_lines + ["Action: none needed. " + decision["reason"]])
            return

        if not self.enabled:
            self.record(name, action, "suggested", attempt, decision["reason"])
            self.notify(name, kind, title, cause_lines + [
                "Suggested action: " + label(action) + ". " + decision["reason"],
                "(Auto-recovery is off: sentinel watch --no-recover)",
            ])
            return

        self.notify(name, kind, title, cause_lines + [
            "Action " + str(attempt) + "/" + str(MAX_ATTEMPTS) + ": " + label(action) + " with Ansible.",
            decision["reason"],
        ])

        attrs = container["attrs"]
        if action == "restart":
            variables = automation.restart_vars(attrs)
        elif action == "raise_memory":
            variables = automation.raise_memory_vars(attrs, decision["memory"])
        elif action == "retry_pull":
            try:
                variables = automation.pull_retry_vars(attrs)
            except ValueError as error:
                self.give_up(incident, trigger, "Cannot pull the image again: " + str(error) + ".",
                             cause_lines, findings, kind, title)
                return
        elif action == "fix_command":
            variables = automation.fix_command_vars(attrs, self.image_config(attrs["Image"]),
                                                    decision["command"], decision["entrypoint"])
        else:
            image_config = self.image_config(attrs["Image"])
            variables = automation.rollback_vars(attrs, image_config, decision["image"])

        kept = None
        if action in ("rollback", "fix_command"):
            kept = self.keep_failed_container(name)
            incident.kept = kept["name"] if kept else None

        self.printer("[recovery] running Ansible playbook '" + automation.PLAYBOOKS[action] + "' for " + name + " ...")
        if self.host_id != "local":
            ok, output = automation.run_playbook(action, variables, docker_host=docker_host)
        else:
            ok, output = automation.run_playbook(action, variables)

        if not ok and kept is not None:
            self.printer("[recovery] " + action + " failed; " + archive.restore(self.client, kept))
            incident.kept = None

        incident.tried.append(action)
        # Our own action may have changed the image or command: that is still the same incident.
        incident.version = self.current_version(name)
        incident.action_at = datetime.now()

        detail = decision["reason"] if ok else last_line(output)
        if ok and incident.kept:
            detail += " The failed container was kept as " + incident.kept + "."
        self.record(name, action, "ok" if ok else "failed", attempt, detail)

        if ok and action == "fix_command":
            try:
                store.update_correction(name, host_id=self.host_id, applied=1, kept=incident.kept or "")
            except Exception as error:
                self.printer("[recovery] could not save the correction: " + str(error))

        if ok:
            incident.waiting = True
            self.printer("[recovery] playbook finished; waiting " + str(RECOVERED_AFTER) + " s to confirm " +
                         name + " is running fine.")
            return

        self.printer("[recovery] playbook FAILED:\n" + output)
        self.give_up(incident, trigger, "The Ansible playbook '" + action + "' failed: " +
                     last_line(output), cause_lines, findings, "failed_again", name + " recovery failed")

    def current_version(self, name):
        """The version now running under `name`, or None when it cannot be read."""
        try:
            return collector.version_of(self.client.containers.get(name).attrs)
        except Exception:
            return None

    def try_repair(self, attrs, evidence, tried):
        """
        Propose a fixed start command and prove it on a test copy. Returns a
        decision like decide() does, or None to let decide() handle it.
        Monitor-only mode never gets here with a test: it creates no containers.
        """
        if not self.enabled or "fix_command" in tried or len(tried) >= MAX_ATTEMPTS or evidence["oom_killed"]:
            return None
        config = attrs.get("Config") or {}
        if not repairs.command_is_broken(config, evidence):
            return None

        good, _ = tracker.load_runs(evidence, host_id=self.host_id)
        proposals = repairs.command_repairs(
            config, good["data"] if good else None, evidence,
            lambda directory: collector.list_files(self.client, evidence["id"], directory))

        for repair in proposals:
            if not self.works_on_a_copy(attrs, evidence["name"], repair):
                continue
            self.remember_correction(evidence["name"], attrs, repair)
            if not repair["trusted"]:
                return plan("give_up", repair["reason"] + " (a test copy worked). This is a guess, so nothing "
                            "was changed.")
            return plan("fix_command", repair["reason"] + " A test copy with that command worked.",
                        command=repair["command"], entrypoint=repair["entrypoint"])
        return None

    def dependency_cause(self, attrs):
        """
        For a Docker Compose container: the deepest service it depends on that is down (see dependencies.py), or None.
        Any problem reading the project means "no cause found"; it never stops a recovery.
        """
        labels = (attrs.get("Config") or {}).get("Labels") or {}
        project, service = labels.get("com.docker.compose.project"), labels.get("com.docker.compose.service")
        if not project or not service or self.client is None:
            return None
        try:
            found = self.client.containers.list(all=True, filters={"label": "com.docker.compose.project=" + project})
            summaries = {}
            for item in found:
                info = dependencies.summarize(item.attrs)
                known = summaries.get(info["service"])
                if info["service"] and (known is None or (dependencies.failure_of(info) and not dependencies.failure_of(known))):
                    summaries[info["service"]] = info
            return dependencies.find_root_cause(service, summaries)
        except Exception as error:
            self.printer("[recovery] could not check the services it depends on: " + str(error))
            return None

    def report_dependency(self, incident, trigger, attrs, decision, cause_lines, kind, title):
        """
        Tell the owner that the cause is a service this one depends on, and change nothing: restarting
        this container cannot fix it. Repeated failures are quiet for a while (like "cannot recover").
        """
        name = incident.name
        cause = decision["dependency"]
        service = ((attrs.get("Config") or {}).get("Labels") or {}).get("com.docker.compose.service", name)
        incident.gave_up_at = datetime.now()
        incident.waiting = False
        self.record(name, "blocked_by_dependency", "suggested", len(incident.tried), decision["reason"])
        self.notify(name, kind, name + " failed because '" + cause["service"] + "' is down",
                    ["Problem: " + trigger] + cause_lines + [
                        "Root cause: '" + cause["service"] + "' " + cause["reason"] + " (" + " needs ".join(cause["chain"]) + ").",
                        "Sentinel did not restart " + name + ", because that cannot help.",
                        "Fix it first: docker compose logs " + cause["service"] + ". Then: docker compose restart " + service])

    def suggest_images(self, incident, trigger, attrs, decision, cause_lines, findings, kind, title):
        """
        Look for real images near the one that cannot be pulled, test the best two in a sandbox and tell the owner, who
        chooses. In monitor-only mode nothing is pulled or started. Nothing is applied here.
        """
        name = incident.name
        image = decision["image"]
        incident.tried.append("suggest_image")
        incident.waiting = False

        try:
            found = imagesearch.find_alternatives(self.client, image)
        except Exception as error:
            self.printer("[recovery] image search failed: " + type(error).__name__ + ": " + str(error))
            found = {"status": "offline", "candidates": []}

        if found["status"] != "found":
            why = {
                "offline": "Docker Hub could not be reached, so nothing could be compared. Check the name and "
                           "your connection.",
                "other_registry": "The image is on another registry, which Sentinel cannot search.",
            }.get(found["status"], "No image on Docker Hub is close to that name.")
            self.give_up(incident, trigger, "The image " + image + " cannot be pulled and no similar image was "
                         "found. " + why + " Use another image.", cause_lines, findings, kind, title)
            return

        if self.enabled:
            for candidate in found["candidates"]:
                candidate["test"] = imagesearch.test_candidate(self.client, candidate, attrs, name, self.printer)
        else:
            for candidate in found["candidates"]:
                candidate["test"] = {"passed": False, "reason": "not tested (auto-recovery is off)", "network": False}

        reason = "The image " + image + " cannot be pulled. Sentinel found these close images; you choose."
        if self.enabled:
            try:
                store.save_image_suggestion(name, image, found["candidates"], reason, host_id=self.host_id)
            except Exception as error:
                self.printer("[recovery] could not save the image suggestion: " + str(error))

        self.record(name, "suggest_image", "suggested", len(incident.tried),
                    ", ".join(item["image"] for item in found["candidates"]))
        incident.gave_up_at = datetime.now()
        self.notify(name, "cannot_recover", name + ": the image " + image + " does not exist",
                    cause_lines + ["Close images, nothing has been changed:"] + describe_candidates(found["candidates"]) +
                    ["Choose one on the 'Source fixes' page. Sentinel changes your files only when you press Apply."])

    def remember_correction(self, name, attrs, repair):
        """
        Save the tested fix for the "Source fixes" page. Like record(), a
        database problem must never stop a recovery.
        """
        config = attrs.get("Config") or {}
        old = {"command": config.get("Cmd") or None, "entrypoint": config.get("Entrypoint") or None}
        new = {"command": repair["command"], "entrypoint": repair["entrypoint"]}
        folder = (config.get("Labels") or {}).get("com.docker.compose.project.working_dir", "")
        try:
            store.save_correction(name, config.get("Image", ""), old, new, repair["reason"], folder, host_id=self.host_id)
        except Exception as error:
            self.printer("[recovery] could not save the correction: " + str(error))

    def works_on_a_copy(self, attrs, name, repair):
        """
        Start a throwaway copy with the proposed command. A guessed command may
        run a file the user never asked for, so its copy gets no network.
        """
        image_id = attrs["Image"]
        settings = preflight.candidate_settings(attrs, self.image_config(image_id))
        for key in ("command", "entrypoint"):
            settings.pop(key, None)
            if repair[key]:
                settings[key] = repair[key]
        if not repair["trusted"]:
            settings.pop("network", None)
            settings["network_mode"] = "none"

        self.printer("[recovery] testing a fix for " + name + " on a copy: " + repair["reason"])
        test = preflight.run_candidate(self.client, image_id, settings, REPAIR_TEST_SECONDS,
                                       one_shot=True, base=name)
        if not test["passed"]:
            self.printer("[recovery] that did not work on the copy: " + test["reason"])
        return test["passed"]

    def give_up(self, incident, trigger, reason, cause_lines, findings, kind=None, title=None, headline=None):
        incident.gave_up_at = datetime.now()
        incident.waiting = False
        fix = ""
        if findings:
            fix = "Suggested fix: " + findings[0]["fix"]
            if findings[0].get("command"):
                fix += " Run: " + findings[0]["command"]
        if trigger == "unhealthy":
            fix += " One-click fix: run 'sentinel gui' and open this container's report."
        self.record(incident.name, "incident", "gave_up", len(incident.tried), (reason + " " + fix).strip())
        tried = ""
        if incident.tried:
            tried = "Already tried: " + ", ".join(label(a) for a in incident.tried) + "."
        self.notify(incident.name, "cannot_recover", headline or incident.name + " cannot be recovered automatically",
                             ["Problem: " + trigger] + cause_lines + ["Why: " + reason, tried, fix,
                                                                      "A human needs to fix this."])

    # -- Docker helpers ------------------------------------------------------

    def keep_failed_container(self, name):
        """
        Before a rollback replaces the container `name`, keep the failed one
        (renamed, stopped) so it can still be inspected. Returns the archive
        record, or None when it was not kept (this never blocks the rollback).
        """
        if self.client is None:
            return None
        kept, message = archive.archive_container(self.client, name)
        self.printer("[recovery] " + message + ".")
        return kept

    def read_container(self, container_id, name):
        import docker

        for key in (container_id, name):
            try:
                container = self.client.containers.get(key)
            except docker.errors.NotFound:
                continue
            attrs = container.attrs
            host = attrs["HostConfig"]
            return {
                "attrs": attrs,
                "info": {
                    "memory": host.get("Memory", 0),
                    "restart_policy": (host.get("RestartPolicy") or {}).get("Name", ""),
                    "image_id": attrs["Image"],
                },
            }
        return None

    def image_exists(self, image_id):
        import docker

        try:
            self.client.images.get(image_id)
        except docker.errors.ImageNotFound:
            return False
        return True

    def image_config(self, image_id):
        import docker

        try:
            return self.client.images.get(image_id).attrs.get("Config") or {}
        except docker.errors.ImageNotFound:
            return {}

    def is_running_well(self, client, incident):
        import docker

        try:
            container = client.containers.get(incident.name)
        except docker.errors.NotFound:
            return False

        state = container.attrs["State"]
        if not state["Running"]:
            return False
        if "Health" in state and state["Health"]["Status"] != "healthy":
            return False

        started = parse_docker_time(state["StartedAt"])
        if started is None:
            return False
        running_for = (datetime.now().astimezone() - started).total_seconds()
        return running_for >= RECOVERED_AFTER


def describe_candidates(candidates):
    """
    One line per suggested image for the alert: name, scores, who publishes it, test result,
    and the "nearest, not the actual match" notes.
    """
    lines = []
    for number, item in enumerate(candidates, 1):
        text = str(number) + ". " + item["image"] + " - name match " + str(item["name_score"]) + "%"
        text += ", official Docker image" if item.get("official") else ", " + str(item.get("stars", 0)) + " stars"
        if item.get("tag_changed"):
            text += ", tag changed (" + str(item["tag_score"]) + "% match)"
        test = item.get("test")
        if test:
            text += "; test: " + ("started and stayed up" if test["passed"] else "did not pass (" + test["reason"] + ")")
        lines.append(text)
        for note in (item.get("name_note"), item.get("tag_note")):
            if note:
                lines.append("   " + note)
        if item.get("major_change"):
            lines.append("   This is a different major version. Check that your app supports it.")
    return lines


def describe_findings(findings):
    if not findings:
        return []
    first = findings[0]
    lines = ["Cause: " + first["cause"]]
    for detail in first.get("details", [])[:2]:
        lines.append("  - " + detail)
    return lines


def last_line(output):
    lines = [line for line in output.splitlines() if line.strip()]
    return lines[-1] if lines else "no output"


def parse_docker_time(text):
    """
    "2026-11-24T10:15:30.123456789Z" -> aware datetime (nanoseconds cut).
    """
    if not text or text.startswith("0001-"):
        return None
    text = text.replace("Z", "+00:00")
    if "." in text:
        head, _, rest = text.partition(".")
        digits = ""
        zone = ""
        for i, char in enumerate(rest):
            if char.isdigit():
                digits += char
            else:
                zone = rest[i:]
                break
        text = head + "." + digits[:6].ljust(6, "0") + zone
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None
