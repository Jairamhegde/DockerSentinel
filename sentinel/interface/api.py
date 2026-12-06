"""
Local API and web server for the graphical interface.

"sentinel gui" starts this server on the user's own computer (127.0.0.1 only)
and opens the page in the browser. The page (built from the "frontend" folder,
copied to interface/static/) talks to this file over JSON:

    GET  /api/status                      monitoring state + what is set up
    POST /api/watcher/start | stop        switch monitoring on / off
    GET  /api/containers                  all containers
    GET  /api/tickets[/<id>]              saved problems
    GET  /api/actions   /api/events       recovery history, activity log
    GET/PUT /api/settings                 settings (secrets are never sent back)
    GET  /api/db                          database health
    POST /api/db/backup | prune | truncate
    GET/POST /api/users, DELETE /api/users/<phone>, GET /api/subscribers
    POST /api/notify/test                 send a test Telegram message

Why it is safe to run next to a browser (the API can restart containers, so
a random website must not be able to drive it):
  - it only listens on 127.0.0.1, never on the network;
  - every /api request needs the random token created at start-up, sent in a
    header (a website cannot add that header to a request to us);
  - the Host header must be the local address (stops DNS-rebinding), and a
    browser's Origin header, when present on a change request, must be too;
  - request bodies are limited in size and must be JSON.
Only the standard library is used.
"""

import hmac
import json
import os
import platform
import re
import secrets
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sentinel import config
from sentinel.accounts import subscribers, users
from sentinel.notifications import bot, notifier, webhook, mailer
from sentinel.recovery import automation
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
    The local web server: JSON API plus the static page.

    Create it with the Watcher it controls, call start(), open `url` in the
    browser, call stop() when done.
    """

    HOST = "127.0.0.1"

    def __init__(self, watcher, port=8765, token=None, static_dir=None):
        """
        watcher     the Watcher that is started / stopped / read
        port        preferred port; if it is busy the next free one is used
        token       the session token (random by default; tests pass their own)
        static_dir  folder with the built page (defaults to interface/static)
        """
        self.watcher = watcher
        self.preferred_port = port
        self.token = token or secrets.token_urlsafe(24)
        self.static_dir = static_dir or STATIC_DIR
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
            ("GET", r"/api/containers", self.get_containers),
            ("GET", r"/api/tickets", self.get_tickets),
            ("GET", r"/api/tickets/(\d+)", self.get_ticket),
            ("GET", r"/api/actions", self.get_actions),
            ("GET", r"/api/events", self.get_events),
            ("GET", r"/api/settings", self.get_settings),
            ("PUT", r"/api/settings", self.put_settings),
            ("GET", r"/api/db", self.get_db),
            ("POST", r"/api/db/backup", self.post_backup),
            ("POST", r"/api/db/prune", self.post_prune),
            ("POST", r"/api/db/truncate", self.post_truncate),
            ("GET", r"/api/users", self.get_users),
            ("POST", r"/api/users", self.post_user),
            ("DELETE", r"/api/users/([^/]+)", self.delete_user),
            ("GET", r"/api/subscribers", self.get_subscribers),
            ("POST", r"/api/notify/test", self.post_notify_test),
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
                "telegram": notifier.is_configured(),
                "webhook": webhook.is_configured(),
                "email": mailer.is_configured(),
                "database": version,
                "database_warning": store.path_warning(),
                "users": len(users.list_users()),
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

    def get_containers(self, query, body):
        """
        GET /api/containers: every container with its state. When Docker
        cannot be reached this still answers 200 with docker_ok = false and
        the reason, so the page can explain it instead of showing an error.
        """
        docker_ok, error, rows = self.watcher.list_containers()
        return 200, {"docker_ok": docker_ok, "error": error, "containers": rows}

    # -- history -------------------------------------------------------------

    def get_tickets(self, query, body):
        """GET /api/tickets?limit=50: the most recent problems, newest first."""
        limit = int_param(query, "limit", 50, 1, 500)
        return 200, {"tickets": [short_ticket(row) for row in store.load_history(limit)]}

    def get_ticket(self, query, body, ticket_id):
        """GET /api/tickets/<id>: one problem with its findings and last log lines."""
        ticket = store.get_ticket(int(ticket_id))
        if ticket is None:
            raise ApiError(404, "There is no ticket #" + ticket_id + ".")
        return 200, {"ticket": ticket}

    def get_actions(self, query, body):
        """GET /api/actions?limit=100: what Sentinel did to recover containers."""
        return 200, {"actions": store.load_actions(int_param(query, "limit", 100, 1, 500))}

    def get_events(self, query, body):
        """
        GET /api/events?limit=200&after=<id>: the activity log, newest first.
        With after=<id> only lines newer than that id are returned.
        """
        limit = int_param(query, "limit", 200, 1, 1000)
        after = int_param(query, "after", 0, 0, 2 ** 62)
        return 200, {"events": store.load_events(limit, after)}

    # -- settings ------------------------------------------------------------

    def get_settings(self, query, body):
        """GET /api/settings: every setting; secrets only say whether they are set."""
        return 200, {"settings": config.public_view(), "restart_required": False}

    def put_settings(self, query, body):
        """
        PUT /api/settings {"key": value, ...}: change settings. A wrong value
        rejects the whole request (nothing is saved). The new values apply
        straight away; monitoring that is running must be restarted for
        alert settings to take effect (restart_required says so).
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
        POST /api/db/truncate: permanently delete data. The caller must send
        "confirm": "DELETE" (the page asks the user to type it). A backup is
        saved first unless "backup": false.

        Body: {"tickets": bool, "snapshots": bool, "accounts": bool, "confirm": "DELETE"}
        """
        options = need_object(body)
        if options.get("confirm") != "DELETE":
            raise ApiError(400, "Type DELETE to confirm.")

        tickets = options.get("tickets") is True
        snapshots = options.get("snapshots") is True
        accounts = options.get("accounts") is True
        if not (tickets or snapshots or accounts):
            raise ApiError(400, "Choose what to delete.")

        backup_path = None
        if options.get("backup", True) is not False:
            backup_path = store.backup()
        removed = store.truncate(tickets=tickets, snapshots=snapshots, accounts=accounts)
        return 200, {"removed": removed, "backup": backup_path}

    # -- people --------------------------------------------------------------

    def get_users(self, query, body):
        """GET /api/users: people who receive Telegram alerts (phone numbers masked for display)."""
        rows = []
        for user in users.list_users():
            rows.append({
                "phone": user["phone"],
                "phone_masked": users.mask_phone(user["phone"]),
                "name": user["name"],
                "role": user["role"],
                "status": user["status"],
                "alert_types": user["alert_types"],
                "containers": user["containers"],
                "muted_until": user["muted_until"],
                "registered_at": user["registered_at"],
            })
        return 200, {"users": rows}

    def post_user(self, query, body):
        """POST /api/users {"phone", "name", "admin"}: allow a phone number to register."""
        options = need_object(body)
        phone = options.get("phone")
        name = options.get("name")
        if not isinstance(phone, str) or not isinstance(name, str) or name.strip() == "" or len(name) > 80:
            raise ApiError(400, "Enter a phone number and a name.")
        try:
            user, created = users.add_user(phone, name.strip(), options.get("admin") is True)
        except users.PhoneError as error:
            raise ApiError(400, str(error))
        return (201 if created else 200), {"phone_masked": users.mask_phone(user["phone"]), "created": created}

    def delete_user(self, query, body, phone):
        """DELETE /api/users/<phone>: remove a person."""
        try:
            removed = users.remove_user(urllib.parse.unquote(phone))
        except users.PhoneError as error:
            raise ApiError(400, str(error))
        if not removed:
            raise ApiError(404, "There is no such user.")
        return 200, {"removed": True}

    def get_subscribers(self, query, body):
        """GET /api/subscribers: people who signed up on the web page (their link codes are not sent)."""
        rows = []
        for item in subscribers.list_all():
            rows.append({
                "name": item["name"],
                "email": item["email"],
                "telegram": bool(item["chat_id"]),
                "active": bool(item["active"]),
                "created_at": item["created_at"],
            })
        return 200, {"subscribers": rows}

    def post_notify_test(self, query, body):
        """
        POST /api/notify/test: send a test message to every registered
        Telegram user and report who got it.
        """
        if not notifier.is_configured():
            return 200, {"configured": False, "sent": [], "failed": [],
                         "message": "The Telegram bot token is not set (Settings)."}

        username = bot.bot_username()
        if username == "":
            return 200, {"configured": True, "bot": "", "sent": [], "failed": [],
                         "message": "Telegram refused the token. Check it in Settings."}

        text = notifier.format_message("info", "test message", [
            "Telegram alerts are working. Send /status to see what you receive.",
        ])
        sent = []
        failed = []
        for user in users.list_users():
            if user["status"] != users.STATUS_ACTIVE:
                continue
            try:
                notifier.send_message(user["chat_id"], text)
                sent.append(user["name"])
            except notifier.TelegramError as error:
                failed.append({"name": user["name"], "error": str(error)})
        return 200, {"configured": True, "bot": username, "sent": sent, "failed": failed, "message": ""}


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
