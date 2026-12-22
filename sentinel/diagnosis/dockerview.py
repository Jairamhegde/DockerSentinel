"""
Readable Dockerfiles for the report: rebuilt from image history (or a saved snapshot) and lined up as
"before" and "now". ENV and ARG values are masked. Pure logic.
"""

import difflib
import re

from sentinel.diagnosis import changes
from sentinel.diagnosis.redact import redact


_HEALTH = re.compile(r"^HEALTHCHECK [&{ ]*\{?Test:\[(?:CMD-SHELL |CMD )?(.*?)\] (.*?)\}+$")
_VALUE = re.compile(r"""([A-Za-z_][A-Za-z0-9_]*)=("(?:\\.|[^"\\])*"|'[^']*'|\S+)""")


def mask(line):
    """Hide the values of ENV and ARG lines and anything that looks like a secret."""
    words = line.strip().split(None, 1)
    if len(words) == 2 and words[0].upper() in ("ENV", "ARG"):
        if "=" in words[1]:
            return words[0] + " " + _VALUE.sub(r"\1=***", words[1])
        return words[0] + " " + words[1].split()[0] + (" ***" if len(words[1].split()) > 1 else "")
    return redact(line)


def mask_file(text):
    """mask() for a whole Dockerfile: the continuation lines of ENV and ARG are hidden completely."""
    lines, hidden, continued = [], False, False
    for line in text.splitlines():
        stripped = line.strip()
        if hidden and continued and not stripped.startswith("#"):
            lines.append("    ***" + (" \\" if stripped.endswith("\\") else ""))
        else:
            if not continued:
                hidden = (stripped.split() or [""])[0].upper() in ("ENV", "ARG")
            ends = " \\" if hidden and stripped.endswith("\\") else ""
            lines.append(mask(line.rstrip().rstrip("\\").rstrip()) + ends if ends else mask(line))
        if not stripped.startswith("#"):
            continued = stripped.endswith("\\")
    return "\n".join(lines)


def readable(created_by):
    """One history entry as a Dockerfile line."""
    line = changes.clean_step(created_by)
    line = re.sub(r"^RUN \|\d+ .*?/bin/sh -c ", "RUN ", line)     # build arguments Docker puts in front

    health = _HEALTH.match(line)
    if health:
        options = [name.lower() + "=" + value for name, value in
                   (item.split(":", 1) for item in health.group(2).split() if ":" in item)
                   if value not in ("0s", "0")]
        names = {"interval": "interval", "timeout": "timeout", "startperiod": "start-period",
                 "startinterval": "start-interval", "retries": "retries"}
        flags = "".join("--" + names.get(item.split("=")[0], item.split("=")[0]) + "=" + item.split("=")[1] + " "
                        for item in options)
        return "HEALTHCHECK " + flags + "CMD " + health.group(1)

    if line.startswith(("CMD [", "ENTRYPOINT [")):
        line = line.replace('" "', '", "')
    return line


def from_history(history):
    """(base image steps, the user's own lines) from Docker's image history (newest first)."""
    lines = [readable(entry["CreatedBy"]) for entry in reversed(history)]
    end = changes.base_end([(line.split() or [""])[0].upper() for line in lines])
    return lines[:end + 1], [mask(line) for line in lines[end + 1:] if line]


def from_snapshot(data):
    """The same from a saved snapshot, for an image that no longer exists (fewer kinds of line are saved)."""
    base = data.get("_base") or []
    lines = [key[len("build: "):] for key in data if key.startswith("build: ") and key not in base]
    for word, key in (("WORKDIR", "workdir"), ("ENTRYPOINT", "entrypoint"), ("CMD", "command")):
        if data.get(key) not in (None, "", "/"):
            lines.append(word + " " + data[key])
    return list(base), [mask(line) for line in lines]


def side_by_side(before, after):
    """Rows of {"before", "after", "changed"}; a line that exists on one side only leaves the other empty."""
    rows = []
    matcher = difflib.SequenceMatcher(None, before, after, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        for offset in range(max(i2 - i1, j2 - j1)):
            rows.append({"before": before[i1 + offset] if i1 + offset < i2 else "",
                         "after": after[j1 + offset] if j1 + offset < j2 else "",
                         "changed": tag != "equal"})
    return rows


def mark_changed_files(rows, good, bad):
    """A COPY line can look the same while the copied files differ: mark it."""
    for row in rows:
        key = "build: " + row["after"]
        if not row["changed"] and key in good and key in bad and good[key] != bad[key]:
            row.update(changed=True, note="same line, but the copied files are different")
    return rows
