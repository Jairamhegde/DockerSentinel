"""SQLite storage: incident history and the last revision verified as healthy."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .models import Diagnosis, Incident, Outcome

SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    detected_at TEXT NOT NULL,
    namespace TEXT, deployment TEXT, pod TEXT, container TEXT,
    signal TEXT, rule TEXT, cause TEXT, action TEXT,
    status TEXT, detail TEXT, recovery_seconds REAL,
    finished_at TEXT,             -- when the recovery attempt ended (probation starts here)
    marked_revision INTEGER,      -- revision this recovery marked as good
    previous_incident_id INTEGER, -- earlier recovery that turned out unstable
    logs TEXT, explanation TEXT, fix_hint TEXT
);
-- One row per revision that passed verification. 'revoked' = it later failed during
-- probation, so it must never be used as a rollback target (and never re-learned).
CREATE TABLE IF NOT EXISTS good_history (
    namespace TEXT, deployment TEXT, revision INTEGER, verified_at TEXT,
    revoked INTEGER DEFAULT 0,
    PRIMARY KEY (namespace, deployment, revision)
);
"""

# Columns added after the first release; older database files get them on open.
NEW_INCIDENT_COLUMNS = {"finished_at": "TEXT", "marked_revision": "INTEGER",
                        "previous_incident_id": "INTEGER",
                        "logs": "TEXT", "explanation": "TEXT", "fix_hint": "TEXT"}


class Store:
    def __init__(self, path: str | Path = "docksentinel.db"):
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        have = {r["name"] for r in self.db.execute("PRAGMA table_info(incidents)")}
        for col, kind in NEW_INCIDENT_COLUMNS.items():
            if col not in have:
                self.db.execute(f"ALTER TABLE incidents ADD COLUMN {col} {kind}")
        self.db.commit()

    # -- incidents ---------------------------------------------------------
    def record(self, inc: Incident, dx: Diagnosis, out: Outcome,
               previous_incident_id: int | None = None) -> int:
        cur = self.db.execute(
            "INSERT INTO incidents (detected_at, namespace, deployment, pod, container,"
            " signal, rule, cause, action, status, detail, recovery_seconds,"
            " finished_at, marked_revision, previous_incident_id, logs, explanation, fix_hint)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (inc.detected_at.isoformat(), inc.namespace, inc.deployment, inc.pod,
             inc.container, inc.signal, dx.rule, dx.cause, out.action, out.status,
             out.detail, out.recovery_seconds, datetime.now(timezone.utc).isoformat(),
             out.revision, previous_incident_id, inc.logs, dx.explanation, dx.fix_hint),
        )
        self.db.commit()
        return int(cur.lastrowid)

    def get(self, incident_id: int) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM incidents WHERE id=?", (incident_id,)).fetchone()

    def stats(self) -> dict:
        """Numbers for the dashboard cards and chart."""
        q = self.db.execute
        total = q("SELECT COUNT(*) FROM incidents").fetchone()[0]
        # Only incidents where we actually acted count towards the success rate.
        tried = q("SELECT COUNT(*) FROM incidents WHERE status IN ('recovered','failed','unstable')").fetchone()[0]
        ok = q("SELECT COUNT(*) FROM incidents WHERE status='recovered'").fetchone()[0]
        mean = q("SELECT AVG(recovery_seconds) FROM incidents WHERE status='recovered'"
                 " AND recovery_seconds IS NOT NULL").fetchone()[0]
        by_cause = [dict(r) for r in q(
            "SELECT rule, COUNT(*) AS n FROM incidents GROUP BY rule ORDER BY n DESC")]
        return {"total": total, "tried": tried, "recovered": ok,
                "unstable": q("SELECT COUNT(*) FROM incidents WHERE status='unstable'").fetchone()[0],
                "success_rate": round(100 * ok / tried) if tried else None,
                "mean_recovery": round(mean, 1) if mean is not None else None,
                "by_cause": by_cause}

    def actions_since(self, namespace: str, deployment: str, minutes: int = 60,
                      action: str | None = None) -> int:
        """How many recovery actions were taken on this Deployment recently."""
        since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
        sql = ("SELECT COUNT(*) FROM incidents WHERE namespace=? AND deployment=?"
               " AND detected_at>=? AND status IN ('recovered','failed','unstable')")
        args: list = [namespace, deployment, since]
        if action:
            sql += " AND action=?"
            args.append(action)
        return int(self.db.execute(sql, args).fetchone()[0])

    def recent(self, limit: int = 20) -> list[sqlite3.Row]:
        return list(self.db.execute(
            "SELECT * FROM incidents ORDER BY id DESC LIMIT ?", (limit,)))

    # -- probation -----------------------------------------------------------
    def recovered_in_probation(self, namespace: str, deployment: str,
                               minutes: int) -> sqlite3.Row | None:
        """The latest recovery on this Deployment that is still inside its probation window."""
        since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
        return self.db.execute(
            "SELECT * FROM incidents WHERE namespace=? AND deployment=? AND status='recovered'"
            " AND finished_at>=? ORDER BY id DESC LIMIT 1",
            (namespace, deployment, since)).fetchone()

    def mark_unstable(self, incident_id: int) -> None:
        self.db.execute("UPDATE incidents SET status='unstable' WHERE id=?", (incident_id,))
        self.db.commit()

    # -- good revisions ------------------------------------------------------
    def mark_good(self, namespace: str, deployment: str, revision: int) -> None:
        # A revoked revision keeps its revoked flag: only the verified_at time is refreshed.
        self.db.execute(
            "INSERT INTO good_history (namespace, deployment, revision, verified_at)"
            " VALUES (?,?,?,?) ON CONFLICT(namespace, deployment, revision)"
            " DO UPDATE SET verified_at=excluded.verified_at",
            (namespace, deployment, revision, datetime.now(timezone.utc).isoformat()))
        self.db.commit()

    def revoke_good(self, namespace: str, deployment: str, revision: int) -> None:
        """Forget that this revision was ever good (it failed during probation)."""
        self.db.execute(
            "INSERT INTO good_history (namespace, deployment, revision, verified_at, revoked)"
            " VALUES (?,?,?,?,1) ON CONFLICT(namespace, deployment, revision)"
            " DO UPDATE SET revoked=1",
            (namespace, deployment, revision, datetime.now(timezone.utc).isoformat()))
        self.db.commit()

    def is_revoked(self, namespace: str, deployment: str, revision: int) -> bool:
        row = self.db.execute(
            "SELECT revoked FROM good_history WHERE namespace=? AND deployment=? AND revision=?",
            (namespace, deployment, revision)).fetchone()
        return bool(row and row[0])

    def good_revision(self, namespace: str, deployment: str) -> int | None:
        row = self.db.execute(
            "SELECT MAX(revision) FROM good_history"
            " WHERE namespace=? AND deployment=? AND revoked=0",
            (namespace, deployment)).fetchone()
        return int(row[0]) if row and row[0] is not None else None
