"""
Finds mistakes in a Dockerfile before `docker build`: wrong keywords, missing files, bad JSON, apt-get without -y.
Files are only looked at, never changed. A fix is described as edits that dockerfix.py applies when the owner agrees.
"""

import difflib
import glob
import json
import os
import posixpath
import re
import shlex


INSTRUCTIONS = ("ADD", "ARG", "CMD", "COPY", "ENTRYPOINT", "ENV", "EXPOSE", "FROM", "HEALTHCHECK", "LABEL",
                "MAINTAINER", "ONBUILD", "RUN", "SHELL", "STOPSIGNAL", "USER", "VOLUME", "WORKDIR")
JSON_INSTRUCTIONS = ("CMD", "ENTRYPOINT", "COPY", "ADD", "VOLUME", "SHELL")
# A first word that is a command: the owner most likely forgot the instruction in front of it.
FORGOTTEN = {"pip": "RUN", "pip3": "RUN", "apt-get": "RUN", "apt": "RUN", "npm": "RUN", "yarn": "RUN",
             "mkdir": "RUN", "python": "CMD", "python3": "CMD", "node": "CMD"}
SCRIPT_FILE = re.compile(r"\.(py|js|mjs|cjs|rb|php|pl|sh)$", re.IGNORECASE)
INTERPRETER = re.compile(r"(python[0-9.]*|nodejs?|ruby|php|perl|bash|sh)$")
CODE_FLAGS = ("-m", "-c", "-e", "-p")
ARCHIVE = re.compile(r"\.(tar|tgz|gz|bz2|xz|zip)$", re.IGNORECASE)
APT_INSTALL = re.compile(r"\b(apt-get|apt)(\s+-\S+)*\s+install\b")
APT_UPDATE = re.compile(r"\bapt(-get)?(\s+-\S+)*\s+update\b")
APT_YES = re.compile(r"(^|\s)(-[a-zA-Z]*y[a-zA-Z]*|--yes|--assume-yes|-qq)(\s|$)")
SEPARATORS = re.compile(r"&&|\|\||;|\|")
FROM_ARGS = re.compile(r"^(?:--\S+\s+)*(\S+)(?:\s+[Aa][Ss]\s+(\S+))?")


# -- reading the file --------------------------------------------------------------------

def is_skipped(body):
    """True for a blank line or a comment."""
    return not body.strip() or body.strip().startswith("#")


def parse(text):
    """
    {"lines": the lines without line ending, "instructions": [...]}. An instruction has "keyword" (upper case), "word"
    (as written), "args", "start" and "end" (line numbers from 0), "col" and "heredoc". Continuations are joined.
    """
    bodies = [line.rstrip("\r\n") for line in text.splitlines(keepends=True)]
    escape = "\\"
    for body in bodies:
        found = re.match(r"^\s*#\s*([A-Za-z]+)\s*=\s*(\S+)\s*$", body)
        if found is None:
            break
        if found.group(1).lower() == "escape":
            escape = found.group(2)

    instructions = []
    number = 0
    while number < len(bodies):
        if is_skipped(bodies[number]):
            number += 1
            continue
        start = number
        pieces = []
        while True:
            piece = bodies[number].rstrip()
            if not piece.endswith(escape):
                pieces.append(piece)
                break
            pieces.append(piece[:-len(escape)])
            number += 1
            while number < len(bodies) and is_skipped(bodies[number]):
                number += 1
            if number >= len(bodies):
                number = len(bodies) - 1
                break

        found = re.match(r"\s*(\S+)(?:\s+(.*))?$", "".join(pieces), re.DOTALL)
        word, args = found.group(1), (found.group(2) or "").strip()
        keyword = word.upper()

        heredoc = False
        if keyword in ("RUN", "COPY", "ADD"):
            marker = re.search(r"<<-?\s*[\"']?([A-Za-z_]\w*)[\"']?", args)
            if marker:
                heredoc = True
                follow = number + 1
                while follow < len(bodies) and bodies[follow].strip() != marker.group(1):
                    follow += 1
                number = min(follow, len(bodies) - 1)

        instructions.append({"keyword": keyword, "word": word, "args": args, "start": start, "end": number,
                             "col": len(bodies[start]) - len(bodies[start].lstrip()), "heredoc": heredoc})
        number += 1
    return {"lines": bodies, "instructions": instructions}


def make_issue(rule, severity, line, message, fix=None):
    """An issue; `line` counts from 0 here and from 1 in the result. `fix` comes from make_fix."""
    return {"rule": rule, "severity": severity, "line": line + 1, "message": message, "fix": fix}


def make_fix(tier, note, edits):
    """tier: "certain" (one possible answer) or "suggested" (the best guess). All its edits apply, or none."""
    return {"tier": tier, "note": note, "edits": edits}


def replace_edit(line, col, old, new):
    """Replace `old` at column `col` of the line (from 0); an empty `old` inserts."""
    return {"line": line + 1, "col": col, "old": old, "new": new}


def insert_edit(line, text):
    """Add a new line before the line (from 0)."""
    return {"line": line + 1, "insert": text}


def find_token(bodies, item, token):
    """(line, column) of `token` when it appears exactly once in the lines of the instruction, else None."""
    pattern = re.compile(r"(?<![\w./-])" + re.escape(token) + r"(?![\w./-])")
    hits = [(number, found.start()) for number in range(item["start"], item["end"] + 1)
            for found in pattern.finditer(bodies[number])]
    return hits[0] if len(hits) == 1 else None


def token_fix(bodies, item, old, new, tier, note):
    """A fix that changes the word `old` into `new` in the instruction, or None when it is not written once."""
    where = find_token(bodies, item, old)
    if where is None:
        return None
    return make_fix(tier, note, [replace_edit(where[0], where[1], old, new)])


def split_words(args):
    """The words of a command: a JSON list, or shell words. None when they cannot be read."""
    text = args.strip()
    if text.startswith("["):
        try:
            value = json.loads(text)
        except ValueError:
            return None
        return [str(word) for word in value] if isinstance(value, list) else None
    try:
        return shlex.split(text)
    except ValueError:
        return None


def split_copy(args):
    """(flags, words) of a COPY or ADD line, or (None, None)."""
    flags = []
    rest = args.strip()
    while True:
        found = re.match(r"(--\S+)\s*", rest)
        if found is None:
            break
        flags.append(found.group(1))
        rest = rest[found.end():]
    words = split_words(rest)
    return (flags, words) if words is not None else (None, None)


# -- .dockerignore -----------------------------------------------------------------------

def pattern_regex(pattern):
    """The regular expression of one .dockerignore pattern (* ? [..] and ** are understood)."""
    out = []
    position = 0
    while position < len(pattern):
        char = pattern[position]
        if pattern.startswith("**/", position):
            out.append("(?:.*/)?")
            position += 3
            continue
        if pattern.startswith("**", position):
            out.append(".*")
            position += 2
            continue
        if char == "*":
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "[" and pattern.find("]", position + 2) != -1:
            end = pattern.find("]", position + 2)
            body = pattern[position + 1:end]
            out.append("[" + ("^" + body[1:] if body.startswith("!") else body).replace("\\", "\\\\") + "]")
            position = end
        elif char == "\\" and position + 1 < len(pattern):
            position += 1
            out.append(re.escape(pattern[position]))
        else:
            out.append(re.escape(char))
        position += 1
    return "".join(out)


def compile_ignore(text):
    """[(negated, regex)] for the lines of a .dockerignore file."""
    rules = []
    for line in text.splitlines():
        line = line.strip()
        negate = line.startswith("!")
        if negate:
            line = line[1:].strip()
        if not line or line.startswith("#"):
            continue
        line = posixpath.normpath(line.lstrip("/")) if line.strip("/") else ""
        if line in ("", "."):
            continue
        rules.append((negate, re.compile("^" + pattern_regex(line) + "(?:/.*)?$")))
    return rules


def load_ignore(folder, name):
    """The rules of "<Dockerfile name>.dockerignore" or ".dockerignore" in the folder (none when absent)."""
    for candidate in (os.path.basename(name) + ".dockerignore", ".dockerignore"):
        path = os.path.join(folder, candidate)
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8", errors="replace") as file:
                    return compile_ignore(file.read())
            except OSError:
                return []
    return []


def is_ignored(rel, rules):
    """True when the path (relative to the folder, with /) is left out of the build by the rules."""
    ignored = False
    for negate, pattern in rules:
        if pattern.match(rel):
            ignored = not negate
    return ignored


# -- checks that need only the text ----------------------------------------------------------

def check_keywords(instructions, bodies):
    """A first word that is not an instruction: nearest keyword, or a forgotten RUN / CMD."""
    issues = []
    for item in instructions:
        if item["keyword"] in INSTRUCTIONS:
            continue
        word = item["word"]
        scored = sorted(((difflib.SequenceMatcher(None, word.upper(), key).ratio(), key) for key in INSTRUCTIONS),
                        reverse=True)
        best, second = scored[0], scored[1]
        message = "'" + word + "' is not a Docker instruction."
        fix = None

        if word.lower() in FORGOTTEN:
            wanted = FORGOTTEN[word.lower()]
            message += " Did you forget " + wanted + " in front of it?"
            fix = make_fix("suggested", "Write " + wanted + " " + word, [replace_edit(item["start"], item["col"], "", wanted + " ")])
        elif best[0] >= 0.6:
            tier = "certain" if best[0] >= 0.75 and best[0] - second[0] >= 0.1 else "suggested"
            message += " Did you mean " + best[1] + "?"
            fix = make_fix(tier, "Change " + word + " to " + best[1],
                           [replace_edit(item["start"], item["col"], word, best[1])])
        issues.append(make_issue("unknown-instruction", "error", item["start"], message, fix))
    return issues


def check_structure(instructions, bodies):
    """FROM first, arguments present, stage names unique, valid ports, repeated CMD."""
    if not instructions:
        return [make_issue("empty", "error", 0, "The Dockerfile is empty.")]

    issues = []
    valid = [item for item in instructions if item["keyword"] in INSTRUCTIONS]
    has_unknown = len(valid) != len(instructions)

    first = next((item for item in valid if item["keyword"] != "ARG"), None)
    if first is not None and first["keyword"] != "FROM" and not has_unknown:
        issues.append(make_issue("no-from", "error", first["start"],
                                 "A Dockerfile must start with FROM (only ARG may come before it)."))

    names = {}
    seen_stage = {"CMD": None, "ENTRYPOINT": None}
    for item in valid:
        if not item["args"] and not item["heredoc"]:
            issues.append(make_issue("missing-argument", "error", item["start"], item["keyword"] + " needs an argument."))
            continue
        keyword = item["keyword"]
        if keyword == "FROM":
            found = FROM_ARGS.match(item["args"])
            alias = found.group(2).lower() if found and found.group(2) else ""
            if alias and alias in names:
                issues.append(make_issue("duplicate-stage", "error", item["start"],
                                         "The build stage name '" + found.group(2) + "' is already used on line " +
                                         str(names[alias] + 1) + "."))
            elif alias:
                names[alias] = item["start"]
            seen_stage = {"CMD": None, "ENTRYPOINT": None}
        elif keyword in seen_stage:
            earlier = seen_stage[keyword]
            if earlier is not None:
                issues.append(make_issue("repeated-" + keyword.lower(), "warning", earlier["start"],
                                         "This " + keyword + " is ignored: a later " + keyword + " in the same stage wins."))
            seen_stage[keyword] = item
        elif keyword == "EXPOSE":
            for port in item["args"].split():
                if "$" in port:
                    continue
                number = port.split("/")[0]
                low, _, high = number.partition("-")
                if not (low.isdigit() and (not high or high.isdigit()) and 0 < int(low) <= 65535
                        and (not high or 0 < int(high) <= 65535)):
                    issues.append(make_issue("bad-port", "error", item["start"],
                                             "'" + port + "' is not a valid port (use a number from 1 to 65535)."))
    return issues


def repair_json(args):
    """The args as valid JSON text when only single quotes or a last comma are wrong, else None."""
    attempts = [re.sub(r",\s*\]", "]", args)]
    if '"' not in args:
        attempts.append(re.sub(r",\s*\]", "]", args.replace("'", '"')))
    for attempt in attempts:
        try:
            value = json.loads(attempt)
        except ValueError:
            continue
        if isinstance(value, list) and all(isinstance(word, str) for word in value):
            return json.dumps(value, ensure_ascii=False)
    return None


def check_json(instructions, bodies):
    """CMD ["a", 'b'] style lines that are not valid JSON: Docker would silently run them as a shell command."""
    issues = []
    for item in instructions:
        if item["keyword"] not in JSON_INSTRUCTIONS or item["heredoc"]:
            continue
        args = item["args"]
        if item["keyword"] in ("COPY", "ADD"):
            args = re.sub(r"^(--\S+\s+)+", "", args)
        if not args.startswith("[") or not args.endswith("]") or not ("'" in args or '"' in args):
            continue
        try:
            json.loads(args)
            continue
        except ValueError:
            pass

        fixed = repair_json(args)
        message = item["keyword"] + " looks like a JSON list but is not valid JSON (use double quotes and no last comma), " \
                  "so Docker would run it as a shell command."
        fix = None
        if fixed is not None and item["start"] == item["end"] and args in bodies[item["start"]]:
            fix = make_fix("certain", "Write the list as valid JSON",
                           [replace_edit(item["start"], bodies[item["start"]].index(args), args, fixed)])
        issues.append(make_issue("invalid-json", "error", item["start"], message, fix))
    return issues


def check_apt(instructions, bodies):
    """apt-get install without -y (the build stops to ask) or without apt-get update (packages not found)."""
    issues = []
    updated = False
    for item in instructions:
        if item["keyword"] == "FROM":
            updated = False
        if item["keyword"] != "RUN" or item["heredoc"] or item["args"].startswith("["):
            continue

        joined = item["args"]
        in_text = list(APT_INSTALL.finditer(joined))
        on_lines = [(number, found) for number in range(item["start"], item["end"] + 1)
                    for found in APT_INSTALL.finditer(bodies[number])]
        mappable = len(in_text) == len(on_lines)
        had_update = updated or bool(APT_UPDATE.search(joined))

        for position, found in enumerate(in_text):
            segment = SEPARATORS.split(joined[found.start():], 1)[0]
            where = on_lines[position] if mappable else None
            if not APT_YES.search(segment):
                fix = None
                if where:
                    fix = make_fix("certain", "Add -y to apt-get install",
                                   [replace_edit(where[0], where[1].end(), "", " -y")])
                issues.append(make_issue("apt-no-yes", "error", item["start"],
                                         "'" + found.group(1) + " install' without -y stops to ask a question, so the "
                                         "build fails.", fix))
            if not had_update and position == 0:
                fix = None
                if where:
                    fix = make_fix("suggested", "Run apt-get update first in the same RUN",
                                   [replace_edit(where[0], where[1].start(), "", "apt-get update && ")])
                issues.append(make_issue("apt-no-update", "warning", item["start"],
                                         "'" + found.group(1) + " install' without 'apt-get update' in the same RUN often "
                                         "fails with 'Unable to locate package'.", fix))
        if APT_UPDATE.search(joined):
            updated = True
    return issues


# -- checks that look at the project folder ----------------------------------------------------

def check_source(folder, src, rules):
    """
    How a COPY source looks in the folder: {"status": ok | case | missing | ignored | nomatch | outside, ...}.
    "case" and "missing" carry the "parts" of the path as it should be written ("near" lists close names).
    """
    rel = posixpath.normpath(src.replace("\\", "/").lstrip("/") or ".")
    if rel == ".." or rel.startswith("../"):
        return {"status": "outside"}
    if rel == ".":
        return {"status": "ok", "count": 1}

    if any(char in rel for char in "*?["):
        found = glob.glob(os.path.join(glob.escape(folder), *rel.split("/")))
        kept = [path for path in found if not is_ignored(os.path.relpath(path, folder).replace(os.sep, "/"), rules)]
        if kept:
            return {"status": "ok", "count": len(kept)}
        return {"status": "ignored" if found else "nomatch"}

    parts = rel.split("/")
    fixed = []
    current = folder
    changed = False
    for position, part in enumerate(parts):
        try:
            names = os.listdir(current)
        except OSError:
            return {"status": "ok", "count": 1}
        if part in names:
            fixed.append(part)
        else:
            same = [name for name in names if name.lower() == part.lower()]
            if len(same) != 1:
                near = difflib.get_close_matches(part, names, n=3, cutoff=0.75)
                return {"status": "missing", "part": part, "near": near,
                        "parts": fixed + [near[0] if near else part] + parts[position + 1:]}
            fixed.append(same[0])
            changed = True
        current = os.path.join(current, fixed[-1])

    if is_ignored("/".join(fixed), rules):
        return {"status": "ignored"}
    return {"status": "case" if changed else "ok", "parts": fixed, "count": 1}


def rebuild(src, parts):
    """The path as the owner wrote it (a "./" start and a "/" end kept) with other parts."""
    return ("./" if src.startswith("./") else "") + "/".join(parts) + ("/" if src.endswith("/") else "")


def image_path(workdir, dest):
    """(absolute path inside the image, True when it is a folder) for the destination of a COPY."""
    is_folder = dest.endswith("/") or dest in (".", "..")
    return posixpath.normpath(dest if dest.startswith("/") else posixpath.join(workdir, dest)), is_folder


def is_covered(path, copies, folder, rules):
    """True when one of the COPY / ADD lines puts the file `path` into the image."""
    for copy in copies:
        dest, is_folder, sources = copy["dest"], copy["is_folder"], copy["sources"]
        for src in sources:
            rel = posixpath.normpath(src.replace("\\", "/").lstrip("/") or ".")
            matches = [rel]
            if any(char in rel for char in "*?["):
                matches = [os.path.relpath(found, folder).replace(os.sep, "/")
                           for found in glob.glob(os.path.join(glob.escape(folder), *rel.split("/")))]
            for match in matches:
                local = folder if match == "." else os.path.join(folder, *match.split("/"))
                if os.path.isdir(local):
                    prefix = dest.rstrip("/") + "/"
                    if path.startswith(prefix):
                        inner = path[len(prefix):]
                        full = inner if match == "." else match + "/" + inner
                        if os.path.isfile(os.path.join(local, *inner.split("/"))) and not is_ignored(full, rules):
                            return True
                elif os.path.isfile(local) and not is_ignored(match, rules):
                    target = posixpath.join(dest, posixpath.basename(match)) if is_folder or len(sources) > 1 else dest
                    if path == target:
                        return True
    return False


def start_file(words):
    """The script a start command runs ("python app.py" -> "app.py"), or None when it is not a plain script."""
    if not words:
        return None
    if INTERPRETER.match(posixpath.basename(words[0])):
        for word in words[1:]:
            if word in CODE_FLAGS:
                return None
            if word.startswith("-"):
                continue
            return word if SCRIPT_FILE.search(word) else None
        return None
    if SCRIPT_FILE.search(words[0]) and (words[0].startswith("./") or words[0].startswith("/")):
        return words[0]
    return None


def check_copy(item, bodies, stage, stages, folder, rules):
    """A COPY or ADD line: build stage, source files and destination. Returns the issues."""
    issues = []
    flags, words = split_copy(item["args"])
    if words is None or item["heredoc"]:
        stage["unknown"] = True
        return issues
    if len(words) < 2:
        return [make_issue("copy-arguments", "error", item["start"],
                           item["keyword"] + " needs at least one source and a destination.")]

    origin = next((flag.split("=", 1)[1] for flag in flags if flag.startswith("--from=")), None)
    if origin is not None:
        stage["unknown"] = True
        known = [other["name"] for other in stages[:-1] if other["name"]]
        if origin.isdigit() or origin.lower() in [name.lower() for name in known] or not known:
            return issues
        near = difflib.get_close_matches(origin.lower(), [name.lower() for name in known], n=1, cutoff=0.75)
        if near:
            real = next(name for name in known if name.lower() == near[0])
            issues.append(make_issue("unknown-stage", "warning", item["start"],
                                     "'" + origin + "' is not a build stage. Did you mean the stage '" + real + "'?",
                                     token_fix(bodies, item, origin, real, "suggested", "Use the stage " + real)))
        return issues

    sources, dest = words[:-1], words[-1]
    if any(src.startswith(("http://", "https://", "git@")) or ARCHIVE.search(src) for src in sources) \
            and item["keyword"] == "ADD":
        stage["unknown"] = True
        return issues
    if "$" in dest or any("$" in src for src in sources) or stage["workdir"] is None:
        stage["unknown"] = True
        return issues

    total = 0
    for src in sources:
        result = check_source(folder, src, rules)
        status = result["status"]
        total += result.get("count", 0)
        if status == "ok":
            continue
        stage["problem"] = True
        rel = posixpath.normpath(src.replace("\\", "/").lstrip("/") or ".")
        if status == "outside":
            issues.append(make_issue("copy-outside", "error", item["start"],
                                     "'" + src + "' is outside the build folder. Docker cannot copy files from above it."))
        elif status == "nomatch":
            issues.append(make_issue("copy-missing", "error", item["start"], "No file matches '" + src + "' in your folder."))
        elif status == "ignored":
            issues.append(make_issue("copy-ignored", "error", item["start"],
                                     "'" + src + "' is excluded by .dockerignore, so COPY cannot find it."))
        elif status == "case":
            new = rebuild(src, result["parts"])
            fix = token_fix(bodies, item, src, new, "certain", "Write " + new) if rebuild(src, rel.split("/")) == src else None
            issues.append(make_issue("copy-case", "error", item["start"],
                                     "'" + src + "' is written with different capital letters than the file '" + new +
                                     "'. That works on Windows and macOS but fails on Linux.", fix))
        else:
            near = result["near"]
            message = "'" + src + "' is not in your folder."
            fix = None
            if near:
                new = rebuild(src, result["parts"])
                message += " Closest name: '" + new + "'."
                if rebuild(src, rel.split("/")) == src:
                    fix = token_fix(bodies, item, src, new, "suggested", "Use " + new)
            issues.append(make_issue("copy-missing", "error", item["start"], message, fix))

    if (len(sources) > 1 or total > 1) and not stage["problem"] and not dest.endswith("/") and dest not in (".", ".."):
        issues.append(make_issue("copy-destination", "error", item["start"],
                                 "More than one file is copied, so the destination '" + dest + "' must end with /.",
                                 token_fix(bodies, item, dest, dest + "/", "certain", "Write " + dest + "/")))

    path, is_folder = image_path(stage["workdir"], dest)
    stage["copies"].append({"sources": sources, "dest": path, "is_folder": is_folder})
    return issues


def check_start(item, bodies, stage, folder, rules):
    """CMD / ENTRYPOINT that runs a script which never gets into the image. Returns the issues."""
    if stage["unknown"] or stage["problem"] or stage["workdir"] is None or item["heredoc"]:
        return []
    target = start_file(split_words(item["args"]))
    if not target or "$" in target:
        return []

    path = posixpath.normpath(target if target.startswith("/") else posixpath.join(stage["workdir"], target))
    base = posixpath.basename(path)
    if any(base in run for run in stage["runs"]):
        return []

    local = None if target.startswith("/") else (target[2:] if target.startswith("./") else target)
    if is_covered(path, stage["copies"], folder, rules):
        script = os.path.join(folder, *local.split("/")) if local else ""
        if script.endswith(".sh") and os.path.isfile(script):
            try:
                with open(script, "rb") as file:
                    crlf = b"\r\n" in file.read(4096)
            except OSError:
                crlf = False
            if crlf:
                return [make_issue("script-crlf", "warning", item["start"],
                                   "'" + target + "' has Windows line endings (CRLF). On Linux it fails with 'no such "
                                   "file or directory'. Save it with LF line endings.")]
        return []

    severity = "error" if stage["official"] else "warning"
    first = "'" + target + "' is started here, but the Dockerfile never copies it into the image"
    if local and os.path.isfile(os.path.join(folder, *local.split("/"))):
        if is_ignored(local, rules):
            return [make_issue("start-ignored", severity, item["start"],
                               first + ", and .dockerignore excludes it.")]
        line = "COPY " + shlex.quote(local) + " " + shlex.quote(path)
        return [make_issue("start-not-copied", severity, item["start"], first + ".",
                           make_fix("suggested", "Add: " + line, [insert_edit(item["start"], line)]))]

    near = []
    if local:
        directory = os.path.join(folder, *posixpath.dirname(local).split("/")) if posixpath.dirname(local) else folder
        try:
            names = [name for name in os.listdir(directory) if os.path.isfile(os.path.join(directory, name))]
        except OSError:
            names = []
        near = difflib.get_close_matches(posixpath.basename(local), names, n=1, cutoff=0.75)
    if near:
        new = target[:len(target) - len(posixpath.basename(target))] + near[0]
        return [make_issue("start-missing", severity, item["start"],
                           "'" + target + "' is not in your folder. Closest file: '" + near[0] + "'.",
                           token_fix(bodies, item, target, new, "suggested", "Use " + new))]
    return [make_issue("start-missing", severity, item["start"],
                       first + ", and no such file is in your folder.")]


def check_files(instructions, bodies, folder, name):
    """COPY / ADD sources, --from stages and the start script, checked against the project folder."""
    issues = []
    rules = load_ignore(folder, name)
    stages = []

    for item in instructions:
        keyword = item["keyword"]
        if keyword == "FROM":
            found = FROM_ARGS.match(item["args"])
            base = found.group(1) if found else ""
            earlier = next((stage for stage in stages if found and stage["name"] and stage["name"].lower() == base.lower()), None)
            stages.append({"name": found.group(2) if found and found.group(2) else "", "workdir": "/",
                           "official": earlier["official"] if earlier else "/" not in base,
                           "copies": list(earlier["copies"]) if earlier else [], "runs": list(earlier["runs"]) if earlier else [],
                           "unknown": earlier["unknown"] if earlier else False,
                           "problem": earlier["problem"] if earlier else False})
            continue
        if not stages:
            continue
        stage = stages[-1]

        if keyword == "RUN":
            stage["runs"].append(item["args"])
        elif keyword == "WORKDIR":
            value = item["args"].strip().strip("\"'")
            if "$" in value or stage["workdir"] is None:
                stage["workdir"] = None
            else:
                stage["workdir"] = posixpath.normpath(value if value.startswith("/") else posixpath.join(stage["workdir"], value))
        elif keyword in ("COPY", "ADD"):
            issues += check_copy(item, bodies, stage, stages, folder, rules)
        elif keyword in ("CMD", "ENTRYPOINT"):
            issues += check_start(item, bodies, stage, folder, rules)
    return issues


def lint(text, folder=None, name="Dockerfile"):
    """
    All issues of the Dockerfile text, by line. With `folder` the files it names are looked for there too.
    An issue is {"rule", "severity" (error | warning), "line", "message", "fix"}; "fix" is None or from make_fix.
    """
    parsed = parse(text)
    instructions, bodies = parsed["instructions"], parsed["lines"]
    issues = []
    for check in (check_keywords, check_structure, check_json, check_apt):
        issues += check(instructions, bodies)
    if folder:
        issues += check_files(instructions, bodies, folder, name)
    return sorted(issues, key=lambda issue: issue["line"])
