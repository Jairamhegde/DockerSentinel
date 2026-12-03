"""
Email alerts through any SMTP server (Gmail, Outlook, a college server...).

Settings (environment variables):
  SENTINEL_SMTP_HOST      e.g. smtp.gmail.com
  SENTINEL_SMTP_PORT      default 587 (STARTTLS); 465 uses SSL
  SENTINEL_SMTP_USER      login name (usually the email address)
  SENTINEL_SMTP_PASSWORD  for Gmail: an "app password", not the normal one
  SENTINEL_SMTP_FROM      sender address (default: the user)

Without SENTINEL_SMTP_HOST email is off and alerts only go to the terminal
and Telegram.
"""

import os
import smtplib
import ssl
from email.message import EmailMessage


def settings():
    host = os.environ.get("SENTINEL_SMTP_HOST", "").strip()
    user = os.environ.get("SENTINEL_SMTP_USER", "").strip()
    return {
        "host": host,
        "port": int(os.environ.get("SENTINEL_SMTP_PORT", "587") or 587),
        "user": user,
        "password": os.environ.get("SENTINEL_SMTP_PASSWORD", ""),
        "sender": os.environ.get("SENTINEL_SMTP_FROM", "").strip() or user,
    }


def is_configured():
    return bool(settings()["host"])


def send_email(to_address, subject, body):
    config = settings()
    if not config["host"]:
        raise RuntimeError("SENTINEL_SMTP_HOST is not set.")

    message = EmailMessage()
    message["From"] = config["sender"] or "dockersentinel@localhost"
    message["To"] = to_address
    message["Subject"] = subject
    message.set_content(body)

    if config["port"] == 465:
        server = smtplib.SMTP_SSL(config["host"], config["port"], timeout=15,
                                  context=ssl.create_default_context())
    else:
        server = smtplib.SMTP(config["host"], config["port"], timeout=15)
    with server:
        if config["port"] != 465:
            server.starttls(context=ssl.create_default_context())
        if config["user"]:
            server.login(config["user"], config["password"])
        server.send_message(message)
