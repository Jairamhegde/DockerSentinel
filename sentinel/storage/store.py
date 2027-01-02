"""
Saves diagnoses, snapshots, actions, events and the webhook queue in one SQLite file (~/.docker-sentinel/sentinel.db,
or SENTINEL_DB). The schema is versioned (MIGRATIONS), the file can be copied while running, and nothing is deleted
unless the owner asks (retention setting, prune, truncate). See docs/database.md.
"""

import json
import os
import sqlite3
from datetime import datetime, timedelta

from sentinel.diagnosis.redact import has_secret, redact, redact_all, redact_snapshot


def default_data_dir():
    """
    The folder where Sentinel keeps its files: "~/.docker-sentinel" on Linux and macOS, the per-user application data
    folder (LOCALAPPDATA, in a DockerSentinel subfolder) on Windows.
    """
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        return os.path.join(base, "DockerSentinel")
    return os.path.join(os.path.expanduser("~"), ".docker-sentinel")


DEFAULT_DB_PATH = os.path.join(default_data_dir(), "sentinel.db")

# The activity log (table "events") is a rolling log: only the newest rows are
# kept, so a noisy container can never fill the disk. Tickets are never capped.
MAX_EVENTS = 20000

# How long old data is kept (days). 0 = forever: nothing is ever deleted
# automatically. Data is only removed when SENTINEL_RETENTION_DAYS is set on
# purpose, or by hand with "sentinel db prune" / "sentinel db truncate".
DEFAULT_RETENTION_DAYS = 0
# How many distinct good image versions to keep per app per host for rollback.
DEFAULT_KEEP_VERSIONS = 5

# Schema migrations, applied in order. The database remembers how many were
# applied in "PRAGMA user_version". NEVER edit an entry that was released:
# add a new one at the end instead. Every entry is a list of SQL statements.
MIGRATIONS = [
    # 1: the original schema (also creates the account tables, so that every
    #    table of the database is defined in this one place).
    [
        """
        CREATE TABLE IF NOT EXISTS diagnoses (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            detected_at    TEXT NOT NULL,
            container_id   TEXT NOT NULL,
            container_name TEXT NOT NULL,
            image          TEXT NOT NULL,
            trigger        TEXT NOT NULL,
            exit_code      INTEGER NOT NULL,
            oom_killed     INTEGER NOT NULL,
            error          TEXT NOT NULL,
            finished_at    TEXT NOT NULL,
            findings       TEXT NOT NULL,
            logs           TEXT NOT NULL,
            UNIQUE (container_id, finished_at, trigger)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS snapshots (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            app_key      TEXT NOT NULL,
            container_id TEXT NOT NULL UNIQUE,
            taken_at     TEXT NOT NULL,
            status       TEXT NOT NULL,
            data         TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS subscribers (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            name          TEXT NOT NULL,
            email         TEXT NOT NULL UNIQUE,
            want_telegram INTEGER NOT NULL,
            token         TEXT NOT NULL UNIQUE,
            chat_id       INTEGER UNIQUE,
            active        INTEGER NOT NULL DEFAULT 1,
            created_at    TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS users (
            phone         TEXT PRIMARY KEY,
            name          TEXT NOT NULL,
            role          TEXT NOT NULL,
            status        TEXT NOT NULL,
            chat_id       INTEGER UNIQUE,
            telegram_name TEXT NOT NULL DEFAULT '',
            alert_types   TEXT NOT NULL,
            containers    TEXT,
            muted_until   TEXT,
            added_at      TEXT NOT NULL,
            registered_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS settings (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """,
    ],
    # 2: indexes for the lookups done on every failure and by "history".
    [
        "CREATE INDEX IF NOT EXISTS idx_snapshots_app ON snapshots (app_key, status, taken_at)",
        "CREATE INDEX IF NOT EXISTS idx_diagnoses_detected ON diagnoses (detected_at)",
    ],
    # 3: what Sentinel did (recovery attempts and their outcome) and a rolling
    #    activity log. Both are shown in the desktop / web interface.
    [
        """
        CREATE TABLE IF NOT EXISTS actions (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            at        TEXT NOT NULL,
            container TEXT NOT NULL,
            action    TEXT NOT NULL,
            attempt   INTEGER NOT NULL DEFAULT 0,
            result    TEXT NOT NULL,
            detail    TEXT NOT NULL DEFAULT ''
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_actions_at ON actions (at)",
        """
        CREATE TABLE IF NOT EXISTS events (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            at      TEXT NOT NULL,
            level   TEXT NOT NULL,
            source  TEXT NOT NULL,
            message TEXT NOT NULL
        )
        """,
    ],
    # 4: start commands Sentinel corrected (or has a tested suggestion for),
    #    shown on the "Source fixes" page so the user can fix the source too.
    [
        """
        CREATE TABLE IF NOT EXISTS corrections (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            at             TEXT NOT NULL,
            container      TEXT NOT NULL UNIQUE,
            image          TEXT NOT NULL,
            old_command    TEXT NOT NULL,
            new_command    TEXT NOT NULL,
            reason         TEXT NOT NULL,
            applied        INTEGER NOT NULL DEFAULT 0,
            kept           TEXT NOT NULL DEFAULT '',
            folder         TEXT NOT NULL DEFAULT '',
            suggested      TEXT NOT NULL DEFAULT ''
        )
        """,
    ],
    # 5: alerts waiting to be delivered to the webhook (see notifications/outbox.py).
    [
        """
        CREATE TABLE IF NOT EXISTS outbox (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id   TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            payload    TEXT NOT NULL,
            status     TEXT NOT NULL DEFAULT 'pending',
            attempts   INTEGER NOT NULL DEFAULT 0,
            next_try   TEXT NOT NULL,
            error      TEXT NOT NULL DEFAULT ''
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_outbox_due ON outbox (status, next_try)",
    ],
    # 6: Telegram and e-mail alerts were removed. Their people (phone numbers,
    #    addresses) and state are deleted.
    [
        "DROP TABLE IF EXISTS subscribers",
        "DROP TABLE IF EXISTS users",
        "DROP TABLE IF EXISTS settings",
    ],
    # 7: images Sentinel found near a name that could not be pulled (typo), with their
    #    test results, for the developer to choose from on the "Source fixes" page.
    [
        """
        CREATE TABLE IF NOT EXISTS image_suggestions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            at          TEXT NOT NULL,
            container   TEXT NOT NULL UNIQUE,
            wrong_image TEXT NOT NULL,
            candidates  TEXT NOT NULL,
            reason      TEXT NOT NULL,
            status      TEXT NOT NULL DEFAULT 'pending',
            chosen      TEXT NOT NULL DEFAULT '',
            folder      TEXT NOT NULL DEFAULT ''
        )
        """,
    ],
    [
        """CREATE TABLE hosts (
            id TEXT PRIMARY KEY,
            name TEXT UNIQUE NOT NULL COLLATE NOCASE,
            address TEXT NOT NULL COLLATE NOCASE,
            username TEXT NOT NULL,
            port INTEGER NOT NULL,
            UNIQUE(address, port)
        )""",
    ],
    # Host identity survives deregistration. Legacy records belong to the local watcher.
    [
        "ALTER TABLE diagnoses RENAME TO old_diagnoses",
        """CREATE TABLE diagnoses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            detected_at TEXT NOT NULL, container_id TEXT NOT NULL,
            container_name TEXT NOT NULL, image TEXT NOT NULL, trigger TEXT NOT NULL,
            exit_code INTEGER NOT NULL, oom_killed INTEGER NOT NULL, error TEXT NOT NULL,
            finished_at TEXT NOT NULL, findings TEXT NOT NULL, logs TEXT NOT NULL,
            host_id TEXT NOT NULL DEFAULT 'local',
            UNIQUE(host_id, container_id, finished_at, trigger)
        )""",
        "INSERT INTO diagnoses SELECT *, 'local' FROM old_diagnoses",
        """UPDATE sqlite_sequence SET seq = MAX(seq, COALESCE(
            (SELECT seq FROM sqlite_sequence WHERE name='old_diagnoses'), 0))
            WHERE name='diagnoses'""",
        "DROP TABLE old_diagnoses",
        "CREATE INDEX idx_diagnoses_detected ON diagnoses (detected_at)",
        "ALTER TABLE snapshots RENAME TO old_snapshots",
        """CREATE TABLE snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT, app_key TEXT NOT NULL,
            container_id TEXT NOT NULL, taken_at TEXT NOT NULL, status TEXT NOT NULL,
            data TEXT NOT NULL, host_id TEXT NOT NULL DEFAULT 'local',
            UNIQUE(host_id, container_id)
        )""",
        "INSERT INTO snapshots SELECT *, 'local' FROM old_snapshots",
        "DROP TABLE old_snapshots",
        "CREATE INDEX idx_snapshots_app ON snapshots (host_id, app_key, status, taken_at)",
        "ALTER TABLE actions ADD COLUMN host_id TEXT NOT NULL DEFAULT 'local'",
        "ALTER TABLE events ADD COLUMN host_id TEXT NOT NULL DEFAULT 'local'",
    ],
    # 10: scope corrections and image suggestions by host so same-named containers do not collide.
    [
        "ALTER TABLE corrections RENAME TO old_corrections",
        """CREATE TABLE corrections (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            at             TEXT NOT NULL,
            container      TEXT NOT NULL,
            image          TEXT NOT NULL,
            old_command    TEXT NOT NULL,
            new_command    TEXT NOT NULL,
            reason         TEXT NOT NULL,
            applied        INTEGER NOT NULL DEFAULT 0,
            kept           TEXT NOT NULL DEFAULT '',
            folder         TEXT NOT NULL DEFAULT '',
            suggested      TEXT NOT NULL DEFAULT '',
            host_id        TEXT NOT NULL DEFAULT 'local',
            UNIQUE (host_id, container)
        )""",
        """INSERT INTO corrections
            (id, at, container, image, old_command, new_command, reason, applied, kept, folder, suggested, host_id)
            SELECT id, at, container, image, old_command, new_command, reason, applied, kept, folder, suggested, 'local'
            FROM old_corrections""",
        """UPDATE sqlite_sequence SET seq = MAX(seq, COALESCE(
            (SELECT seq FROM sqlite_sequence WHERE name='old_corrections'), 0))
            WHERE name='corrections'""",
        "DROP TABLE old_corrections",
        "ALTER TABLE image_suggestions RENAME TO old_image_suggestions",
        """CREATE TABLE image_suggestions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            at          TEXT NOT NULL,
            container   TEXT NOT NULL,
            wrong_image TEXT NOT NULL,
            candidates  TEXT NOT NULL,
            reason      TEXT NOT NULL,
            status      TEXT NOT NULL DEFAULT 'pending',
            chosen      TEXT NOT NULL DEFAULT '',
            folder      TEXT NOT NULL DEFAULT '',
            host_id     TEXT NOT NULL DEFAULT 'local',
            UNIQUE (host_id, container)
        )""",
        """INSERT INTO image_suggestions
            (id, at, container, wrong_image, candidates, reason, status, chosen, folder, host_id)
            SELECT id, at, container, wrong_image, candidates, reason, status, chosen, folder, 'local'
            FROM old_image_suggestions""",
        """UPDATE sqlite_sequence SET seq = MAX(seq, COALESCE(
            (SELECT seq FROM sqlite_sequence WHERE name='old_image_suggestions'), 0))
            WHERE name='image_suggestions'""",
        "DROP TABLE old_image_suggestions",
    ],
]


def get_db_path():
    path = os.environ.get("SENTINEL_DB")
    if path is None or path == "":
        path = DEFAULT_DB_PATH
    return path


def connect():
    """
    Open the database (creating the folder and upgrading the schema). WAL journal and a 10 s busy timeout make it safe
    for several threads (watcher, interface, recovery workers) to use it at the same time.
    """
    path = get_db_path()
    folder = os.path.dirname(path)
    if folder != "":
        os.makedirs(folder, exist_ok=True)

    is_new_file = not os.path.exists(path)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 10000")
    try:
        connection.execute("PRAGMA journal_mode = WAL")
    except sqlite3.DatabaseError:
        pass    # some file systems (network drives) cannot do WAL: keep the default
    connection.execute("PRAGMA synchronous = NORMAL")
    connection.execute("PRAGMA foreign_keys = ON")

    if is_new_file:
        try:
            os.chmod(path, 0o600)   # it holds sign-up tokens: only the owner reads it
        except OSError:
            pass

    try:
        migrate(connection, None if is_new_file else path)   # a brand-new file has nothing to protect
    except Exception:
        connection.close()
        raise

    return connection


def schema_version(connection):
    return connection.execute("PRAGMA user_version").fetchone()[0]


def migrate(connection, path=None):
    """
    Apply every migration the database has not had yet, each in its own transaction. Before changing a database that
    already has data, a copy is saved as "<file>.before-v<N>".
    """
    if schema_version(connection) >= len(MIGRATIONS):
        return

    old_isolation = connection.isolation_level
    connection.isolation_level = None       # we control BEGIN / COMMIT ourselves
    try:
        while True:
            connection.execute("BEGIN IMMEDIATE")   # one process migrates at a time
            version = schema_version(connection)
            if version >= len(MIGRATIONS):
                connection.execute("COMMIT")
                return

            if version > 0 and path is not None:
                copy_before_migration(path, version + 1)

            try:
                for statement in MIGRATIONS[version]:
                    connection.execute(statement)
                connection.execute("PRAGMA user_version = " + str(version + 1))
                connection.execute("COMMIT")
            except Exception:
                connection.execute("ROLLBACK")
                raise
    finally:
        connection.isolation_level = old_isolation


def copy_before_migration(path, new_version):
    backup = path + ".before-v" + str(new_version)
    if os.path.exists(backup):
        return
    try:
        source = sqlite3.connect(path)
        target = sqlite3.connect(backup)
        try:
            source.backup(target)       # consistent copy, also when a WAL file exists
        finally:
            target.close()
            source.close()
        os.chmod(backup, 0o600)
    except (OSError, sqlite3.Error):
        pass    # a missing safety copy must not stop the program from starting


def retention_days():
    text = os.environ.get("SENTINEL_RETENTION_DAYS")
    if text is None or text.strip() == "":
        return DEFAULT_RETENTION_DAYS
    try:
        return int(text)
    except ValueError:
        return DEFAULT_RETENTION_DAYS


def keep_good_versions():
    text = os.environ.get("SENTINEL_KEEP_VERSIONS")
    if text is None or text.strip() == "":
        return DEFAULT_KEEP_VERSIONS
    try:
        value = int(text)
    except ValueError:
        return DEFAULT_KEEP_VERSIONS
    return max(1, value)


def protected_good_snapshot_ids(connection, keep=None):
    """Row IDs of the newest good snapshot for each of the latest `keep` distinct image IDs per app per host."""
    if keep is None:
        keep = keep_good_versions()
    protected = set()
    seen_images = {}
    rows = connection.execute(
        "SELECT id, host_id, app_key, data FROM snapshots "
        "WHERE status = 'good' ORDER BY taken_at DESC, id DESC"
    ).fetchall()
    for row in rows:
        try:
            image_id = (json.loads(row["data"]) or {}).get("image.id", "")
        except Exception:
            image_id = ""
        key = (row["host_id"], row["app_key"])
        images = seen_images.setdefault(key, set())
        if image_id in images:
            continue
        if len(images) >= keep:
            continue
        images.add(image_id)
        protected.add(row["id"])
    return protected


def prune(days=None, now=None):
    """
    Delete data older than `days`: diagnoses, candidate / bad snapshots, and old good snapshots except the newest
    good snapshot for each of the latest keep_good_versions() distinct images of each app. Returns {"diagnoses": n, "snapshots": n}.
    """
    if days is None:
        days = retention_days()
    if days <= 0:
        return {"diagnoses": 0, "snapshots": 0}

    if now is None:
        now = datetime.now()
    cutoff = (now - timedelta(days=days)).isoformat(timespec="seconds")

    connection = connect()

    diagnoses = connection.execute("DELETE FROM diagnoses WHERE detected_at < ?", (cutoff,)).rowcount
    connection.execute("DELETE FROM actions WHERE at < ?", (cutoff,))
    connection.execute("DELETE FROM corrections WHERE at < ?", (cutoff,))
    connection.execute("DELETE FROM image_suggestions WHERE at < ?", (cutoff,))
    connection.execute("DELETE FROM events WHERE at < ?", (cutoff,))

    protected = protected_good_snapshot_ids(connection)
    if protected:
        placeholders = ",".join("?" for _ in protected)
        snapshots = connection.execute(
            f"DELETE FROM snapshots WHERE taken_at < ? AND id NOT IN ({placeholders})",
            (cutoff, *protected),
        ).rowcount
    else:
        snapshots = connection.execute("DELETE FROM snapshots WHERE taken_at < ?", (cutoff,)).rowcount
    connection.commit()

    if diagnoses + snapshots > 0:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")   # give the space back
    connection.close()

    return {"diagnoses": diagnoses, "snapshots": snapshots}


def truncate(tickets=True, snapshots=True):
    """
    Delete data on purpose. Numbering restarts from 1 for the cleared tables, and clearing tickets also clears the
    recovery actions and the activity log. Returns the number of rows removed per table.
    """
    tables = []
    if tickets:
        # The recovery history and the activity log belong to the tickets.
        tables += ["diagnoses", "actions", "events", "corrections", "image_suggestions", "outbox"]
    if snapshots:
        tables.append("snapshots")

    connection = connect()
    removed = {}
    for table in tables:
        removed[table] = connection.execute("DELETE FROM " + table).rowcount
        connection.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table,))
    connection.commit()
    connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    connection.close()

    return removed


def path_warning():
    """
    A warning text if the database is somewhere it will not last, else None.
    """
    path = os.path.abspath(get_db_path())
    for temporary in ("/tmp/", "/var/tmp/", "/dev/shm/"):
        if path.startswith(temporary):
            return "The database is in " + temporary.rstrip("/") + ", which is cleared on reboot: " + path
    folder = os.path.dirname(path)
    if os.path.isdir(folder) and not os.access(folder, os.W_OK):
        return "The database folder is not writable: " + folder
    return None


def backup(destination=None):
    """
    Copy the whole database to a new file, safely while Sentinel is running
    (SQLite's online backup). Returns the path of the copy. An existing file
    is never overwritten.
    """
    if destination is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        destination = get_db_path() + ".backup-" + stamp
    if os.path.exists(destination):
        raise FileExistsError(destination + " already exists")

    folder = os.path.dirname(destination)
    if folder != "":
        os.makedirs(folder, exist_ok=True)

    source = connect()
    target = sqlite3.connect(destination)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()

    os.chmod(destination, 0o600)    # the copy holds private data too
    return destination


def info():
    """
    The cheap part of check(): path, size and schema version only. Used by
    the interface's status page, which asks every few seconds (the full
    integrity check reads the whole file and is too slow for that).
    """
    connection = connect()
    version = schema_version(connection)
    connection.close()

    path = get_db_path()
    return {"path": path, "size": os.path.getsize(path), "version": version, "latest": len(MIGRATIONS)}


def check():
    """
    Health report of the database: {"path", "size", "version", "journal_mode",
    "integrity", "rows": {table: count}}. "integrity" is "ok" when healthy.
    """
    connection = connect()

    rows = {}
    for table in ("diagnoses", "snapshots", "actions", "events", "corrections", "image_suggestions", "outbox"):
        rows[table] = connection.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]

    path = get_db_path()
    report = {
        "path": path,
        "size": os.path.getsize(path),
        "version": schema_version(connection),
        "journal_mode": connection.execute("PRAGMA journal_mode").fetchone()[0],
        "integrity": connection.execute("PRAGMA integrity_check").fetchone()[0],
        "rows": rows,
    }

    connection.close()
    return report


def save_diagnosis(trigger, evidence, findings, *, host_id="local"):
    """
    Save one diagnosis. Returns (ticket_id, is_new): is_new is False if this exact failure was already saved, so callers
    notify only new problems. It looks for an existing ticket first, so ticket numbers stay continuous.
    """
    connection = connect()

    existing_id = find_ticket(connection, trigger, evidence, host_id=host_id)
    if existing_id is not None:
        connection.close()
        return existing_id, False

    values = (
        datetime.now().isoformat(timespec="seconds"),
        evidence["id"],
        evidence["name"],
        evidence["image"],
        trigger,
        evidence["exit_code"],
        int(evidence["oom_killed"]),
        redact(evidence["error"]),
        evidence["finished_at"],
        json.dumps(redact_all(findings)),
        redact(evidence["logs"]),
        host_id,
    )

    cursor = connection.execute(
        """
        INSERT OR IGNORE INTO diagnoses
            (detected_at, container_id, container_name, image, trigger,
             exit_code, oom_killed, error, finished_at, findings, logs, host_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        values,
    )
    connection.commit()

    if cursor.rowcount == 1:
        ticket_id = cursor.lastrowid
        is_new = True
    else:
        ticket_id = find_ticket(connection, trigger, evidence, host_id=host_id)
        is_new = False

    connection.close()

    return ticket_id, is_new


def find_ticket(connection, trigger, evidence, *, host_id="local"):
    """
    Return the id of an already saved ticket for this exact failure, or None.
    """
    row = connection.execute(
        "SELECT id FROM diagnoses WHERE host_id = ? AND container_id = ? AND finished_at = ? AND trigger = ?",
        (host_id, evidence["id"], evidence["finished_at"], trigger),
    ).fetchone()

    if row is None:
        return None

    return row["id"]


def load_history(limit, *, host_id="local"):
    """
    Return the most recent diagnoses, newest first, as a list of dictionaries.
    """
    connection = connect()

    rows = connection.execute(
        "SELECT * FROM diagnoses WHERE host_id = ? ORDER BY id DESC LIMIT ?",
        (host_id, limit),
    ).fetchall()

    history = []
    for row in rows:
        item = dict(row)
        item["findings"] = json.loads(item["findings"])
        history.append(item)

    connection.close()

    return history


def get_ticket(ticket_id):
    """
    One saved diagnosis by its ticket number, or None. Same shape as the items
    of load_history() (findings already decoded).
    """
    connection = connect()
    row = connection.execute("SELECT * FROM diagnoses WHERE id = ?", (ticket_id,)).fetchone()
    connection.close()

    if row is None:
        return None

    ticket = dict(row)
    ticket["findings"] = json.loads(ticket["findings"])
    return ticket


def save_action(container, action, result, attempt=0, detail="", *, host_id="local"):
    """
    Record one thing Sentinel did or decided about a container: the action (or "incident"), the result (ok, failed,
    recovered, gave_up, suggested), the attempt number (0 if it does not apply) and a short sentence.
    """
    connection = connect()
    connection.execute(
        "INSERT INTO actions (at, container, action, attempt, result, detail, host_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (datetime.now().isoformat(timespec="seconds"), container, action, attempt, result, redact(detail)[:1000], host_id),
    )
    connection.commit()
    connection.close()


def load_actions(limit=100, *, host_id="local"):
    """
    The most recent recovery actions, newest first, as a list of dictionaries.
    """
    connection = connect()
    rows = connection.execute("SELECT * FROM actions WHERE host_id = ? ORDER BY id DESC LIMIT ?",
                              (host_id, limit)).fetchall()
    connection.close()

    return [dict(row) for row in rows]


def save_correction(container, image, old, new, reason, suggested_folder="", *, host_id="local"):
    """
    Remember a corrected start command (one per container per host, the newest wins).
    old / new are {"command": [...] or None, "entrypoint": [...] or None}.
    The source folder the user chose for this container is kept. A command holding a secret is not saved.
    """
    if any(has_secret(command[key]) for command in (old, new) for key in ("command", "entrypoint")):
        return
    connection = connect()
    connection.execute(
        "INSERT INTO corrections (at, container, image, old_command, new_command, reason, suggested, host_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (host_id, container) DO UPDATE SET at = excluded.at, "
        "image = excluded.image, old_command = excluded.old_command, new_command = excluded.new_command, "
        "reason = excluded.reason, suggested = excluded.suggested, applied = 0, kept = ''",
        (datetime.now().isoformat(timespec="seconds"), container, image, json.dumps(old), json.dumps(new),
         reason[:1000], suggested_folder, host_id),
    )
    connection.commit()
    connection.close()


def update_correction(container, *, host_id="local", **values):
    """Change applied / kept / folder of one container's correction on `host_id`."""
    allowed = [key for key in ("applied", "kept", "folder") if key in values]
    connection = connect()
    for key in allowed:
        connection.execute("UPDATE corrections SET " + key + " = ? WHERE host_id = ? AND container = ?",
                           (values[key], host_id, container))
    connection.commit()
    connection.close()


def load_corrections(correction_id=None, *, host_id="local"):
    """Every correction for `host_id`, newest first (or only the one with this id)."""
    connection = connect()
    if correction_id is None:
        rows = connection.execute("SELECT * FROM corrections WHERE host_id = ? ORDER BY at DESC, id DESC",
                                  (host_id,)).fetchall()
    else:
        rows = connection.execute("SELECT * FROM corrections WHERE id = ?", (correction_id,)).fetchall()
    connection.close()

    result = []
    for row in rows:
        item = dict(row)
        item["old_command"] = json.loads(item["old_command"])
        item["new_command"] = json.loads(item["new_command"])
        item["applied"] = bool(item["applied"])
        result.append(item)
    return result


def save_image_suggestion(container, wrong_image, candidates, reason, folder="", *, host_id="local"):
    """
    Remember the images found near a name that could not be pulled (one per
    container per host, the newest wins). `candidates` holds names, scores and test
    results only, never environment values. A folder the user already chose is kept.
    """
    connection = connect()
    connection.execute(
        "INSERT INTO image_suggestions (at, container, wrong_image, candidates, reason, folder, host_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (host_id, container) DO UPDATE SET at = excluded.at, "
        "wrong_image = excluded.wrong_image, candidates = excluded.candidates, reason = excluded.reason, "
        "status = 'pending', chosen = ''",
        (datetime.now().isoformat(timespec="seconds"), container, wrong_image, json.dumps(candidates),
         reason[:1000], folder, host_id),
    )
    connection.commit()
    connection.close()


def update_image_suggestion(container, *, host_id="local", **values):
    """Change status / chosen / folder of one container's image suggestion on `host_id`."""
    allowed = [key for key in ("status", "chosen", "folder") if key in values]
    connection = connect()
    for key in allowed:
        connection.execute("UPDATE image_suggestions SET " + key + " = ? WHERE host_id = ? AND container = ?",
                           (values[key], host_id, container))
    connection.commit()
    connection.close()


def load_image_suggestions(suggestion_id=None, *, host_id="local"):
    """Every image suggestion for `host_id`, newest first (or only the one with this id)."""
    connection = connect()
    if suggestion_id is None:
        rows = connection.execute("SELECT * FROM image_suggestions WHERE host_id = ? ORDER BY at DESC, id DESC",
                                  (host_id,)).fetchall()
    else:
        rows = connection.execute("SELECT * FROM image_suggestions WHERE id = ?", (suggestion_id,)).fetchall()
    connection.close()

    result = []
    for row in rows:
        item = dict(row)
        item["candidates"] = json.loads(item["candidates"])
        result.append(item)
    return result


# Delivered and failed messages kept for reference; older ones are removed.
OUTBOX_HISTORY = 500


def outbox_add(event_id, payload):
    now = datetime.now().isoformat(timespec="seconds")
    connection = connect()
    connection.execute("INSERT INTO outbox (event_id, created_at, payload, next_try) VALUES (?, ?, ?, ?)",
                       (event_id, now, json.dumps(payload), now))
    connection.execute("DELETE FROM outbox WHERE status != 'pending' AND id NOT IN "
                       "(SELECT id FROM outbox ORDER BY id DESC LIMIT ?)", (OUTBOX_HISTORY,))
    connection.commit()
    connection.close()


def outbox_claim(now, seconds):
    """
    The oldest pending message that is due, reserved for `seconds` so no other
    thread or program sends it at the same time. None when nothing is due.
    """
    connection = connect()
    row = connection.execute("SELECT * FROM outbox WHERE status = 'pending' AND next_try <= ? ORDER BY id LIMIT 1",
                             (now.isoformat(timespec="seconds"),)).fetchone()
    claimed = 0
    if row is not None:
        until = (now + timedelta(seconds=seconds)).isoformat(timespec="seconds")
        claimed = connection.execute("UPDATE outbox SET next_try = ? WHERE id = ? AND next_try = ?",
                                     (until, row["id"], row["next_try"])).rowcount
        connection.commit()
    connection.close()

    if claimed != 1:
        return None
    item = dict(row)
    item["payload"] = json.loads(item["payload"])
    return item


def outbox_retry(row_id, next_try, error):
    connection = connect()
    connection.execute("UPDATE outbox SET attempts = attempts + 1, next_try = ?, error = ? WHERE id = ?",
                       (next_try.isoformat(timespec="seconds"), error[:300], row_id))
    connection.commit()
    connection.close()


def outbox_finish(row_id, status, error=""):
    connection = connect()
    connection.execute("UPDATE outbox SET status = ?, attempts = attempts + 1, error = ? WHERE id = ?",
                       (status, error[:300], row_id))
    connection.commit()
    connection.close()


def outbox_retry_failed():
    """Queue every failed message again. Returns how many."""
    now = datetime.now().isoformat(timespec="seconds")
    connection = connect()
    count = connection.execute("UPDATE outbox SET status = 'pending', attempts = 0, error = '', next_try = ?, "
                               "created_at = ? WHERE status = 'failed'", (now, now)).rowcount
    connection.commit()
    connection.close()
    return count


def outbox_summary():
    """{"pending": n, "sent": n, "failed": n, "last_error": text}"""
    connection = connect()
    summary = {"pending": 0, "sent": 0, "failed": 0}
    for row in connection.execute("SELECT status, COUNT(*) AS n FROM outbox GROUP BY status"):
        summary[row["status"]] = row["n"]
    last = connection.execute("SELECT error FROM outbox WHERE error != '' AND status != 'sent' "
                              "ORDER BY id DESC LIMIT 1").fetchone()
    connection.close()
    summary["last_error"] = last["error"] if last else ""
    return summary


def save_event(level, source, message, *, host_id="local"):
    """
    Append one line to the activity log (level: info, warning, error, ticket,
    alert). Only the newest MAX_EVENTS lines are kept.
    """
    connection = connect()
    connection.execute(
        "INSERT INTO events (at, level, source, message, host_id) VALUES (?, ?, ?, ?, ?)",
        (datetime.now().isoformat(timespec="seconds"), level, source, redact(message)[:2000], host_id),
    )
    connection.execute("DELETE FROM events WHERE host_id = ? AND id <= "
                       "(SELECT id FROM events WHERE host_id = ? ORDER BY id DESC LIMIT 1 OFFSET ?)",
                       (host_id, host_id, MAX_EVENTS))
    connection.commit()
    connection.close()


def load_events(limit=200, after_id=0, *, host_id="local"):
    """
    Activity log lines with an id above `after_id`, newest first (at most
    `limit`). The interface passes the highest id it already has to get only
    the new lines.
    """
    connection = connect()
    rows = connection.execute(
        "SELECT * FROM events WHERE host_id = ? AND id > ? ORDER BY id DESC LIMIT ?",
        (host_id, after_id, limit)
    ).fetchall()
    connection.close()

    return [dict(row) for row in rows]


def good_snapshot_before(app_key, moment, *, host_id="local"):
    """The newest "good" snapshot of the app taken at or before `moment`, or None."""
    connection = connect()
    row = connection.execute(
        "SELECT taken_at, data FROM snapshots WHERE host_id = ? AND app_key = ? AND status = 'good' AND taken_at <= ? "
        "ORDER BY taken_at DESC, id DESC LIMIT 1", (host_id, app_key, moment)).fetchone()
    connection.close()
    return None if row is None else {"taken_at": row["taken_at"], "data": json.loads(row["data"])}


def save_snapshot(app_key, container_id, data, *, host_id="local"):
    """
    Save the settings of a container that just started, as a "candidate". If it already has a snapshot, "good" stays
    good (a restart does not undo that it worked); anything else becomes a fresh candidate.
    """
    data = redact_snapshot(data)
    connection = connect()
    now = datetime.now().isoformat(timespec="seconds")

    row = connection.execute(
        "SELECT status FROM snapshots WHERE host_id = ? AND container_id = ?",
        (host_id, container_id),
    ).fetchone()

    if row is None:
        connection.execute(
            "INSERT INTO snapshots (app_key, container_id, taken_at, status, data, host_id) VALUES (?, ?, ?, ?, ?, ?)",
            (app_key, container_id, now, "candidate", json.dumps(data), host_id),
        )
    elif row["status"] != "good":
        connection.execute(
            "UPDATE snapshots SET taken_at = ?, status = ?, data = ? WHERE host_id = ? AND container_id = ?",
            (now, "candidate", json.dumps(data), host_id, container_id),
        )

    connection.commit()
    connection.close()


def mark_snapshot(container_id, status, *, host_id="local"):
    """
    Turn a "candidate" into "good" or "bad". A snapshot that is already
    good is not changed, because that run really did work.
    """
    connection = connect()

    connection.execute(
        "UPDATE snapshots SET status = ? WHERE host_id = ? AND container_id = ? AND status = 'candidate'",
        (status, host_id, container_id),
    )

    connection.commit()
    connection.close()


def list_candidates(*, host_id="local"):
    connection = connect()

    rows = connection.execute(
        "SELECT container_id, app_key, taken_at FROM snapshots WHERE host_id = ? AND status = 'candidate'",
        (host_id,),
    ).fetchall()

    candidates = []
    for row in rows:
        candidates.append(dict(row))

    connection.close()

    return candidates


def get_snapshot(container_id, *, host_id="local"):
    """
    The saved snapshot of one container, or None.
    Used when a --rm container is already gone by the time it fails.
    """
    connection = connect()

    row = connection.execute(
        "SELECT app_key, data FROM snapshots WHERE host_id = ? AND container_id = ?",
        (host_id, container_id),
    ).fetchone()

    connection.close()

    if row is None:
        return None

    snapshot = {
        "app_key": row["app_key"],
        "data": json.loads(row["data"]),
    }
    return snapshot


def last_good_snapshot(app_key, *, host_id="local"):
    """
    The most recent run of this app that worked, or None.
    """
    connection = connect()

    row = connection.execute(
        "SELECT taken_at, data FROM snapshots WHERE host_id = ? AND app_key = ? AND status = 'good' "
        "ORDER BY taken_at DESC, id DESC LIMIT 1",
        (host_id, app_key),
    ).fetchone()

    connection.close()

    if row is None:
        return None

    snapshot = {
        "taken_at": row["taken_at"],
        "data": json.loads(row["data"]),
    }
    return snapshot


def list_good_snapshots(app_key, *, host_id="local", limit=50):
    """
    Distinct good image versions of `app_key` on `host_id`, newest good run first.
    Repeated good runs of the same `image.id` are collapsed into one entry with `runs` and `first_seen`.
    """
    connection = connect()
    rows = connection.execute(
        "SELECT taken_at, data FROM snapshots WHERE host_id = ? AND app_key = ? AND status = 'good' "
        "ORDER BY taken_at DESC, id DESC",
        (host_id, app_key),
    ).fetchall()
    connection.close()

    versions = []
    by_image = {}
    for row in rows:
        data = json.loads(row["data"])
        image_id = data.get("image.id", "")
        if not image_id:
            continue
        existing = by_image.get(image_id)
        if existing is not None:
            existing["runs"] += 1
            if row["taken_at"] < existing["first_seen"]:
                existing["first_seen"] = row["taken_at"]
            continue
        if len(versions) >= limit:
            continue
        entry = {
            "image_id": image_id,
            "image": data.get("image.name", ""),
            "command": data.get("command", ""),
            "entrypoint": data.get("entrypoint", ""),
            "taken_at": row["taken_at"],
            "first_seen": row["taken_at"],
            "runs": 1,
            "data": data,
        }
        by_image[image_id] = entry
        versions.append(entry)
    return versions
