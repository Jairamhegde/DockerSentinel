"""
Turns the issues of dockerlint into one proposed Dockerfile, shows it next to the original and, only when the owner
agrees, writes it (one backup, and only if the file is unchanged since it was read).
"""

import difflib
import itertools
import os
import shutil

from sentinel.recovery import dockerlint, sourcecheck, sourcefix


MAX_PASSES = 3
CONTEXT_LINES = 1
MARKS = {"error": "x", "warning": "!"}


def overlaps(first, second):
    """True when two column spans on one line touch (two inserts at the same column also clash)."""
    if first[0] == first[1] == second[0] == second[1]:
        return True
    return first[0] < second[1] and second[0] < first[1]


def apply_fixes(text, issues):
    """
    One pass: apply the fix of every issue that has one and still fits (the text it replaces must be there, and it
    must not touch another fix). Returns (new text, the issues whose fix was applied).
    """
    lines = text.splitlines(keepends=True)
    ending = "\r\n" if "\r\n" in text else "\n"
    claimed = {}
    replaced = {}
    inserted = {}
    done = []

    for issue in issues:
        fix = issue.get("fix")
        if not fix:
            continue
        spans, plain, ok = [], [], True
        for edit in fix["edits"]:
            index = edit["line"] - 1
            if index < 0 or index >= len(lines):
                ok = False
                break
            if "insert" in edit:
                plain.append((index, edit["insert"]))
                continue
            body = lines[index].rstrip("\r\n")
            span = (edit["col"], edit["col"] + len(edit["old"]))
            if body[span[0]:span[1]] != edit["old"] or any(overlaps(span, other) for other in claimed.get(index, []) + [
                    s for i, s in spans if i == index]):
                ok = False
                break
            spans.append((index, span))
        if not ok:
            continue
        for index, span in spans:
            claimed.setdefault(index, []).append(span)
        for edit in fix["edits"]:
            if "insert" not in edit:
                replaced.setdefault(edit["line"] - 1, []).append(edit)
        for index, line in plain:
            inserted.setdefault(index, []).append(line)
        done.append(issue)

    for index, edits in replaced.items():
        body = lines[index].rstrip("\r\n")
        tail = lines[index][len(body):]
        for edit in sorted(edits, key=lambda item: item["col"], reverse=True):
            body = body[:edit["col"]] + edit["new"] + body[edit["col"] + len(edit["old"]):]
        lines[index] = body + tail

    for index in sorted(inserted, reverse=True):
        for line in reversed(inserted[index]):
            lines.insert(index, line + ending)
    return "".join(lines), done


def plan(text, issues, relint=None):
    """
    The proposed text after every fix. Fixing can show the next mistake (a corrected keyword lets the next check run),
    so `relint(text)` is asked again, up to MAX_PASSES times. Returns {"text", "applied", "remaining"}.
    """
    current = text
    applied = []
    pending = issues
    for _ in range(MAX_PASSES):
        new_text, done = apply_fixes(current, pending)
        if not done:
            break
        applied += done
        current = new_text
        pending = relint(current) if relint else []
    remaining = relint(current) if relint else [issue for issue in issues if issue not in applied]
    return {"text": current, "applied": applied, "remaining": remaining}


def count_errors(issues):
    return sum(1 for issue in issues if issue["severity"] == "error")


def choose_candidate(candidates):
    """The nearest real image whose sandbox test passed, else the nearest one (None when there is none)."""
    for candidate in candidates:
        if (candidate.get("test") or {}).get("passed"):
            return candidate
    return candidates[0] if candidates else None


def image_issues(client, folder, name, test=True, printer=lambda text: None):
    """
    Issues for the FROM lines of the file whose image does not exist, with the nearest real image as a suggested fix.
    Asks the registry (nothing is downloaded unless `test` pulls a similar image into a sandbox).
    """
    try:
        references = [item for item in sourcecheck.scan_file(folder, name) if item["editable"]]
    except sourcefix.SourceError:
        return []
    if not references:
        return []

    issues = []
    text_lines = sourcefix.read_file(folder, name).splitlines()
    for result in sourcecheck.check_images(client, references, test=test, printer=printer):
        for place in result["where"]:
            line = place["line"] - 1
            if result["status"] == "unknown":
                issues.append(dockerlint.make_issue("image-unchecked", "warning", line, "The image " + result["image"] +
                                                    " could not be checked (no network?)."))
                continue
            if result["status"] != "missing":
                continue
            best = choose_candidate(result["candidates"])
            message = "The image " + result["image"] + " does not exist (a spelling mistake, or a private image)."
            fix = None
            found = sourcefix._FROM_LINE.match(text_lines[line]) if line < len(text_lines) else None
            if best and found and found.group(2) == result["image"]:
                passed = (best.get("test") or {}).get("passed")
                message += " Nearest real image: " + best["image"] + (" (started and stayed up in a test)." if passed else ".")
                fix = dockerlint.make_fix("suggested", "Use the image " + best["image"],
                                          [dockerlint.replace_edit(line, found.start(2), result["image"], best["image"])])
            issues.append(dockerlint.make_issue("image-missing", "error", line, message, fix))
    return issues


def describe(issues):
    """The issues as lines of text, one per problem."""
    lines = []
    for issue in issues:
        fix = issue.get("fix")
        tag = ""
        if fix:
            tag = "  [fix: " + fix["note"] + ("" if fix["tier"] == "certain" else " - best guess") + "]"
        lines.append(MARKS.get(issue["severity"], "?") + " line " + str(issue["line"]) + ": " + issue["message"] + tag)
    return lines


def cut(text, width):
    text = text.replace("\t", "    ")
    return text if len(text) <= width else text[:max(width - 3, 0)] + "..."


def side_by_side(old, new, width=100, color=False):
    """
    The original and the proposed file next to each other: only the changed lines and one line around them. A changed row
    starts with "!" and, with `color`, is red on the left and green on the right.
    """
    old_lines = old.splitlines()
    new_lines = new.splitlines()
    half = max((width - 9) // 2, 20)
    red, green, off = ("\033[31m", "\033[32m", "\033[0m") if color else ("", "", "")

    def row(mark, left, right, left_number, right_number):
        left_text = (str(left_number).rjust(3) + " " + cut(left, half)).ljust(half + 4) if left is not None else " " * (half + 4)
        right_text = (str(right_number).rjust(3) + " " + cut(right, half)) if right is not None else ""
        if mark == "!":
            left_text = red + left_text + off if left is not None else left_text
            right_text = green + right_text + off if right is not None else right_text
        return mark + " " + left_text + " | " + right_text

    rows = ["  " + "Your Dockerfile".ljust(half + 4) + " | Proposed Dockerfile", "  " + "-" * (half + 4) + "-+-" + "-" * (half + 4)]
    opcodes = difflib.SequenceMatcher(None, old_lines, new_lines).get_opcodes()
    for position, (tag, a1, a2, b1, b2) in enumerate(opcodes):
        if tag == "equal":
            size = a2 - a1
            head = 0 if position == 0 else min(CONTEXT_LINES, size)
            tail = 0 if position == len(opcodes) - 1 else min(CONTEXT_LINES, size - head)
            for offset in range(head):
                rows.append(row(" ", old_lines[a1 + offset], new_lines[b1 + offset], a1 + offset + 1, b1 + offset + 1))
            if size > head + tail:
                rows.append("  " + "...")
            for offset in range(size - tail, size):
                rows.append(row(" ", old_lines[a1 + offset], new_lines[b1 + offset], a1 + offset + 1, b1 + offset + 1))
            continue
        for offset, (left, right) in enumerate(itertools.zip_longest(old_lines[a1:a2], new_lines[b1:b2])):
            rows.append(row("!", left, right, a1 + offset + 1 if left is not None else None,
                            b1 + offset + 1 if right is not None else None))
    return rows


def apply_to_file(folder, name, expected_hash, new_text):
    """Write the proposed text (a backup is kept) and return the backup path. Raises sourcefix.SourceError."""
    if not new_text.strip():
        raise sourcefix.SourceError("The proposed Dockerfile is empty, so nothing was written.")
    path = sourcefix.resolve_source(folder, name)
    if sourcefix.fingerprint(sourcefix.read_file(folder, name)) != expected_hash:
        raise sourcefix.SourceError("The file changed since it was checked. Run the test again.")
    backup = sourcefix.backup_file(path)
    sourcefix.write_file(path, new_text)
    return backup


def find_dockerfiles(folder, name=None):
    """The Dockerfile names to test in the folder: the one asked for, or every Dockerfile in its top level."""
    if name:
        return [name]
    found = []
    for entry in sorted(os.listdir(folder)):
        path = os.path.join(folder, entry)
        if sourcefix.is_dockerfile(entry) and os.path.isfile(path) and not os.path.islink(path):
            found.append(entry)
    return found


def terminal_width():
    return min(shutil.get_terminal_size((100, 20)).columns, 160)
