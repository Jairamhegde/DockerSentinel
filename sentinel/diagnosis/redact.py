"""
Hides password-like values ("name=value", "name: value", "--password value", "user:password@host") in text that is
stored or leaves Sentinel. It cannot catch every secret. Pure logic.
"""

import re

_SECRET = re.compile(r"(?i)((?:password|passwd|secret|token|api_?key)[A-Za-z0-9_]*[\"']?\s*[=:]\s*)(\S+)")
_OPTION = re.compile(r"(?i)(--?[\w-]*(?:password|passwd|secret|token|api[_-]?key)[ \t]+)(?!-)([^\s\"']+)")
_URL = re.compile(r"(://[^/\s:@]*:)[^/\s@]+(?=@)")


def redact(text):
    text = _SECRET.sub(r"\1****", str(text))
    text = _OPTION.sub(r"\1****", text)
    return _URL.sub(r"\1****", text)


def redact_all(value):
    """redact() every string inside lists and dictionaries (values only, keys are kept)."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [redact_all(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_all(item) for key, item in value.items()}
    return value


def has_secret(argv):
    """True if an argument list (or None) holds something redact() would hide."""
    text = " ".join(argv or [])
    return redact(text) != text


def redact_snapshot(data):
    """
    A container snapshot that is safe to store. Env values are already fingerprints. A start command with a secret is
    dropped from "_argv.*", so it is never "restored" as asterisks.
    """
    clean = {}
    for key, value in data.items():
        if key.startswith("build: "):
            clean[redact(key)] = value
        elif key in ("command", "entrypoint", "_base"):
            clean[key] = redact_all(value)
        else:
            clean[key] = value
    if has_secret(data.get("_argv.command")) or has_secret(data.get("_argv.entrypoint")):
        clean["_argv.command"] = clean["_argv.entrypoint"] = None
    return clean
