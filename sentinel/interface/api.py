"""
Local API and web server for the interface ("sentinel gui"): JSON routes plus the built page, standard library only.
Safe next to a browser because it listens on 127.0.0.1 only, every /api request needs the start-up token in a header,
the Host (and Origin) header must be local, and request bodies are small JSON. Routes: docs/GUI.md.
"""

from contextlib import closing

import hmac
import json
import os
import platform
import re
import secrets
import shlex
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import docker

from requests.exceptions import RequestException

from sentinel import config
from sentinel.monitoring import tracker
from sentinel.notifications import desktop, notifier, webhook
from sentinel.diagnosis import dockerview, rules
from sentinel.diagnosis.redact import redact
from sentinel.recovery import automation, healthfix, preflight, sourceadd, sourcecheck, sourcefix
from sentinel.storage import store


STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
MAX_BODY_BYTES = 64 * 1024
PORT_TRIES = 20

# Python's "mimetypes" asks the Windows registry, which can say that .js is
# "text/plain" - browsers then refuse to run the page. So the types are fixed here.
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".txt": "text/plain; charset=utf-8",
}

# Shown when the frontend has not been built (a source checkout without "npm run build").
MISSING_FRONTEND = (
    "<!doctype html><meta charset='utf-8'><title>DockerSentinel</title>"
    "<body style='font-family:sans-serif;max-width:40em;margin:3em auto'>"
    "<h1>The interface files are missing</h1>"
    "<p>The API is running, but the page was not built. From the project folder run:</p>"
    "<pre>cd frontend\nnpm install\nnpm run build</pre>"
    "<p>Installed copies of DockerSentinel already include the built page.</p></body>"
)


# What a pre-deploy check may be asked to test. Strict on purpose: these values reach Docker.
IMAGE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$")
CONTAINER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
CHECKS_KEPT = 5


class ApiError(Exception):
    """An error the user should see: carries the HTTP status and a message."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def int_param(query, name, default, low, high):
    """
    Read a whole number from the query string (?limit=50), keep it between
    `low` and `high`, and use `default` when it is missing or not a number.
    """
    values = query.get(name)
    if not values:
        return default
    try:
        number = int(values[0])
    except ValueError:
        return default
    return max(low, min(high, number))


def need_object(body):
    """
    The JSON body of a request as a dictionary (an empty one when there is no
    body). Raises ApiError 400 when the body is something else, like a list.
    """
    if body is None:
        return {}
    if not isinstance(body, dict):
        raise ApiError(400, "The request body must be a JSON object.")
    return body


def short_ticket(row):
    """
    One ticket reduced to what the list page needs (no logs, no full findings).
    """
    findings = row["findings"]
    return {
        "id": row["id"],
        "host_id": row.get("host_id", "local"),
        "detected_at": row["detected_at"],
        "container_name": row["container_name"],
        "image": row["image"],
        "trigger": row["trigger"],
        "exit_code": row["exit_code"],
        "oom_killed": bool(row["oom_killed"]),
        "error": row["error"][:300],
        "cause": findings[0]["cause"] if findings else "",
    }


class ApiServer:
    """
    The local web server: JSON API plus the static page. Create it with the Watcher it controls, call start(),
    open `url` in the browser, call stop() when done.
    """

    HOST = "127.0.0.1"

    def __init__(self, watcher, port=8765, token=None, static_dir=None, docker_factory=None):
        """
        watcher: the Watcher to control. port: preferred port (the next free one is used if busy). token: the session
        token (random by default). static_dir: the built page. docker_factory: makes a Docker client (replaced in tests).
        """
        self.watcher = watcher
        self.preferred_port = port
        self.token = token or secrets.token_urlsafe(24)
        self.static_dir = static_dir or STATIC_DIR
        self.docker_factory = docker_factory or (lambda: docker.from_env(timeout=120))
        self.allow_remote_recovery = True
        self.sessions = {}
        self.session_lock = threading.Lock()
        self.checks = {}                # id -> pre-deploy check (see start_check)
        self.checks_lock = threading.Lock()
        self.fixes = {}                 # correction id -> {"state", "message"} of "apply and rebuild"
        self.image_jobs = {}            # image suggestion id -> {"state", "message"} of "use this image"
        self.source_checks = {}         # id -> a check of the image names in a project folder
        self.httpd = None
        self.thread = None
        self.port = None

    # -- life cycle ----------------------------------------------------------

    def start(self):
        """
        Open the port and serve in a background thread. Tries the preferred
        port and the next PORT_TRIES - 1 ones. Raises OSError if all are busy.
        """
        handler = make_handler(self)
        last_error = None
        for offset in range(PORT_TRIES):
            port = self.preferred_port + offset if self.preferred_port else 0
            try:
                self.httpd = ThreadingHTTPServer((self.HOST, port), handler)
                break
            except OSError as error:
                last_error = error
                if self.preferred_port == 0:
                    break
        if self.httpd is None:
            raise OSError("no free port near " + str(self.preferred_port) + ": " + str(last_error))

        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()

    def stop(self):
        """Stop serving and free the port. Safe to call twice."""
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None
        with self.session_lock:
            for session in self.sessions.values():
                session.stop.set()
            self.sessions.clear()

    @property
    def url(self):
        """
        The address to open. The token is in the part after "#", which a
        browser never sends over the network and never writes to server logs.
        """
        return "http://" + self.HOST + ":" + str(self.port) + "/#token=" + self.token

    def allowed_hosts(self):
        """The Host header values that are accepted (blocks DNS-rebinding)."""
        port = str(self.port)
        return {"127.0.0.1:" + port, "localhost:" + port, "[::1]:" + port}

    def allowed_origins(self):
        """The Origin header values that are accepted on requests that change something."""
        port = str(self.port)
        return {"http://127.0.0.1:" + port, "http://localhost:" + port}

    def token_ok(self, given):
        """True when `given` is the session token (compared in constant time)."""
        if not given:
            return False
        return hmac.compare_digest(given.encode("utf-8"), self.token.encode("utf-8"))

    # -- routing -------------------------------------------------------------

    def routes(self):
        """
        The table of API routes: (HTTP method, path pattern, function).
        Patterns are regular expressions; the groups become function arguments.
        """
        return [
            ("GET", r"/api/status", self.get_status),
            ("POST", r"/api/watcher/start", self.start_watcher),
            ("POST", r"/api/watcher/stop", self.stop_watcher),
            ("GET", r"/api/hosts", self.get_hosts),
            ("POST", r"/api/remote/(restart|monitor|automatic|stop)", self.remote_action),
            ("GET", r"/api/containers", self.get_containers),
            ("GET", r"/api/containers/([^/]+)/versions", self.get_container_versions),
            ("POST", r"/api/containers/([^/]+)/rollback", self.post_container_rollback),
            ("GET", r"/api/tickets", self.get_tickets),
            ("GET", r"/api/tickets/(\d+)", self.get_ticket),
            ("GET", r"/api/tickets/(\d+)/health-fix", self.get_health_fix),
            ("POST", r"/api/tickets/(\d+)/health-fix", self.post_health_fix),
            ("GET", r"/api/tickets/(\d+)/source-add", self.get_source_add),
            ("POST", r"/api/tickets/(\d+)/source-add", self.post_source_add),
            ("GET", r"/api/tickets/(\d+)/dockerfiles", self.get_dockerfiles),
            ("GET", r"/api/actions", self.get_actions),
            ("GET", r"/api/events", self.get_events),
            ("GET", r"/api/settings", self.get_settings),
            ("PUT", r"/api/settings", self.put_settings),
            ("GET", r"/api/db", self.get_db),
            ("POST", r"/api/db/backup", self.post_backup),
            ("POST", r"/api/db/prune", self.post_prune),
            ("POST", r"/api/db/truncate", self.post_truncate),
            ("POST", r"/api/notify/test", self.post_notify_test),
            ("GET", r"/api/notify/queue", self.get_queue),
            ("POST", r"/api/notify/queue/retry", self.retry_queue),
            ("GET", r"/api/corrections", self.get_corrections),
            ("GET", r"/api/corrections/(\d+)", self.get_correction),
            ("POST", r"/api/corrections/(\d+)/folder", self.post_folder),
            ("POST", r"/api/corrections/(\d+)/apply", self.post_apply),
            ("GET", r"/api/image-suggestions", self.get_image_suggestions),
            ("GET", r"/api/image-suggestions/(\d+)", self.get_image_suggestion),
            ("POST", r"/api/image-suggestions/(\d+)/folder", self.post_image_folder),
            ("POST", r"/api/image-suggestions/(\d+)/choose", self.post_image_choose),
            ("POST", r"/api/source-check", self.start_source_check),
            ("GET", r"/api/source-check/([0-9a-f]+)", self.get_source_check),
            ("POST", r"/api/source-check/([0-9a-f]+)/choose", self.post_source_choose),
            ("POST", r"/api/checks", self.start_check),
            ("GET", r"/api/checks/([0-9a-f]+)", self.get_check),
            ("POST", r"/api/checks/([0-9a-f]+)/replace", self.replace_check),
        ]

    def dispatch(self, method, path, query, body):
        """
        Find the route for (method, path), run it and return (status, data).
        Unknown path -> 404; known path with another method -> 405.
        """
        path_known = False
        for route_method, pattern, function in self.routes():
            match = re.fullmatch(pattern, path)
            if match is None:
                continue
            path_known = True
            if route_method != method:
                continue
            if "host" in query and (method != "GET" or not re.fullmatch(
                    r"/api/(containers(?:/[^/]+/versions)?|tickets(?:/[0-9]+)?|actions|events)", path)):
                raise ApiError(400, "Machine selection is available only for monitoring.")
            return function(query, body, *match.groups())

        if path_known:
            raise ApiError(405, "That method is not allowed here.")
        raise ApiError(404, "Not found.")

    # -- monitoring ----------------------------------------------------------

    def get_status(self, query, body):
        """
        GET /api/status: the monitoring state plus what is set up, so the
        first page can show what is missing (Docker, Ansible, alerts...).
        """
        try:
            version = store.info()
        except Exception as error:
            version = {"error": str(error)}

        return 200, {
            "watcher": self.watcher.status(),
            "system": {
                "platform": platform.system(),
                "python": platform.python_version(),
                "ansible": automation.ansible_available(),
                "webhook": webhook.is_configured(),
                "desktop": desktop.is_available(),
                "database": version,
                "database_warning": store.path_warning(),
            },
        }

    def start_watcher(self, query, body):
        """
        POST /api/watcher/start {"recover": true|false}: start monitoring.
        recover=false is the read-only mode that never changes a container.
        """
        options = need_object(body)
        recover = options.get("recover", True)
        if not isinstance(recover, bool):
            raise ApiError(400, "'recover' must be true or false.")
        ok, message = self.watcher.start(recover)
        return (200 if ok else 409), {"ok": ok, "message": message, "watcher": self.watcher.status()}

    def stop_watcher(self, query, body):
        """POST /api/watcher/stop: stop monitoring (waits until it has stopped)."""
        self.watcher.stop()
        return 200, {"ok": True, "message": "Monitoring stopped.", "watcher": self.watcher.status()}

    def get_hosts(self, query, body):
        with closing(store.connect()) as db:
            machines = [dict(row) for row in db.execute("SELECT id, name FROM hosts ORDER BY name")]
        return 200, {"hosts": [{"id": "local", "name": "This computer"}] + machines}

    def selected_host(self, query):
        ids = query.get("host", ["local"])
        if ids == ["local"]:
            return None
        if len(ids) != 1:
            raise ApiError(400, "Choose one machine.")
        with closing(store.connect()) as db:
            machine = db.execute("SELECT * FROM hosts WHERE id = ?", (ids[0],)).fetchone()
        if machine is None:
            raise ApiError(404, "Machine is no longer registered.")
        return machine

    def selected_id(self, query):
        machine = self.selected_host(query)
        return machine["id"] if machine else "local"

    def remote_mode(self, machine):
        ansible = automation.ansible_available()
        with self.session_lock:
            session = self.sessions.get(machine["id"])
            if session is None or not session.worker.is_alive():
                return {"mode": "off", "connection": "stopped", "can_recover": self.allow_remote_recovery,
                        "allow_recovery": self.allow_remote_recovery, "ansible": ansible}
            return {"can_recover": self.allow_remote_recovery and session.automatic,
                    "allow_recovery": self.allow_remote_recovery,
                    "mode": "automatic" if session.automatic else "monitor",
                    "connection": "stopping" if session.stop.is_set() else session.status,
                    "ansible": ansible}

    def remote_action(self, query, body, operation):
        from sentinel.remote import Session, tunnel
        from sentinel.recovery.remote import restart

        data = need_object(body)
        host_id = data.get("machine")
        if not isinstance(host_id, str) or host_id == "local":
            raise ApiError(400, "Select a registered SSH machine.")
        machine = self.selected_host({"host": [host_id]})
        if data.get("name") != machine["name"]:
            raise ApiError(409, "Machine changed. Refresh the page.")
        if operation == "stop":
            with self.session_lock:
                session = self.sessions.get(host_id)
                if session:
                    session.stop.set()
            return 200, {"message": "Stopping remote watcher."}

        engine = data.get("engine")
        if not isinstance(engine, str) or not engine:
            raise ApiError(400, "Refresh the machine before continuing.")
        if operation in ("restart", "automatic") and not self.allow_remote_recovery:
            raise ApiError(403, "Remote recovery is disabled by --no-recover.")
        if operation == "restart":
            if not self.remote_mode(machine)["can_recover"]:
                raise ApiError(409, "This machine is in monitor-only mode.")
            container_id = data.get("id")
            name = data.get("container")
            if not isinstance(container_id, str) or not isinstance(name, str) or not name:
                raise ApiError(400, "Select a stopped container.")
            try:
                with tunnel(machine, threading.Event()) as endpoint:
                    with closing(docker.DockerClient(base_url=endpoint, timeout=6)) as client:
                        ok, detail = restart(client, machine, engine, container_id, name)
            except (OSError, docker.errors.DockerException, RequestException):
                detail = "SSH or Docker unavailable. Check the machine before retrying."
                store.save_action(name, "restart", "failed", detail=detail, host_id=host_id)
                raise ApiError(503, detail)
            if not ok:
                raise ApiError(409, detail)
            return 200, {"message": f"{machine['name']} / {name}: {detail}"}

        with self.session_lock:
            current = self.sessions.get(host_id)
            if current and current.worker.is_alive():
                raise ApiError(409, "Stop the current remote watcher before changing mode.")
            if operation == "automatic" and not automation.ansible_available():
                raise ApiError(409, "Remote auto-recovery needs Ansible (install ansible and community.docker).")
            session = Session(machine, engine, operation == "automatic")
            self.sessions[host_id] = session
            session.worker.start()
        return 200, {"message": "Connecting to " + machine["name"] + "."}

    def get_containers(self, query, body):
        """
        GET /api/containers: every container with its state. When Docker
        cannot be reached this still answers 200 with docker_ok = false and
        the reason, so the page can explain it instead of showing an error.
        """
        machine = self.selected_host(query)
        if machine:
            from sentinel.remote import tunnel
            from sentinel.watcher import container_rows

            try:
                with tunnel(machine, threading.Event()) as endpoint:
                    with closing(docker.DockerClient(base_url=endpoint, timeout=6)) as client:
                        engine = client.info().get("ID")
                        raw = client.api.containers(all=True)
            except (OSError, docker.errors.DockerException, RequestException):
                return 200, {**self.remote_mode(machine), "docker_ok": False, "error": "Offline. Check SSH and Docker access.", "containers": []}
            from sentinel.recovery.remote import eligible
            rows = container_rows(raw, machine["id"])
            for row in rows:
                row["restartable"] = bool(engine and eligible(row["name"], row["state"]))
            return 200, {**self.remote_mode(machine), "engine": engine, "docker_ok": True,
                         "error": "", "containers": rows}
        docker_ok, error, rows = self.watcher.list_containers()
        return 200, {"docker_ok": docker_ok, "error": error, "containers": rows}

    def get_container_versions(self, query, body, name):
        """GET /api/containers/<name>/versions[?host=ID]: recorded good image versions for rollback."""
        from sentinel.recovery import versions

        if not CONTAINER_NAME.fullmatch(name):
            raise ApiError(400, "Invalid container name.")
        machine = self.selected_host(query)
        ansible = automation.ansible_available()
        if machine:
            from sentinel.remote import tunnel

            mode = self.remote_mode(machine)
            try:
                with tunnel(machine, threading.Event()) as endpoint:
                    with closing(docker.DockerClient(base_url=endpoint, timeout=10)) as client:
                        engine = client.info().get("ID")
                        data = versions.list_versions(client, name, host_id=machine["id"])
            except docker.errors.NotFound:
                raise ApiError(404, f"Container '{name}' was not found on {machine['name']}.")
            except (OSError, docker.errors.DockerException, RequestException):
                raise ApiError(503, "Offline. Check SSH and Docker access.")
            data.update(engine=engine, ansible=ansible, can_rollback=mode["can_recover"] and ansible and not data["compose"])
            return 200, data

        try:
            with closing(self.docker_factory()) as client:
                data = versions.list_versions(client, name, host_id="local")
        except docker.errors.NotFound:
            raise ApiError(404, f"Container '{name}' was not found.")
        except (OSError, docker.errors.DockerException, RequestException) as error:
            raise ApiError(503, f"Could not reach Docker ({type(error).__name__}).")
        data.update(ansible=ansible, can_rollback=ansible and not data["compose"])
        return 200, data

    def post_container_rollback(self, query, body, name):
        """POST /api/containers/<name>/rollback: roll back to a recorded good image version."""
        from sentinel.recovery import versions

        if not CONTAINER_NAME.fullmatch(name):
            raise ApiError(400, "Invalid container name.")
        data = need_object(body)
        if data.get("confirm") is not True:
            raise ApiError(400, "Confirm the rollback first.")
        image_id = data.get("image_id")
        if not isinstance(image_id, str) or not image_id:
            raise ApiError(400, "Choose a version to roll back to.")
        test_first = data.get("test_first", True)
        if not isinstance(test_first, bool):
            raise ApiError(400, "'test_first' must be true or false.")
        host_id = data.get("machine", "local")
        if not isinstance(host_id, str) or not host_id:
            raise ApiError(400, "Select a valid machine.")
        if not automation.ansible_available():
            raise ApiError(409, "Rollback needs Ansible (install ansible and community.docker).")

        expected_container_id = data.get("id") or ""
        if not isinstance(expected_container_id, str):
            raise ApiError(400, "Invalid container ID.")

        if host_id != "local":
            from sentinel.remote import tunnel

            machine = self.selected_host({"host": [host_id]})
            if data.get("name") != machine["name"]:
                raise ApiError(409, "Machine changed. Refresh the page.")
            if not self.allow_remote_recovery:
                raise ApiError(403, "Remote recovery is disabled by --no-recover.")
            if not self.remote_mode(machine)["can_recover"]:
                raise ApiError(409, "This machine is in monitor-only mode.")
            engine = data.get("engine")
            if not isinstance(engine, str) or not engine:
                raise ApiError(400, "Refresh the machine before continuing.")
            try:
                with tunnel(machine, threading.Event()) as endpoint:
                    with closing(docker.DockerClient(base_url=endpoint, timeout=30)) as client:
                        ok, status, message = versions.rollback_to_version(
                            client, host_id, name, image_id,
                            expected_engine=engine, expected_container_id=expected_container_id,
                            test_first=test_first, docker_host=endpoint,
                        )
            except (OSError, docker.errors.DockerException, RequestException):
                detail = "SSH or Docker unavailable. Check the machine before retrying."
                store.save_action(name, "rollback", "failed", detail=detail, host_id=host_id)
                raise ApiError(503, detail)
            if not ok:
                raise ApiError(status, message)
            return 200, {"message": f"{machine['name']} / {name}: {message}"}

        try:
            with closing(self.docker_factory()) as client:
                ok, status, message = versions.rollback_to_version(
                    client, "local", name, image_id,
                    expected_container_id=expected_container_id,
                    test_first=test_first,
                )
        except (OSError, docker.errors.DockerException, RequestException) as error:
            raise ApiError(503, f"Could not reach Docker ({type(error).__name__}).")
        if not ok:
            raise ApiError(status, message)
        return 200, {"message": message}

    # -- history -------------------------------------------------------------

    def get_tickets(self, query, body):
        """GET /api/tickets?limit=50: the most recent problems, newest first."""
        limit = int_param(query, "limit", 50, 1, 500)
        return 200, {"tickets": [short_ticket(row) for row in store.load_history(limit, host_id=self.selected_id(query))]}

    def get_ticket(self, query, body, ticket_id):
        """GET /api/tickets/<id>: one problem with its findings and last log lines."""
        ticket = store.get_ticket(int(ticket_id))
        if ticket is None or ticket["host_id"] != self.selected_id(query):
            raise ApiError(404, "There is no ticket #" + ticket_id + ".")
        return 200, {"ticket": ticket}

    def get_health_fix(self, query, body, ticket_id):
        """GET /api/tickets/<id>/health-fix?folder=: the HEALTHCHECK line, a suggested check and the running job."""
        ticket = self.get_ticket(query, body, ticket_id)[1]["ticket"]
        view = {"line": "", "hash": "", "suggested": "", "problem": "", "job": self.fixes.get("health-" + ticket_id)}
        folder = (query.get("folder") or [""])[0]
        if not folder:
            return 200, view
        try:
            folder = sourcefix.check_folder(folder)
            text = sourcefix.read_file(folder, sourcefix.DOCKERFILE)
            _, edit = healthfix.plan_change(text, "")
        except (sourcefix.SourceError, OSError) as error:
            view["problem"] = str(error)
            return 200, view
        view.update(line=redact(edit["before"]), hash=sourcefix.fingerprint(text))
        try:
            image = self.docker_factory().images.get(ticket["image"])
            view["suggested"] = healthfix.suggest_command(image.attrs["Config"].get("ExposedPorts"))
        except Exception:
            pass        # no suggestion: the user writes the command
        return 200, view

    def post_health_fix(self, query, body, ticket_id):
        """POST {"folder", "command", "hash", "confirm": true}: apply in the background ("" turns the check off)."""
        ticket = self.get_ticket(query, body, ticket_id)[1]["ticket"]
        options = need_object(body)
        if options.get("confirm") is not True:
            raise ApiError(400, "Confirm the change first.")
        command, expected = options.get("command"), options.get("hash")
        if not isinstance(command, str) or not isinstance(expected, str):
            raise ApiError(400, "Choose the folder and the command first.")
        try:
            folder = sourcefix.check_folder(options.get("folder"))
        except sourcefix.SourceError as error:
            raise ApiError(400, str(error))

        with self.checks_lock:
            if self.fix_running():
                raise ApiError(409, "Another fix is still running.")
            job = {"state": "running", "message": "Starting"}
            self.fixes["health-" + ticket_id] = job
        args = (ticket["container_name"], folder, command, expected, job)
        threading.Thread(target=self.run_health_fix, args=args, daemon=True).start()
        return 202, {"job": job}

    def run_health_fix(self, container, folder, command, expected, job):
        """Thread body of post_health_fix."""
        def progress(text):
            job["message"] = text

        try:
            job["message"] = healthfix.apply(self.docker_factory(), container, folder, command, expected, progress)
            job["state"] = "done"
        except sourcefix.SourceError as error:
            job.update(state="failed", message=str(error))
        except Exception as error:
            job.update(state="failed", message="Something went wrong: " + type(error).__name__ + ": " + str(error))
        store.save_event("info", "source-fix", container + ": " + job["message"][:500])

    def get_dockerfiles(self, query, body, ticket_id):
        """GET /api/tickets/<id>/dockerfiles?folder=: the last good and the failing Dockerfile, line by line."""
        ticket = self.get_ticket(query, body, ticket_id)[1]["ticket"]
        view = {"rows": [], "before_title": "", "base": "", "problem": "", "file": "", "file_problem": ""}

        folder = (query.get("folder") or [""])[0]
        if folder:
            try:
                text = sourcefix.read_file(sourcefix.check_folder(folder), sourcefix.DOCKERFILE)
                view["file"] = dockerview.mask_file(text)
            except (sourcefix.SourceError, OSError) as error:
                view["file_problem"] = str(error)

        bad = store.get_snapshot(ticket.get("container_id"))
        if bad is None:
            view["problem"] = "The settings of this run were not saved, so there is nothing to compare."
            return 200, view
        good = store.good_snapshot_before(bad["app_key"], ticket["detected_at"])
        if good is None:
            return 200, view

        (old_base, old), (new_base, new) = [self.image_lines(data) for data in (good["data"], bad["data"])]
        rows = dockerview.side_by_side(old, new)
        view["rows"] = dockerview.mark_changed_files(rows, good["data"], bad["data"])
        view["before_title"] = "Last good run, " + good["taken_at"].replace("T", " ")[:16]
        view["base"] = "The base image is the same." if old_base == new_base else "The base image changed."
        return 200, view

    def image_lines(self, data):
        """Dockerfile lines of a snapshot's image, from the image while it exists."""
        try:
            return dockerview.from_history(self.docker_factory().api.history(data["image.id"]))
        except Exception:
            return dockerview.from_snapshot(data)

    def missing_thing(self, ticket):
        """("env", variable) or ("file", name) the ticket's log asks for, or ("", "")."""
        text = str(ticket.get("logs") or "") + "\n" + str(ticket.get("error") or "")
        problem = rules.find_env_problem(text)
        if problem is not None:
            return ("env", problem["name"]) if problem["name"] else ("", "")
        name = rules.find_missing_file(text)
        return ("file", name) if name else ("", "")

    def get_source_add(self, query, body, ticket_id):
        """GET /api/tickets/<id>/source-add?folder=: what is missing and the line that would be added."""
        ticket = self.get_ticket(query, body, ticket_id)[1]["ticket"]
        kind, name = self.missing_thing(ticket)
        view = {"kind": kind, "name": name, "line": "", "hash": "", "problem": "",
                "job": self.fixes.get("add-" + ticket_id)}
        folder = (query.get("folder") or [""])[0]
        if not kind or not folder:
            return 200, view
        try:
            folder = sourcefix.check_folder(folder)
            text = sourcefix.read_file(folder, sourcefix.DOCKERFILE)
            if kind == "file":
                view["line"] = sourceadd.plan_copy(text, folder, name)[1]["after"]
            view["hash"] = sourcefix.fingerprint(text)
        except (sourcefix.SourceError, OSError) as error:
            view["problem"] = str(error)
        return 200, view

    def post_source_add(self, query, body, ticket_id):
        """POST {"folder", "value", "hash", "confirm": true}: add the line to the Dockerfile in the background."""
        ticket = self.get_ticket(query, body, ticket_id)[1]["ticket"]
        kind, name = self.missing_thing(ticket)
        options = need_object(body)
        if options.get("confirm") is not True:
            raise ApiError(400, "Confirm the change first.")
        value, expected = options.get("value", ""), options.get("hash")
        if not kind or not isinstance(value, str) or not isinstance(expected, str):
            raise ApiError(400, "Choose the folder first.")
        try:
            folder = sourcefix.check_folder(options.get("folder"))
        except sourcefix.SourceError as error:
            raise ApiError(400, str(error))

        def change(text):
            if kind == "env":
                return sourceadd.plan_env(text, name, value)[0]
            return sourceadd.plan_copy(text, folder, name)[0]

        with self.checks_lock:
            if self.fix_running():
                raise ApiError(409, "Another fix is still running.")
            job = {"state": "running", "message": "Starting"}
            self.fixes["add-" + ticket_id] = job
        args = (ticket["container_name"], folder, change, expected, value, name if kind == "env" else "", job)
        threading.Thread(target=self.run_source_add, args=args, daemon=True).start()
        return 202, {"job": job}

    def run_source_add(self, container, folder, change, expected, secret, variable, job):
        """Thread body of post_source_add. The typed value is never stored or logged."""
        def progress(text):
            job["message"] = text

        try:
            job["message"] = sourceadd.apply(self.docker_factory(), container, folder, change, expected,
                                             progress, secret, variable)
            job["state"] = "done"
        except sourcefix.SourceError as error:
            job.update(state="failed", message=str(error))
        except Exception as error:
            job.update(state="failed", message="Something went wrong: " + type(error).__name__)
        store.save_event("info", "source-fix", container + ": " + job["message"][:500])

    def get_actions(self, query, body):
        """GET /api/actions?limit=100: what Sentinel did to recover containers."""
        return 200, {"actions": store.load_actions(int_param(query, "limit", 100, 1, 500), host_id=self.selected_id(query))}

    def get_events(self, query, body):
        """
        GET /api/events?limit=200&after=<id>: the activity log, newest first.
        With after=<id> only lines newer than that id are returned.
        """
        limit = int_param(query, "limit", 200, 1, 1000)
        after = int_param(query, "after", 0, 0, 2 ** 62)
        return 200, {"events": store.load_events(limit, after, host_id=self.selected_id(query))}

    # -- source fixes --------------------------------------------------------

    def correction_view(self, item, containers):
        """One correction as the page shows it, with the state of its containers now."""
        def text(command):
            return shlex.join(list(command["entrypoint"] or []) + list(command["command"] or []))

        rows = {row["name"]: row for row in containers}
        now = rows.get(item["container"])
        return {
            "id": item["id"], "at": item["at"], "container": item["container"], "image": item["image"],
            "wrong": text(item["old_command"]), "fixed": text(item["new_command"]),
            "reason": item["reason"], "applied": item["applied"],
            "kept": item["kept"] if item["kept"] in rows else "",
            "state": now.get("state", "") if now else "removed",
            "status": now.get("status", "") if now else "",
        }

    def find_correction(self, correction_id):
        found = store.load_corrections(int(correction_id))
        if not found:
            raise ApiError(404, "There is no such correction.")
        return found[0]

    def get_corrections(self, query, body):
        """GET /api/corrections: start commands Sentinel corrected or has a tested suggestion for."""
        containers = self.watcher.list_containers()[2]
        last_good = {row["name"]: row.get("last_good") for row in containers}
        current = []
        for item in store.load_corrections():
            # A suggestion nobody applied is out of date once the app has run fine after it.
            name = item["container"]
            good = last_good.get(name) or (store.last_good_snapshot("name:" + name) or {}).get("taken_at")
            if item["applied"] or not good or good <= item["at"]:
                current.append(self.correction_view(item, containers))
        return 200, {"corrections": current}

    def get_correction(self, query, body, correction_id):
        """GET /api/corrections/<id>: the correction plus the source files and the change they need."""
        item = self.find_correction(correction_id)
        view = self.correction_view(item, self.watcher.list_containers()[2])
        view.update(folder=item["folder"], suggested=item["suggested"], files=[],
                    job=self.fixes.get(item["id"]))
        if item["folder"] and os.path.isdir(item["folder"]):
            view["files"] = sourcefix.describe_source(item["folder"], item["old_command"], item["new_command"])
        return 200, {"correction": view}

    def post_folder(self, query, body, correction_id):
        """POST /api/corrections/<id>/folder {"folder"}: the user says where the source is."""
        item = self.find_correction(correction_id)
        try:
            folder = sourcefix.check_folder(need_object(body).get("folder"))
        except sourcefix.SourceError as error:
            raise ApiError(400, str(error))
        store.update_correction(item["container"], folder=folder)
        return 200, {"folder": folder}

    def post_apply(self, query, body, correction_id):
        """
        POST /api/corrections/<id>/apply {"file", "hash", "confirm": true}: change the
        file, build, test and replace. Runs in the background; poll the correction.
        """
        item = self.find_correction(correction_id)
        options = need_object(body)
        if options.get("confirm") is not True:
            raise ApiError(400, "Confirm the change first.")
        name, expected = options.get("file"), options.get("hash")
        if not item["folder"] or not isinstance(name, str) or not isinstance(expected, str):
            raise ApiError(400, "Choose the source folder and file first.")

        with self.checks_lock:
            if self.fix_running():
                raise ApiError(409, "Another fix is still running.")
            job = {"state": "running", "message": "Starting"}
            self.fixes[item["id"]] = job
        threading.Thread(target=self.run_fix, args=(item, name, expected, job), daemon=True).start()
        return 202, {"job": job}

    def run_fix(self, item, name, expected, job):
        """Thread body of post_apply."""
        def progress(text):
            job["message"] = text

        try:
            job["message"] = sourcefix.apply_fix(
                self.docker_factory(), item["container"], item["folder"], name, expected,
                item["old_command"], item["new_command"], progress, image=item["image"])
            job["state"] = "done"
        except sourcefix.SourceError as error:
            job.update(state="failed", message=str(error))
        except Exception as error:
            job.update(state="failed", message="Something went wrong: " + type(error).__name__ + ": " + str(error))
        store.save_event("info", "source-fix", item["container"] + ": " + job["message"][:500])

    def fix_running(self):
        """True while a source fix or an image change is running (only one at a time)."""
        jobs = list(self.fixes.values()) + list(self.image_jobs.values())
        return any(job["state"] == "running" for job in jobs)

    # -- images found near a name that could not be pulled -------------------

    def find_image_suggestion(self, suggestion_id):
        """The saved suggestion with this id, or a 404."""
        found = store.load_image_suggestions(int(suggestion_id))
        if not found:
            raise ApiError(404, "There is no such image suggestion.")
        return found[0]

    def image_view(self, item, containers):
        """One image suggestion as the page shows it, with the state of its container now."""
        now = {row["name"]: row for row in containers}.get(item["container"])
        return {
            "id": item["id"], "at": item["at"], "container": item["container"], "wrong": item["wrong_image"],
            "reason": item["reason"], "status": item["status"], "chosen": item["chosen"],
            "candidates": item["candidates"],
            "state": now.get("state", "") if now else "removed",
            "container_status": now.get("status", "") if now else "",
        }

    def get_image_suggestions(self, query, body):
        """GET /api/image-suggestions: names that could not be pulled, with the nearby images found."""
        containers = self.watcher.list_containers()[2]
        return 200, {"suggestions": [self.image_view(item, containers) for item in store.load_image_suggestions()]}

    def get_image_suggestion(self, query, body, suggestion_id):
        """GET /api/image-suggestions/<id>: the suggestion plus, for each candidate, the file change it needs."""
        item = self.find_image_suggestion(suggestion_id)
        view = self.image_view(item, self.watcher.list_containers()[2])
        view.update(folder=item["folder"], files=[], job=self.image_jobs.get(item["id"]))
        if item["folder"] and os.path.isdir(item["folder"]):
            for candidate in item["candidates"]:
                candidate["files"] = sourcefix.describe_image_source(item["folder"], item["wrong_image"],
                                                                     candidate["image"])
            view["candidates"] = item["candidates"]
        return 200, {"suggestion": view}

    def post_image_folder(self, query, body, suggestion_id):
        """POST /api/image-suggestions/<id>/folder {"folder"}: the owner says where the source is."""
        item = self.find_image_suggestion(suggestion_id)
        try:
            folder = sourcefix.check_folder(need_object(body).get("folder"))
        except sourcefix.SourceError as error:
            raise ApiError(400, str(error))
        store.update_image_suggestion(item["container"], folder=folder)
        return 200, {"folder": folder}

    def post_image_choose(self, query, body, suggestion_id):
        """
        POST /api/image-suggestions/<id>/choose {"image", "file", "hash", "confirm": true}:
        the owner picks one of the suggested images. "file" and "hash" are optional (a
        container started with `docker run` has no file). Runs in the background; poll the suggestion.
        """
        item = self.find_image_suggestion(suggestion_id)
        options = need_object(body)
        if options.get("confirm") is not True:
            raise ApiError(400, "Confirm the change first.")
        chosen = options.get("image")
        if chosen not in [candidate["image"] for candidate in item["candidates"]]:
            raise ApiError(400, "Choose one of the suggested images.")
        name, expected = options.get("file") or "", options.get("hash") or ""
        if name and (not item["folder"] or not isinstance(name, str) or not isinstance(expected, str)):
            raise ApiError(400, "Choose the source folder and file first.")

        with self.checks_lock:
            if self.fix_running():
                raise ApiError(409, "Another fix is still running.")
            job = {"state": "running", "message": "Starting"}
            self.image_jobs[item["id"]] = job
        threading.Thread(target=self.run_image_fix, args=(item, chosen, name, expected, job), daemon=True).start()
        return 202, {"job": job}

    def run_image_fix(self, item, chosen, name, expected, job):
        """Thread body of post_image_choose."""
        def progress(text):
            job["message"] = text

        try:
            job["message"] = sourcefix.apply_image_fix(
                self.docker_factory(), item["container"], item["wrong_image"], chosen, item["folder"], name,
                expected, progress)
            job["state"] = "done"
            store.update_image_suggestion(item["container"], status="applied", chosen=chosen)
        except sourcefix.SourceError as error:
            job.update(state="failed", message=str(error))
        except Exception as error:
            job.update(state="failed", message="Something went wrong: " + type(error).__name__ + ": " + str(error))
        store.save_event("info", "image-fix", item["container"] + ": " + job["message"][:500])

    # -- the image names in a project folder ---------------------------------

    def start_source_check(self, query, body):
        """
        POST /api/source-check {"folder", "test"?}: check the FROM and image: lines in a background thread (nearest real
        images are sandbox-tested unless test is false). Answers 202 with the id; poll GET /api/source-check/<id>. One at a time.
        """
        options = need_object(body)
        test = options.get("test", True)
        if not isinstance(test, bool):
            raise ApiError(400, "'test' must be true or false.")
        try:
            folder = sourcefix.check_folder(options.get("folder"))
        except sourcefix.SourceError as error:
            raise ApiError(400, str(error))

        with self.checks_lock:
            if any(job["state"] == "running" for job in self.source_checks.values()):
                raise ApiError(409, "Another source check is still running.")
            job = {"id": secrets.token_hex(4), "folder": folder, "state": "running", "message": "Reading the files",
                   "results": [], "found": 0, "notes": []}
            self.source_checks[job["id"]] = job
            for old in list(self.source_checks)[:-20]:
                del self.source_checks[old]
        threading.Thread(target=self.run_source_check, args=(job, test), daemon=True).start()
        return 202, {"check": job}

    def run_source_check(self, job, test):
        """Thread body of start_source_check."""
        try:
            references, job["notes"] = sourcecheck.scan_project(job["folder"])
            job["found"] = len(references)
            job["message"] = "Asking the registry about " + str(len(references)) + " image name(s)"
            results = sourcecheck.check_images(self.docker_factory(), references, test=test,
                                               printer=lambda text: job.update(message=text))
            job.update(results=results, state="done", message="")
        except Exception as error:
            job.update(state="failed", message="The check could not run: " + type(error).__name__ + ": " + str(error))

    def get_source_check(self, query, body, check_id):
        """GET /api/source-check/<id>: the state and, when done, every image with its status and candidates."""
        job = self.source_checks.get(check_id)
        if job is None:
            raise ApiError(404, "There is no such check.")
        return 200, {"check": job}

    def post_source_choose(self, query, body, check_id):
        """
        POST /api/source-check/<id>/choose {"image", "to", "confirm": true}: replace the missing
        image `image` by one of its suggested images `to`, on every line that names it (a
        backup of each file is kept). Nothing is built or started.
        """
        job = self.source_checks.get(check_id)
        if job is None or job["state"] != "done":
            raise ApiError(404, "There is no finished check with that id.")
        options = need_object(body)
        if options.get("confirm") is not True:
            raise ApiError(400, "Confirm the change first.")
        item = next((entry for entry in job["results"] if entry["image"] == options.get("image")
                     and entry["status"] == "missing"), None)
        if item is None:
            raise ApiError(400, "That image is not one of the missing images of this check.")
        chosen = options.get("to")
        try:
            backups = sourcecheck.apply_choice(job["folder"], item, chosen)
        except sourcefix.SourceError as error:
            raise ApiError(400, str(error))
        item["changed_to"] = chosen
        store.save_event("info", "source-check", "Changed " + item["image"] + " to " + chosen + " in " + job["folder"])
        return 200, {"changed": len(backups), "backups": backups, "check": job}

    # -- settings ------------------------------------------------------------

    def get_settings(self, query, body):
        """GET /api/settings: every setting; secrets only say whether they are set."""
        return 200, {"settings": config.public_view(), "restart_required": False}

    def put_settings(self, query, body):
        """
        PUT /api/settings {"key": value, ...}: change settings. A wrong value rejects the whole request. New values apply
        at once; running monitoring must be restarted for alert settings (restart_required says so).
        """
        updates = need_object(body)
        try:
            config.save(updates)
        except config.ConfigError as error:
            raise ApiError(400, str(error))
        config.apply()

        running = self.watcher.status()["state"] == "running"
        return 200, {"settings": config.public_view(), "restart_required": running}

    # -- database ------------------------------------------------------------

    def get_db(self, query, body):
        """GET /api/db: path, size, schema version, integrity and row counts."""
        return 200, store.check()

    def post_backup(self, query, body):
        """POST /api/db/backup: copy the database next to itself (safe while running)."""
        path = store.backup()
        return 200, {"path": path}

    def post_prune(self, query, body):
        """POST /api/db/prune {"days": N}: delete data older than N days."""
        options = need_object(body)
        days = options.get("days")
        if isinstance(days, bool) or not isinstance(days, int) or days < 1 or days > 36500:
            raise ApiError(400, "'days' must be a whole number from 1 upwards.")
        return 200, {"removed": store.prune(days)}

    def post_truncate(self, query, body):
        """
        POST /api/db/truncate {"tickets", "snapshots", "confirm": "DELETE"}: permanently delete data. A backup is saved
        first unless "backup" is false.
        """
        options = need_object(body)
        if options.get("confirm") != "DELETE":
            raise ApiError(400, "Type DELETE to confirm.")

        tickets = options.get("tickets") is True
        snapshots = options.get("snapshots") is True
        if not (tickets or snapshots):
            raise ApiError(400, "Choose what to delete.")

        backup_path = None
        if options.get("backup", True) is not False:
            backup_path = store.backup()
        removed = store.truncate(tickets=tickets, snapshots=snapshots)
        return 200, {"removed": removed, "backup": backup_path}

    # -- notifications -------------------------------------------------------

    def get_queue(self, query, body):
        """GET /api/notify/queue: how many webhook alerts are waiting, sent or failed."""
        return 200, store.outbox_summary()

    def retry_queue(self, query, body):
        """POST /api/notify/queue/retry: queue the failed webhook alerts again."""
        return 200, {"retried": store.outbox_retry_failed()}

    def post_notify_test(self, query, body):
        """
        POST /api/notify/test {"channel": "desktop" | "webhook"}: send one test
        message on that channel. Always answers 200 with {"channel", "ok",
        "message"}; a channel that is not set up is a normal answer, not an error.
        """
        channel = need_object(body).get("channel")
        if channel == "desktop":
            return 200, self.test_desktop()
        if channel == "webhook":
            return 200, self.test_webhook()
        raise ApiError(400, "Unknown channel. Use desktop or webhook.")

    def test_desktop(self):
        """Show one test pop-up on this computer (also when pop-ups are switched off)."""
        if not desktop.is_available():
            return {"channel": "desktop", "ok": False,
                    "message": "This computer has no notify-send (Linux: install libnotify)."}
        ok, message = desktop.run(desktop.build_command("info", "test", ["Desktop notifications are working."]))
        return {"channel": "desktop", "ok": ok, "message": message}

    def test_webhook(self):
        """
        Post a test message to the saved webhook address.
        """
        if not webhook.is_configured():
            return {"channel": "webhook", "ok": False, "message": "No webhook address is set (Settings)."}

        text = notifier.format_message("info", "test message", ["The webhook is working."])
        payload = webhook.build_payload("info", "test message", ["The webhook is working."], "", text)
        try:
            webhook.send(payload)
        except webhook.WebhookError as error:
            return {"channel": "webhook", "ok": False, "message": str(error)}
        return {"channel": "webhook", "ok": True, "message": "The test message was delivered."}

    # -- pre-deploy checks ---------------------------------------------------

    def check_view(self, job):
        """
        One pre-deploy check as the page may see it. While it runs, "elapsed" is
        measured from the clock; afterwards it is the time the test really took.
        """
        running = job["state"] == "running"
        elapsed = time.monotonic() - job["started"] if running else job["elapsed"]
        return {
            "id": job["id"], "image": job["image"], "container": job["container"], "wait": job["wait"],
            "state": job["state"], "elapsed": round(min(elapsed, job["wait"]) if running else elapsed, 1),
            "reason": job["reason"], "findings": job["findings"], "exit_code": job["exit_code"],
            "logs": job["logs"], "replaced": job["replaced"],
            "can_replace": job["state"] == "passed" and bool(job["container"]) and job["replaced"] is None
                           and automation.ansible_available(),
        }

    def start_check(self, query, body):
        """
        POST /api/checks {"image", "container"?, "wait"?, "one_shot"?}: start a pre-deploy
        check of a new image in a background thread and answer 202 with its id. Only one
        check runs at a time. Poll GET /api/checks/<id> for the result.
        """
        options = need_object(body)

        image = options.get("image")
        if not isinstance(image, str) or not IMAGE_NAME.match(image.strip()):
            raise ApiError(400, "Enter an image name such as myapp:2.")
        image = image.strip()

        container = options.get("container") or ""
        if container != "" and (not isinstance(container, str) or not CONTAINER_NAME.match(container)):
            raise ApiError(400, "That is not a valid container name.")

        wait = options.get("wait", tracker.GOOD_AFTER_SECONDS)
        if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not 1 <= wait <= 600:
            raise ApiError(400, "'wait' must be between 1 and 600 seconds.")

        one_shot = options.get("one_shot", False)
        if not isinstance(one_shot, bool):
            raise ApiError(400, "'one_shot' must be true or false.")

        job = {
            "id": secrets.token_hex(4), "image": image, "container": container, "wait": float(wait),
            "one_shot": one_shot, "state": "running", "started": time.monotonic(), "elapsed": 0.0,
            "reason": "", "findings": [], "exit_code": None, "logs": "", "replaced": None, "replacing": False,
        }
        with self.checks_lock:
            if any(item["state"] == "running" for item in self.checks.values()):
                raise ApiError(409, "Another check is still running. Wait for it to finish.")
            self.checks[job["id"]] = job
            for old in sorted(self.checks.values(), key=lambda item: item["started"])[:-CHECKS_KEPT]:
                del self.checks[old["id"]]

        threading.Thread(target=self.run_check, args=(job,), daemon=True).start()
        return 202, {"check": self.check_view(job)}

    def run_check(self, job):
        """
        Background thread of one check: run the test and record how it ended. Whatever
        goes wrong, the check always ends in a final state, never stays "running".
        """
        store.save_event("info", "check", "Pre-deploy check of " + job["image"] + " started.")
        try:
            client = self.docker_factory()
            client.ping()

            settings = {}
            if job["container"]:
                try:
                    attrs = client.containers.get(job["container"]).attrs
                except docker.errors.NotFound:
                    raise ApiError(404, "There is no container called '" + job["container"] + "'.")
                try:
                    image_config = client.images.get(attrs["Image"]).attrs["Config"]
                except docker.errors.DockerException:
                    image_config = {}
                settings = preflight.candidate_settings(attrs, image_config)

            result = preflight.run_candidate(client, job["image"], settings, job["wait"], one_shot=job["one_shot"],
                                             base=job["container"] or job["image"])
            evidence = result["evidence"] or {}
            with self.checks_lock:
                job.update(reason=result["reason"], findings=result["findings"], elapsed=result["elapsed"],
                           exit_code=evidence.get("exit_code"), logs=(evidence.get("logs") or "")[-4000:],
                           state="error" if result["error"] else "passed" if result["passed"] else "failed")
        except ApiError as error:
            with self.checks_lock:
                job.update(state="error", reason=error.message)
        except Exception as error:
            with self.checks_lock:
                job.update(state="error", reason="The check could not run: " + type(error).__name__ + ": " + str(error)[:160])

        store.save_event("info", "check", "Pre-deploy check of " + job["image"] + ": " + job["state"] +
                         (" (" + job["reason"] + ")" if job["reason"] else "") + ".")

    def get_check(self, query, body, check_id):
        """GET /api/checks/<id>: the state of a check (poll it every second or two)."""
        with self.checks_lock:
            job = self.checks.get(check_id)
            if job is None:
                raise ApiError(404, "There is no such check (it may be too old).")
            return 200, {"check": self.check_view(job)}

    def replace_check(self, query, body, check_id):
        """
        POST /api/checks/<id>/replace {"confirm": true}: replace the container of a PASSED check with the tested image; the
        old one is kept as "<name>-previous-<time>". Needs confirm and Ansible, and never happens as part of the test.
        """
        options = need_object(body)
        if options.get("confirm") is not True:
            raise ApiError(400, "Confirm the replacement first.")

        with self.checks_lock:
            job = self.checks.get(check_id)
            if job is None:
                raise ApiError(404, "There is no such check (it may be too old).")
            if job["state"] != "passed" or not job["container"]:
                raise ApiError(409, "Only a passed check that names a container can replace it.")
            if job["replaced"] is not None or job["replacing"]:
                raise ApiError(409, "This check was already used to replace the container.")
            if not automation.ansible_available():
                raise ApiError(409, "Replacing needs Ansible, which was not found on this computer.")
            job["replacing"] = True

        try:
            client = self.docker_factory()
            ok, message = preflight.replace_container(client, job["container"], job["image"])
        except Exception as error:
            ok, message = False, "The replacement could not run: " + type(error).__name__ + ": " + str(error)[:160]

        with self.checks_lock:
            job["replacing"] = False
            if ok:
                job["replaced"] = {"ok": True, "message": message}
        store.save_event("info" if ok else "warning", "check", "Replace " + job["container"] + " with " + job["image"] + ": " + message)
        return (200 if ok else 409), {"ok": ok, "message": message, "check": self.check_view(job)}


def make_handler(server):
    """
    Build the request handler class for `server` (an ApiServer). A class is
    needed because the standard library creates one handler per request.
    """

    class Handler(BaseHTTPRequestHandler):
        """Answers one HTTP request: checks it, then serves the API or a file."""

        server_version = "DockerSentinel"
        sys_version = ""

        def log_message(self, *arguments):
            """Do not print a line per request (the terminal belongs to Sentinel)."""

        def send_bytes(self, status, content_type, data, extra=None):
            """Send a complete response with the safety headers every answer carries."""
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:")
            for name, value in (extra or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def send_json(self, status, payload):
            """Send `payload` as JSON. API answers are never cached."""
            data = json.dumps(payload).encode("utf-8")
            self.send_bytes(status, "application/json; charset=utf-8", data, {"Cache-Control": "no-store"})

        def send_error_json(self, status, message):
            """Send {"error": message} with the given status."""
            self.send_json(status, {"error": message})

        def read_json_body(self):
            """
            Read and decode the JSON request body. Returns None when there is
            no body. Raises ApiError for a body that is too big, not JSON, or
            sent with another content type.
            """
            length_text = self.headers.get("Content-Length", "0")
            try:
                length = int(length_text)
            except ValueError:
                raise ApiError(400, "Bad Content-Length.")
            if length < 0:
                raise ApiError(400, "Bad Content-Length.")
            if length > MAX_BODY_BYTES:
                raise ApiError(413, "The request is too large.")
            if length == 0:
                return None

            content_type = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if content_type != "application/json":
                raise ApiError(415, "Send the body as application/json.")

            raw = self.rfile.read(length)
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                raise ApiError(400, "The body is not valid JSON.")

        def handle_api(self, method, parts):
            """
            Run one /api request: token, Origin, body, route. Every failure
            becomes a JSON error; an unexpected one is logged and answered
            with a plain 500 (details never leave the computer).
            """
            if not server.token_ok(self.headers.get("X-Sentinel-Token", "")):
                self.send_error_json(401, "Missing or wrong access token. Open the address printed by 'sentinel gui'.")
                return

            if method != "GET":
                origin = self.headers.get("Origin")
                if origin is not None and origin not in server.allowed_origins():
                    self.send_error_json(403, "Requests from other sites are not allowed.")
                    return

            try:
                body = self.read_json_body()
                query = urllib.parse.parse_qs(parts.query)
                status, payload = server.dispatch(method, parts.path, query, body)
                self.send_json(status, payload)
            except ApiError as error:
                self.send_error_json(error.status, error.message)
            except Exception as error:
                try:
                    store.save_event("error", "api", method + " " + parts.path + " failed: " +
                                     type(error).__name__ + ": " + str(error))
                except Exception:
                    pass
                self.send_error_json(500, "Something went wrong. See the activity log.")

        def serve_static(self, path):
            """
            Send a file of the built page. Only files inside the static folder
            are ever served (no "..", no links pointing outside).
            """
            relative = urllib.parse.unquote(path).lstrip("/")
            if relative == "":
                relative = "index.html"

            root = os.path.realpath(server.static_dir)
            try:
                if "\x00" in relative:
                    raise ValueError("null byte in path")
                target = os.path.realpath(os.path.join(root, relative))
                inside = target == root or target.startswith(root + os.sep)
                found = inside and os.path.isfile(target)
            except (ValueError, OSError):
                found = False       # a path the operating system cannot even look up

            if not found:
                if relative == "index.html":
                    self.send_bytes(200, CONTENT_TYPES[".html"], MISSING_FRONTEND.encode("utf-8"),
                                    {"Cache-Control": "no-store"})
                else:
                    self.send_error_json(404, "Not found.")
                return

            extension = os.path.splitext(target)[1].lower()
            content_type = CONTENT_TYPES.get(extension, "application/octet-stream")
            with open(target, "rb") as handle:
                data = handle.read()
            # Built files have a hash in their name, so they may be cached; the page itself must not be.
            cache = "no-store" if extension == ".html" else "public, max-age=31536000, immutable"
            self.send_bytes(200, content_type, data, {"Cache-Control": cache})

        def handle_any(self, method):
            """
            Entry point for every request: check the Host header, then send
            /api/... to the API and everything else (GET only) to the page.
            """
            host = self.headers.get("Host", "")
            if host not in server.allowed_hosts():
                self.send_error_json(403, "Unexpected Host header.")
                return

            parts = urllib.parse.urlsplit(self.path)
            if parts.path.startswith("/api/"):
                self.handle_api(method, parts)
            elif method == "GET":
                self.serve_static(parts.path)
            else:
                self.send_error_json(405, "That method is not allowed here.")

        def do_GET(self):
            """Handle GET."""
            self.handle_any("GET")

        def do_POST(self):
            """Handle POST."""
            self.handle_any("POST")

        def do_PUT(self):
            """Handle PUT."""
            self.handle_any("PUT")

        def do_DELETE(self):
            """Handle DELETE."""
            self.handle_any("DELETE")

    return Handler
