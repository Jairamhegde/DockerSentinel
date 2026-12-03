"""
Webhook alerts.

Every alert that is sent on Telegram is also sent, as JSON, to one web
address (a webhook). Slack, Mattermost and Discord ("/slack" at the end of
the address) accept it as it is, and your own server can read it too.

The only setting is the address:

    WEBHOOK_URL=https://hooks.example.com/your/secret/path

Put it in the .env file (see envfile.py) or `export` it. Without it, the
webhook is off and nothing is sent.

The address is a secret (many services hide a password inside it), so it is
never printed, never saved and never put in an error message.

The message is plain JSON:

    {
      "text":      "<icon> DockerSentinel: <title>\\n<lines...>",   <- what Slack shows
      "source":    "DockerSentinel",
      "kind":      "failed" | "failed_again" | "recovered" | "cannot_recover" | "memory_leak",
      "title":     "web crashed",
      "container": "web",
      "lines":     ["Cause: ...", "Action 1/3: ..."],
      "time":      "2026-12-03T16:20:00+00:00"
    }

This file only builds and sends the message. It uses the standard library
(urllib) and never talks to Docker.
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone


ENV_NAME = "WEBHOOK_URL"
TIMEOUT_SECONDS = 10
MAX_LINES = 50


class WebhookError(Exception):
    """
    A webhook could not be delivered.
      status  the HTTP status, or 0 when the server could not be reached at all
    The message never contains the webhook address.
    """

    def __init__(self, message, status=0):
        super().__init__(message)
        self.status = status


def get_url():
    """The address from the environment, or "" when it is not set."""
    return (os.environ.get(ENV_NAME) or "").strip()


def is_valid_url(url):
    """Only http and https addresses with a host name are accepted."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False

    return parts.scheme in ("http", "https") and parts.netloc != ""


def is_configured():
    """True when WEBHOOK_URL is set to a usable address."""
    url = get_url()

    return url != "" and is_valid_url(url)


def describe_problem():
    """
    Returns a sentence when WEBHOOK_URL is set but unusable, so the user is
    told why nothing arrives. Returns "" when it is fine or simply not set.
    """
    url = get_url()

    if url != "" and not is_valid_url(url):
        return ENV_NAME + " is set but is not a valid http(s) address, so the webhook is off."

    return ""


def safe_target(url):
    """
    Only the protocol and host (https://hooks.example.com), for messages.
    The path and the query are left out because they often hold a secret.
    """
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return "the webhook"

    if parts.scheme == "" or parts.hostname is None:
        return "the webhook"

    return parts.scheme + "://" + parts.hostname


def build_payload(kind, title, lines, container, text):
    """
    The JSON message. "text" is the same text Telegram gets.
    """
    clean_lines = [str(line) for line in (lines or []) if line][:MAX_LINES]

    return {
        "text": text,
        "source": "DockerSentinel",
        "kind": kind,
        "title": title,
        "container": container or "",
        "lines": clean_lines,
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def send(payload, url=None, timeout=TIMEOUT_SECONDS):
    """
    Posts the message. Returns nothing on success.
    Raises WebhookError when it could not be delivered.
    """
    if url is None:
        url = get_url()

    if not is_valid_url(url):
        raise WebhookError(ENV_NAME + " is not set to a valid http(s) address.")

    target = safe_target(url)
    body = json.dumps(payload).encode("utf-8")

    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": "DockerSentinel",
        },
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            # Reading the answer lets the connection close cleanly.
            response.read(1024)
    except urllib.error.HTTPError as error:
        # An error answer still holds an open connection: close it.
        error.close()
        raise WebhookError(target + " answered HTTP " + str(error.code), error.code) from None
    except urllib.error.URLError as error:
        raise WebhookError("could not reach " + target + " (" + describe_reason(error.reason) + ")") from None
    except (OSError, ValueError) as error:
        # Timeouts, resets and anything else the network can throw.
        raise WebhookError("could not reach " + target + " (" + describe_reason(error) + ")") from None


def describe_reason(reason):
    """A short, safe description of a network error (its type, not its details)."""
    return type(reason).__name__ if not isinstance(reason, str) else reason
