"""
Subscribers: people who sign themselves up for alerts on the web page.

A subscriber gives a name, an email and (optionally) wants Telegram.
  - Email alerts start at once (needs the SMTP settings, see mailer.py).
  - Telegram alerts start when the person opens the bot link shown after
    signing up and presses Start. Telegram only lets a bot message people
    who did that, so the link carries a secret token that ties the Telegram
    chat to this subscriber.

Saved in the same SQLite database as the tickets, table `subscribers`.
"""

import re
import secrets
from datetime import datetime

from sentinel.storage import store

CREATE_TABLE = """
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
"""

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
TOKEN_PREFIX = "sub_"


class SignupError(ValueError):
    pass


def connect():
    connection = store.connect()
    connection.execute(CREATE_TABLE)
    return connection


def sign_up(name, email, want_telegram):
    """Add (or update) a subscriber. Returns the subscriber."""
    name = " ".join(name.split())
    email = email.strip().lower()
    if not name:
        raise SignupError("Please enter your name.")
    if len(name) > 80 or len(email) > 120 or not EMAIL_PATTERN.match(email):
        raise SignupError("Please enter a valid email address.")

    connection = connect()
    row = connection.execute("SELECT * FROM subscribers WHERE email = ?", (email,)).fetchone()
    if row is None:
        connection.execute(
            "INSERT INTO subscribers (name, email, want_telegram, token, created_at) VALUES (?, ?, ?, ?, ?)",
            (name, email, 1 if want_telegram else 0, TOKEN_PREFIX + secrets.token_hex(8),
             datetime.now().isoformat(timespec="seconds")),
        )
    else:
        connection.execute("UPDATE subscribers SET name = ?, want_telegram = ?, active = 1 WHERE email = ?",
                           (name, 1 if want_telegram else 0, email))
    connection.commit()
    row = connection.execute("SELECT * FROM subscribers WHERE email = ?", (email,)).fetchone()
    connection.close()
    return dict(row)


def link_chat(token, chat_id):
    """The person pressed Start with their token. Returns the subscriber or None."""
    connection = connect()
    row = connection.execute("SELECT * FROM subscribers WHERE token = ?", (token,)).fetchone()
    if row is None:
        connection.close()
        return None
    connection.execute("UPDATE subscribers SET chat_id = NULL WHERE chat_id = ?", (chat_id,))
    connection.execute("UPDATE subscribers SET chat_id = ?, want_telegram = 1, active = 1 WHERE id = ?",
                       (chat_id, row["id"]))
    connection.commit()
    row = connection.execute("SELECT * FROM subscribers WHERE id = ?", (row["id"],)).fetchone()
    connection.close()
    return dict(row)


def find_by_chat(chat_id):
    connection = connect()
    row = connection.execute("SELECT * FROM subscribers WHERE chat_id = ?", (chat_id,)).fetchone()
    connection.close()
    return None if row is None else dict(row)


def unsubscribe_chat(chat_id):
    connection = connect()
    connection.execute("UPDATE subscribers SET active = 0 WHERE chat_id = ?", (chat_id,))
    connection.commit()
    connection.close()


def unsubscribe_email(email):
    connection = connect()
    connection.execute("UPDATE subscribers SET active = 0 WHERE email = ?", (email.strip().lower(),))
    connection.commit()
    connection.close()


def list_all():
    connection = connect()
    rows = connection.execute("SELECT * FROM subscribers ORDER BY id").fetchall()
    connection.close()
    return [dict(row) for row in rows]


def active():
    return [s for s in list_all() if s["active"]]
