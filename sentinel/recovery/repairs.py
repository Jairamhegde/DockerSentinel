"""
Repairs.

Proposes a fix for a start command that cannot run (a spelling mistake, a
wrong file name). A proposal is never applied straight away: the recovery
manager first starts a test copy of the container with it (preflight.py).

  trusted=True   the command of the last good run: may be applied on its own
  trusted=False  a spelling guess: reported to the user, never applied

Pure logic: no Docker, no database.
"""

import difflib
import posixpath
import shlex

from sentinel.diagnosis import rules


# Words in an error that mean a file of the start command could not be opened.
FILE_ERRORS = ("can't open", "cannot open", "no such file", "cannot find module")
# How alike two file names must be (0 to 1), and how many of them are tried.
NAME_LIKENESS = 0.7
MAX_FILE_GUESSES = 3


def start_text(command, entrypoint):
    """
    The full start command as one line, for messages.
    """
    return shlex.join(list(entrypoint or []) + list(command or []))


def missing_arguments(argv, text):
    """
    Positions of the command's file arguments that the error names as not
    openable. Only words with a "/" or an extension count as files, so a log
    line about some other file never changes the command.
    """
    lowered = text.lower()
    if not any(words in lowered for words in FILE_ERRORS):
        return []

    positions = []
    for position, word in enumerate(argv):
        name = posixpath.basename(word)
        if word.startswith("-") or " " in word or ("/" not in word and "." not in name):
            continue
        if name and name in text:
            positions.append(position)
    return positions


def command_is_broken(config, evidence):
    """
    True when the failure says the program or a file of the command could not be opened.
    """
    text = rules.get_text(evidence)
    argv = list(config.get("Entrypoint") or []) + list(config.get("Cmd") or [])
    return rules.find_missing_program(text) is not None or bool(missing_arguments(argv, text))


def closest_files(name, files):
    """
    The files that could be what `name` was meant to be, most alike first.
    A different extension is a different kind of file, so it never counts.
    """
    extension = posixpath.splitext(name)[1]
    same_kind = [other for other in files if posixpath.splitext(other)[1] == extension]
    return difflib.get_close_matches(name, same_kind, n=MAX_FILE_GUESSES, cutoff=NAME_LIKENESS)


def proposal(command, entrypoint, trusted, reason):
    return {"command": command, "entrypoint": entrypoint, "trusted": trusted, "reason": reason}


def restore_proposals(command, entrypoint, good):
    """The start command changed since it last worked: put the old one back."""
    old_command = good.get("_argv.command")
    old_entrypoint = good.get("_argv.entrypoint")
    if not (old_command or old_entrypoint) or (old_command, old_entrypoint) == (command, entrypoint):
        return []

    return [proposal(old_command, old_entrypoint, True,
                     "The start command '" + start_text(command, entrypoint) + "' cannot run. It worked before "
                     "as '" + start_text(old_command, old_entrypoint) + "'.")]


def guess(command, entrypoint, position, replacement, what):
    """A proposal that replaces one word of the start command."""
    head = len(entrypoint or [])
    argv = list(entrypoint or []) + list(command or [])
    wrong = argv[position]
    argv[position] = replacement
    command, entrypoint = argv[head:] or None, argv[:head] or None

    return proposal(command, entrypoint, False,
                    "'" + wrong + "' looks like a " + what + " for '" + replacement + "'. Start it with: " +
                    start_text(command, entrypoint))


def program_proposals(command, entrypoint, text):
    """The program name looks like a typo of a common one."""
    missing = rules.find_missing_program(text)
    better = rules.suggest_program(missing) if missing else None
    argv = list(entrypoint or []) + list(command or [])
    if better is None or not argv or argv[0] != missing:
        return []

    return [guess(command, entrypoint, 0, better, "spelling mistake")]


def file_proposals(command, entrypoint, text, workdir, list_files):
    """A file in the command does not exist: try the most similar names next to it."""
    argv = list(entrypoint or []) + list(command or [])

    for position in missing_arguments(argv, text):
        folder, name = posixpath.split(argv[position])
        directory = posixpath.normpath(posixpath.join(workdir or "/", folder))
        if directory == "/":
            continue        # the whole image is far too much to read and to guess from

        files = list_files(directory)
        if name in files:
            continue        # it is there, so the problem is something else

        return [guess(command, entrypoint, position, posixpath.join(folder, other), "wrong file name")
                for other in closest_files(name, files)]

    return []


def command_repairs(config, good, evidence, list_files):
    """
    config      the Config section of `docker inspect` of the failed container
    good        the settings of the last good run, or None
    evidence    collected by collector.get_evidence()
    list_files  directory -> names of the files in it, inside the container

    Returns the proposals to try, best first. Empty when there is nothing sensible.
    """
    if not command_is_broken(config, evidence):
        return []

    command = config.get("Cmd") or None
    entrypoint = config.get("Entrypoint") or None
    text = rules.get_text(evidence)

    return (restore_proposals(command, entrypoint, good or {}) +
            program_proposals(command, entrypoint, text) +
            file_proposals(command, entrypoint, text, config.get("WorkingDir"), list_files))
