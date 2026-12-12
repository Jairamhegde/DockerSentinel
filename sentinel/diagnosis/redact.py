"""
Hides password-like values in text that leaves Sentinel (pop-ups, the webhook
queue, source files shown in the interface). Pure logic.

It recognises "name = value" and "name: value" where the name looks secret.
It cannot catch every secret a log line might hold.
"""

import re

_SECRET = re.compile(r"(?i)((?:password|passwd|secret|token|api_?key)[A-Za-z0-9_]*[\"']?\s*[=:]\s*)(\S+)")


def redact(text):
    return _SECRET.sub(r"\1****", str(text))
