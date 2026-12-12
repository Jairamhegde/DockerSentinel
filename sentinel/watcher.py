"""
Watcher.

The one object that runs the whole monitoring system: it starts the threads
that watch Docker, diagnose problems, recover containers and send alerts, and
it can stop and start them again at any time. Both "sentinel watch" (terminal)
and "sentinel gui" (interface) use it, so they behave the same.

Reliability rules:
  - Every thread runs under supervise(): if it crashes (for example because the
    Docker daemon restarted) it is started again after a short, growing pause.
    One failing part never takes the others down, and Sentinel keeps trying
    until Docker is back.
  - A problem in one callback (a full disk, a bad container) is logged and
    skipped; it never ends the event stream.
  - stop() ends every thread cleanly (they all check one stop flag), so
    monitoring can be switched off and on again without restarting the program.
  - Everything that happens is also written to the activity log in the
    database (store.save_event), which is what the interface shows.
"""

import re
import threading
import time
from datetime import datetime

import docker

from sentinel import config
from sentinel.diagnosis import changes, rules
from sentinel.monitoring import collector, memory, naming, tracker
from sentinel.notifications import bot
from sentinel.notifications.notifier import Notifier
from sentinel.recovery import engine as recovery
from sentinel.storage import store


# A crashed thread is restarted after 1 s, then 2 s, 4 s ... but never later than this.
RESTART_DELAY_MIN = 1
RESTART_DELAY_MAX = 30
# A thread that ran this long before failing is considered healthy again: the pause starts over.
HEALTHY_AFTER_SECONDS = 60
# The same error is written to the activity log at most once per this many seconds.
REPEAT_LOG_SECONDS = 300
# How long stop() waits for the threads to end.
STOP_TIMEOUT_SECONDS = 10
# How often old data is deleted, when a retention period is set.
PRUNE_EVERY_SECONDS = 24 * 60 * 60

PREFIX = re.compile(r"^\[([a-z]+)\]\s*")
EXIT_CODE = re.compile(r"^Exited \((-?\d+)\)")


def exit_code_from_status(status):
    """
    The exit code in a Docker status text ("Exited (137) 5 minutes ago" -> 137),
    or None when the container has not exited (or the text has no code).
    """
    match = EXIT_CODE.match(status or "")
    return int(match.group(1)) if match else None


class Watcher:
    """
    Runs the monitoring threads and reports what they are doing.

    state is "stopped" or "running" (or "stopping" for a moment). Use
    start() / stop() to change it and status() to read everything the
    interface needs to show.
    """

    def __init__(self, printer=None, on_ticket=None, docker_factory=None):
        """
        printer(text)     where messages go besides the activity log (the terminal)
        on_ticket(...)    called with (ticket_id, time_text, trigger, evidence, findings)
                          for every NEW problem, so the terminal can print a ticket
        docker_factory()  makes a Docker client; replaced by a fake in tests
        """
        self.printer = printer or (lambda text: None)
        self.on_ticket = on_ticket
        self.docker_factory = docker_factory or (lambda: docker.from_env(timeout=120))

        self.lock = threading.RLock()
        self.state = "stopped"
        self.recover = True
        self.started_at = None
        self.stop_event = threading.Event()
        self.threads = {}           # component name -> Thread
        self.components = {}        # component name -> {"restarts", "last_error", "logged_at"}
        self.notifier = None
        self.recovery = None
        self.docker_ok = None       # None = not known yet
        self.docker_error = ""
        self.api_client = None      # Docker client used to list containers for the interface

    # -- logging -------------------------------------------------------------

    def log(self, level, source, message):
        """
        Write one line to the activity log in the database. Never raises: a
        broken log must not stop monitoring.
        """
        try:
            store.save_event(level, source, message)
        except Exception:
            pass

    def say(self, text):
        """
        The printer given to the notifier, the bot and the recovery manager:
        shows the text in the terminal AND writes it to the activity log.
        A leading "[recovery]" style tag becomes the source of the log line.
        """
        try:
            self.printer(text)
        except Exception:
            pass

        source = "watcher"
        message = text
        match = PREFIX.match(text)
        if match:
            source = match.group(1)
            message = text[match.end():]

        # one tidy line in the log, even when the terminal text spans several lines
        message = " | ".join(line.strip() for line in message.splitlines() if line.strip())

        lowered = text.lower()
        if source == "notify":
            level = "alert"
        elif "failed" in lowered or "error" in lowered or "cannot" in lowered:
            level = "warning"
        else:
            level = "info"
        self.log(level, source, message)

    def guard(self, name, function):
        """
        Wrap a callback so an exception inside it is logged instead of
        propagating into (and ending) the loop that called it.
        """
        def guarded(*arguments):
            try:
                return function(*arguments)
            except Exception as error:
                self.log("error", name, name + " failed: " + type(error).__name__ + ": " + str(error))
        return guarded

    # -- start / stop --------------------------------------------------------

    def start(self, recover=True):
        """
        Start monitoring. recover=False is the read-only mode: problems are
        diagnosed and reported but no container is ever changed.

        Returns (ok, message). Starting while already running is not an error.
        If Docker is not reachable yet, monitoring still starts and keeps
        trying (status() shows docker_ok = False), so Sentinel can be started
        before Docker is.
        """
        with self.lock:
            if self.state == "running":
                return True, "Monitoring is already running."
            if self.state == "stopping":
                return False, "Monitoring is still stopping. Try again in a moment."

            try:
                config.apply()
                self.recover = bool(recover)
                self.stop_event = threading.Event()
                self.components = {}
                self.notifier = Notifier(printer=self.say)
                self.recovery = recovery.RecoveryManager(self.notifier, self.say, enabled=self.recover)
                self.recovery.start()

                self.launch("events", self.run_events)
                self.launch("scanner", self.run_scanner)
                self.launch("memory", self.run_memory)
                if self.notifier.enabled:
                    self.launch("telegram", self.run_bot)
                if store.retention_days() > 0:
                    self.launch("cleanup", self.run_cleanup)
            except Exception as error:
                self.stop_event.set()
                self.state = "stopped"
                return False, "Could not start monitoring: " + str(error)

            self.state = "running"
            self.started_at = datetime.now().isoformat(timespec="seconds")

        mode = "automatic recovery ON" if self.recover else "monitor only (no container is changed)"
        self.log("info", "watcher", "Monitoring started: " + mode + ".")
        return True, "Monitoring started."

    def stop(self, timeout=STOP_TIMEOUT_SECONDS):
        """
        Stop monitoring and wait (up to `timeout` seconds) for the threads to
        end. Alerts that are already queued are still sent. Safe to call when
        already stopped.
        """
        with self.lock:
            if self.state != "running":
                return
            self.state = "stopping"
            self.stop_event.set()
            threads = dict(self.threads)
            manager = self.recovery
            notifier = self.notifier

        if manager is not None:
            manager.stop()

        deadline = time.monotonic() + timeout
        for name, thread in threads.items():
            if name == "telegram":
                continue    # waits on a 25 s Telegram request; it ends on its own
            thread.join(max(0.0, deadline - time.monotonic()))

        if notifier is not None:
            notifier.close()

        with self.lock:
            self.threads = {}
            self.state = "stopped"
            self.started_at = None
        self.log("info", "watcher", "Monitoring stopped.")

    def launch(self, name, target):
        """
        Start one supervised thread called `name` that runs target(stop_event).
        """
        self.components[name] = {"restarts": 0, "last_error": "", "logged_at": 0.0}
        thread = threading.Thread(target=self.supervise, args=(name, target, self.stop_event), daemon=True)
        self.threads[name] = thread
        thread.start()

    def supervise(self, name, target, stop):
        """
        Run target(stop) and, if it fails or ends while monitoring should
        still run, start it again after a pause that grows from 1 s to 30 s.
        Returns only when `stop` is set.
        """
        delay = 0
        while not stop.is_set():
            started = time.monotonic()
            try:
                target(stop)
                if stop.is_set():
                    return
                reason = "ended unexpectedly"
            except Exception as error:
                if stop.is_set():
                    return
                reason = type(error).__name__ + ": " + str(error)

            if time.monotonic() - started > HEALTHY_AFTER_SECONDS:
                delay = RESTART_DELAY_MIN
            else:
                delay = RESTART_DELAY_MIN if delay == 0 else min(delay * 2, RESTART_DELAY_MAX)

            self.note_failure(name, reason, delay)
            if stop.wait(delay):
                return

    def note_failure(self, name, reason, delay):
        """
        Remember that component `name` failed, and write it to the activity
        log - but not the same message again within REPEAT_LOG_SECONDS, so a
        long Docker outage does not fill the log.
        """
        with self.lock:
            info = self.components.setdefault(name, {"restarts": 0, "last_error": "", "logged_at": 0.0})
            info["restarts"] += 1
            repeated = reason == info["last_error"] and time.monotonic() - info["logged_at"] < REPEAT_LOG_SECONDS
            info["last_error"] = reason
            if not repeated:
                info["logged_at"] = time.monotonic()

        if not repeated:
            self.log("warning", name, name + " stopped (" + reason + "). Trying again in " + str(delay) + " s.")

    # -- the threads ---------------------------------------------------------

    def run_events(self, stop):
        """
        Thread body: connect to Docker and react to its events until stopped.
        Also the place that notices whether Docker is reachable.
        """
        try:
            client = self.docker_factory()
            client.ping()               # raises if Docker is not reachable
            if not self.docker_ok:
                self.log("info", "docker", "Connected to Docker.")
            self.docker_ok = True
            self.docker_error = ""

            tracker.record_running_containers(client)
            on_start = self.guard("snapshot", lambda container_id: tracker.record_start(client, container_id))
            on_exit = self.guard("snapshot", tracker.record_exit)

            collector.watch_events(client, self.on_problem, on_start, on_exit, stop)
        except Exception as error:
            if not stop.is_set():
                self.docker_ok = False
                self.docker_error = type(error).__name__ + ": " + str(error)
            raise

    def run_scanner(self, stop):
        """
        Thread body: every few seconds look for containers that never started,
        promote stable containers to "good" and confirm finished recoveries.
        """
        promote = self.guard("snapshot", tracker.promote_candidates)
        confirm = self.guard("recovery", self.recovery.on_tick)

        def on_tick(client):
            """One round of periodic work."""
            promote(client)
            confirm(client)

        collector.scan_failed_starts(self.on_problem, on_tick, stop)

    def run_memory(self, stop):
        """
        Thread body: watch the memory of running containers for leaks.
        """
        memory.watch_memory(self.guard("memory", self.on_leak), stop)

    def run_bot(self, stop):
        """
        Thread body: answer Telegram messages (people registering, /mute ...).
        """
        def list_containers():
            """Names of all containers, for the bot's /containers command."""
            return [container.name for container in self.docker_factory().containers.list(all=True)]

        telegram_bot = bot.Bot(printer=self.say, notifier=self.notifier, list_containers=list_containers, stop=stop)
        telegram_bot.run()

    def run_cleanup(self, stop):
        """
        Thread body: delete data older than the retention period, once a day.
        Only runs when SENTINEL_RETENTION_DAYS (or the setting) is above 0.
        """
        while not stop.is_set():
            removed = store.prune()
            if removed["diagnoses"] + removed["snapshots"] > 0:
                self.say("[database] removed " + str(removed["diagnoses"]) + " old ticket(s) and " +
                         str(removed["snapshots"]) + " old snapshot(s).")
            stop.wait(PRUNE_EVERY_SECONDS)

    # -- what the threads do with a problem ------------------------------------

    def on_problem(self, trigger, evidence):
        """
        Called for every problem found. Diagnoses it and saves it; a NEW
        problem is also shown (on_ticket), logged and handed to the recovery
        manager. Errors are logged and swallowed so the event stream goes on.
        """
        try:
            findings = tracker.diagnose_with_history(evidence)
            ticket_id, is_new = store.save_diagnosis(trigger, evidence, findings)
        except Exception as error:
            self.log("error", "diagnosis", "Could not diagnose " + str(evidence.get("name")) + ": " +
                     type(error).__name__ + ": " + str(error))
            return

        if not is_new:
            return

        self.log("ticket", "diagnosis", "Ticket #" + str(ticket_id) + ": " + evidence["name"] + " " + trigger)

        if self.on_ticket is not None:
            show = self.guard("ticket", self.on_ticket)
            show(ticket_id, datetime.now().strftime("%H:%M:%S"), trigger, evidence, findings)

        if self.recovery is not None:
            self.recovery.on_failure(trigger, evidence, findings)

    def on_leak(self, container, description):
        """
        Called by the memory watcher when a container looks like it is leaking.
        The container is still running, so nothing is restarted: a ticket is
        saved and the owner is warned before it runs out of memory.
        """
        evidence = collector.get_evidence(container.client, container.id)
        if evidence is None:
            return
        evidence["finished_at"] = datetime.now().isoformat(timespec="seconds")

        finding = rules.make_finding(
            description + " This looks like a memory leak.",
            "Find what in the app keeps holding memory (caches, growing lists, unclosed connections). "
            "Short term: restart it in a quiet moment, or raise --memory. Watch it live:",
            "docker stats " + evidence["name"],
        )
        ticket_id, is_new = store.save_diagnosis("memory leak", evidence, [finding])
        self.log("ticket", "memory", "Ticket #" + str(ticket_id) + ": " + evidence["name"] + " memory leak")

        if self.on_ticket is not None:
            show = self.guard("ticket", self.on_ticket)
            show(ticket_id, datetime.now().strftime("%H:%M:%S"), "memory leak", evidence, [finding])

        if self.notifier is not None:
            self.notifier.notify("memory_leak", "possible memory leak in " + evidence["name"], [
                description,
                "It is still running. If it hits the limit, Sentinel will raise the limit automatically.",
            ], container=evidence["name"])

    # -- what the interface reads ----------------------------------------------

    def status(self):
        """
        Everything the interface shows about monitoring, as plain data:
        state, mode, Docker connection and the health of each thread.
        """
        with self.lock:
            components = {}
            for name, info in self.components.items():
                thread = self.threads.get(name)
                components[name] = {
                    "alive": thread is not None and thread.is_alive(),
                    "restarts": info["restarts"],
                    "last_error": info["last_error"],
                }
            return {
                "state": self.state,
                "recover": self.recover,
                "started_at": self.started_at,
                "docker_ok": self.docker_ok,
                "docker_error": self.docker_error,
                "components": components,
            }

    def list_containers(self):
        """
        All containers with the information the dashboard shows.
        Returns (docker_ok, error_text, rows). Uses one lightweight Docker
        call; if Docker cannot be reached the error is returned, not raised.
        """
        try:
            if self.api_client is None:
                self.api_client = docker.from_env(timeout=10)
            raw = self.api_client.api.containers(all=True)
        except Exception as error:
            self.api_client = None      # build a fresh connection next time
            return False, type(error).__name__ + ": " + str(error), []

        rows = []
        for item in raw:
            names = item.get("Names") or ["/" + str(item.get("Id", ""))[:12]]
            name = names[0].lstrip("/")
            labels = item.get("Labels") or {}
            text = item.get("Status", "")

            health = ""
            for word in ("unhealthy", "healthy", "starting"):
                if "(" + word in text or "health: " + word in text:
                    health = word
                    break

            app_key = changes.app_key({"Name": "/" + name, "Config": {"Labels": labels, "Image": item.get("Image", "")}})
            good = store.last_good_snapshot(app_key)

            rows.append({
                "id": str(item.get("Id", ""))[:12],
                "name": name,
                "image": item.get("Image", ""),
                "state": item.get("State", ""),
                "status": text,
                "exit_code": exit_code_from_status(text),
                "created": item.get("Created"),
                "health": health,
                "app_key": app_key,
                "archived": naming.is_archived(name),
                "last_good": good["taken_at"] if good else None,
            })

        rows.sort(key=lambda row: row["name"])
        return True, "", rows
