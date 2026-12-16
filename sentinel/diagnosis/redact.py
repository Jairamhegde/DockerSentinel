"""
Hides password-like values ("name = value" or "name: value" where the name looks secret) in text that leaves
Sentinel (pop-ups, the webhook queue, source files in the interface). It cannot catch every secret. Pure logic.
"""

import re

_SECRET = re.compile(r"(?i)((?:password|passwd|secret|token|api_?key)[A-Za-z0-9_]*[\"']?\s*[=:]\s*)(\S+)")


def redact(text):
    return _SECRET.sub(r"\1****", str(text))
