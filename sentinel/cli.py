"""
Command line interface: the `sentinel` command and its sub-commands (see the README).
It connects the collector, rules, store, ticket printer, recovery manager and notifier.
"""

import argparse
import os
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from datetime import datetime

import docker

from sentinel.recovery import automation
from sentinel.notifications import desktop, webhook
from sentinel.monitoring import collector
from sentinel.interface import demo
from sentinel import config, envfile
from sentinel.watcher import Watcher
from sentinel.notifications import notifier as notifier_module
from sentinel.storage import store
from sentinel.monitoring import tracker
from sentinel.interface.ticket import print_ticket


print_lock = threading.Lock()


def connect_to_docker():
    """
    Connect to Docker, or exit with a clear message instead of a traceback.
    """
    try:
        client = docker.from_env(timeout=120)  # Docker can be slow right after it starts
        client.ping()
    except docker.errors.DockerException as error:
        print("Could not connect to Docker.")
        print("Make sure Docker is running and your user is allowed to use it")
        print("(on Linux: add yourself to the 'docker' group).")
        print()
        print("Details: " + str(error))
        sys.exit(1)

    return client


def show(ticket_id, when, trigger, evidence, findings):
    """
    Print one ticket. The lock stops two threads from printing on top
    of each other.
    """
    print_lock.acquire()

    print_ticket(
        ticket_id,
        when,
        trigger,
        evidence["name"],
        evidence["image"],
        evidence["exit_code"],
        evidence["error"],
        findings,
        evidence["logs"],
    )

    print_lock.release()


def safe_print(text):
    with print_lock:
        print(text)


def show_ticket(ticket_id, when, trigger, evidence, findings):
    """
    Print a new ticket in the terminal. Passed to the Watcher, which calls it
    for every new problem.
    """
    show(ticket_id, when, trigger, evidence, findings)


def run_check():
    client = connect_to_docker()
    problems = collector.find_current_problems(client)

    if len(problems) == 0:
        print("No problems found. All containers look fine.")
        return

    print("Found " + str(len(problems)) + " container(s) with problems.")
    print()

    for trigger, evidence in problems:
        findings = tracker.diagnose_with_history(evidence)
        ticket_id, is_new = store.save_diagnosis(trigger, evidence, findings)
        when = datetime.now().strftime("%H:%M:%S")
        show(ticket_id, when, trigger, evidence, findings)


def run_watch(recover):
    """
    "sentinel watch": monitor in the terminal until Ctrl+C.
    Checks Docker first (so a clear message is shown right away), then hands
    everything to the Watcher, which does the same work as in the interface.
    """
    connect_to_docker()

    print("DockerSentinel is watching your containers... (Ctrl+C to stop)")
    print("Tickets are saved to " + store.get_db_path())
    warning = store.path_warning()
    if warning:
        print("WARNING: " + warning)

    print("Desktop notifications: " + ("ON" if desktop.is_enabled() and desktop.is_available() else "OFF"))
    print("Webhook: " + ("ON" if webhook.is_configured() else "OFF (set WEBHOOK_URL or use the interface)"))

    if not recover:
        print("Auto-recovery: OFF (--no-recover). Sentinel only diagnoses and notifies.")
    elif automation.ansible_available():
        print("Auto-recovery: ON (Ansible playbooks in " + automation.PLAYBOOK_DIR + ")")
    else:
        print("Auto-recovery: ON, but Ansible is NOT installed - recovery will fail until you install it:")
        print("    sudo apt install ansible        (Fedora: sudo dnf install ansible)")
    print()

    watcher = Watcher(printer=safe_print, on_ticket=show_ticket)
    ok, message = watcher.start(recover)
    if not ok:
        print(message)
        sys.exit(1)

    if store.retention_days() > 0:
        print("Old data is deleted after " + str(store.retention_days()) + " days (SENTINEL_RETENTION_DAYS).")
    else:
        print("Tickets and snapshots are kept until you remove them ('sentinel db truncate').")

    try:
        while True:
            time.sleep(1)
    finally:
        watcher.stop()


def run_db(arguments):
    if arguments.db_command == "check":
        report = store.check()
        print("Database:     " + report["path"])
        print("Size:         " + str(round(report["size"] / 1024, 1)) + " KB")
        print("Schema:       version " + str(report["version"]) + " of " + str(len(store.MIGRATIONS)))
        print("Journal:      " + report["journal_mode"])
        print("Integrity:    " + report["integrity"])
        print("Rows:         " + ", ".join(name + "=" + str(count) for name, count in report["rows"].items()))
        if report["integrity"] != "ok":
            sys.exit(1)
    elif arguments.db_command == "prune":
        days = arguments.days if arguments.days is not None else store.retention_days()
        if days <= 0:
            print("Nothing to do: data is kept forever. Use --days N to delete data older than N days.")
            return
        removed = store.prune(days)
        print("Removed " + str(removed["diagnoses"]) + " ticket(s) and " + str(removed["snapshots"]) +
              " snapshot(s) older than " + str(days) + " days. The newest good snapshot of each app is kept.")
    elif arguments.db_command == "truncate":
        run_truncate(arguments)
    elif arguments.db_command == "backup":
        try:
            path = store.backup(arguments.file)
        except FileExistsError as error:
            print("Not overwriting: " + str(error))
            sys.exit(1)
        print("Backup saved to " + path)


def run_truncate(arguments):
    tickets = arguments.tickets or arguments.all
    snapshots = arguments.snapshots or arguments.all
    if not (tickets or snapshots):
        print("Say what to clear: --tickets, --snapshots, --all (both).")
        sys.exit(1)

    what = []
    if tickets:
        what.append("tickets")
    if snapshots:
        what.append("snapshots (including the 'last good' versions used for rollback)")
    print("This will permanently delete: " + ", ".join(what) + ".")
    print("Database: " + store.get_db_path())

    if not arguments.yes:
        if input("Type 'yes' to continue: ").strip().lower() != "yes":
            print("Cancelled. Nothing was deleted.")
            return

    if not arguments.no_backup:
        print("Backup saved to " + store.backup())

    removed = store.truncate(tickets=tickets, snapshots=snapshots)
    print("Deleted " + ", ".join(str(count) + " " + table for table, count in removed.items()) + ".")


def run_gui(arguments):
    """
    "sentinel gui": open the interface in the browser. Monitoring starts only with --start.
    Runs until Ctrl+C.
    """
    from sentinel.interface import api

    watcher = Watcher(printer=safe_print)
    server = api.ApiServer(watcher, port=arguments.port)
    server.allow_remote_recovery = not arguments.no_recover
    try:
        server.start()
    except OSError as error:
        print("Could not start the interface: " + str(error))
        sys.exit(1)

    print("DockerSentinel interface:  " + server.url)
    print("Data is kept in:           " + store.get_db_path())
    print("(Keep this window open. Press Ctrl+C to stop.)")

    if arguments.start:
        ok, message = watcher.start(not arguments.no_recover)
        print(message)

    if not arguments.no_browser:
        try:
            webbrowser.open(server.url)
        except Exception:
            print("Open the address above in your browser.")

    try:
        while True:
            time.sleep(1)
    finally:
        watcher.stop()
        server.stop()


def run_try_image(arguments):
    """
    "sentinel try-image IMAGE": test the image in a separate copy; with --replace the container is
    replaced only if the test passes (the old one is kept).
    Exit code: 0 passed, 1 failed the test, 2 could not be tested.
    """
    from sentinel.recovery import preflight

    if arguments.replace and not arguments.container:
        print("--replace needs --container NAME (which container to replace).")
        sys.exit(2)
    if not 1 <= arguments.wait <= 600:
        print("--wait must be between 1 and 600 seconds.")
        sys.exit(2)
    if arguments.replace and not automation.ansible_available():
        print("Replacing a container needs Ansible (not found). The test alone works without it.")
        sys.exit(2)

    try:
        client = docker.from_env(timeout=120)
        client.ping()
    except docker.errors.DockerException as error:
        print("Could not connect to Docker: " + str(error))
        sys.exit(2)

    settings = {}
    if arguments.container:
        try:
            attrs = client.containers.get(arguments.container).attrs
            try:
                image_config = client.images.get(attrs["Image"]).attrs["Config"]
            except docker.errors.DockerException:
                image_config = {}
            settings = preflight.candidate_settings(attrs, image_config)
        except docker.errors.NotFound:
            print("There is no container called '" + arguments.container + "'.")
            sys.exit(2)

    print("Testing " + arguments.image + " for " + str(arguments.wait) + " s in a separate copy.")
    print("Your running containers are not touched. The copy has no ports and no volumes, and is removed afterwards.")
    if settings:
        print("It uses the settings of '" + arguments.container + "': " + ", ".join(sorted(settings)) + ".")

    def show_progress(seconds):
        """Tell the user the test is still going."""
        print("  ... " + str(int(seconds)) + " s, still running")

    result = preflight.run_candidate(client, arguments.image, settings, arguments.wait,
                                     one_shot=arguments.one_shot, base=arguments.container or arguments.image,
                                     progress=show_progress)

    if result["error"]:
        print("Could not run the test: " + result["reason"])
        sys.exit(2)

    if not result["passed"]:
        print()
        print("FAILED: " + result["reason"] + ".")
        evidence = result["evidence"]
        if evidence is not None and result["findings"]:
            print_ticket("try", datetime.now().strftime("%H:%M:%S"), "test failed", evidence["name"],
                         arguments.image, evidence["exit_code"], evidence["error"], result["findings"],
                         evidence["logs"])
        print("Nothing was changed. Fix the image, then run this check again.")
        sys.exit(1)

    print("PASSED: " + result["reason"] + ".")
    if not arguments.replace:
        if arguments.container:
            print("To use it, run again with --replace (the old container is kept so you can go back).")
        sys.exit(0)

    if not arguments.yes:
        answer = input("Replace '" + arguments.container + "' with " + arguments.image + " now? Type 'yes': ")
        if answer.strip().lower() != "yes":
            print("Cancelled. Nothing was changed.")
            sys.exit(0)

    ok, message = preflight.replace_container(client, arguments.container, arguments.image)
    print(("Done: " if ok else "NOT replaced: ") + message)
    sys.exit(0 if ok else 1)


def ask_to_choose(results, folder, ask=input):
    """
    For every missing image that has suggestions, asks which one to use and changes the
    line (a backup is kept). Nothing is changed unless a number is typed. Returns how many
    lines were changed.
    """
    from sentinel.recovery import sourcecheck, sourcefix

    changed = 0
    for item in sourcecheck.missing_images(results):
        candidates = item["candidates"]
        if not candidates:
            continue
        try:
            answer = ask("Use which image instead of " + item["image"] + "? Type 1-" + str(len(candidates)) +
                         ", or press Enter to leave it: ").strip()
        except EOFError:
            return changed
        if not answer.isdigit() or not 1 <= int(answer) <= len(candidates):
            continue
        try:
            backups = sourcecheck.apply_choice(folder, item, candidates[int(answer) - 1]["image"])
        except sourcefix.SourceError as error:
            print("Not changed: " + str(error))
            continue
        changed += len(backups)
        print("Changed " + str(len(backups)) + " line(s) to " + candidates[int(answer) - 1]["image"] +
              ". Backup: " + ", ".join(backups))
    return changed


def check_source_folder(folder_text, test):
    """
    Finds and checks the image names in a project folder. Returns (folder, results), or
    exits with code 2 when the folder or Docker cannot be used.
    """
    from sentinel.recovery import sourcecheck, sourcefix

    try:
        folder = sourcefix.check_folder(os.path.abspath(os.path.expanduser(folder_text)))
    except sourcefix.SourceError as error:
        print(str(error))
        sys.exit(2)

    references, notes = sourcecheck.scan_project(folder)
    for note in notes:
        print(note)
    if not references:
        return folder, []

    client = connect_to_docker()
    print("Checking " + str(len(references)) + " image name(s) in " + folder + ". The registry is asked, "
          "nothing is downloaded" + (" until a similar image is found and tested (it is pulled and started in a sandbox)"
                                      if test else "") + ".")
    return folder, sourcecheck.check_images(client, references, test=test, printer=print)


def run_check_source(arguments):
    """
    "sentinel check-source [FOLDER]": check the FROM and image: lines and, in a terminal, offer the
    nearest real images for a missing one. Exit code: 0 all exist, 1 one is missing, 2 could not check.
    """
    from sentinel.recovery import sourcecheck

    folder, results = check_source_folder(arguments.folder, not arguments.no_test)
    if not results:
        print("No image names to check (only FROM and image: lines are read).")
        return

    lines = sourcecheck.describe(results)
    print("\n".join(lines) if lines else "Every image name exists.")
    missing = sourcecheck.missing_images(results)
    if missing and sys.stdin.isatty():
        print()
        ask_to_choose(results, folder)
    if any(item["status"] == "unknown" for item in results) and not missing:
        sys.exit(2)
    sys.exit(1 if missing else 0)


def connect_quietly():
    """A Docker client, or None when Docker is not running (the checks that need no Docker still work)."""
    try:
        client = docker.from_env(timeout=120)
        client.ping()
        return client
    except docker.errors.DockerException:
        return None


def test_one_dockerfile(folder, name, arguments, client, noted):
    """
    Checks one Dockerfile, shows the problems and the proposed file next to the original and, after a yes, writes it.
    Returns the number of errors left. `noted` collects notes that are printed once.
    """
    from sentinel.recovery import dockerfix, dockerlint, sourcefix

    text = sourcefix.read_file(folder, name)
    original_hash = sourcefix.fingerprint(text)

    def relint(current):
        return dockerlint.lint(current, folder, name)

    issues = relint(text)
    if client is not None and not arguments.no_images:
        issues = sorted(issues + dockerfix.image_issues(client, folder, name, not arguments.no_test, print),
                        key=lambda issue: issue["line"])
    elif not arguments.no_images and "docker" not in noted:
        noted.add("docker")
        print("Docker is not running, so the image names were not checked (everything else was).")

    print()
    if not issues:
        print(name + ": no problems found.")
        return 0

    fixable = [issue for issue in issues if issue["fix"]]
    print(name + ": " + str(len(issues)) + " problem(s), " + str(len(fixable)) + " with a fix")
    print("\n".join("  " + line for line in dockerfix.describe(issues)))

    result = dockerfix.plan(text, issues, relint)
    # Docker is not asked again for the image names, so the ones without a fix stay in the list.
    left = [issue for issue in result["remaining"]] + [
        issue for issue in issues if issue["rule"].startswith("image-") and not issue["fix"]]
    if not result["applied"] or result["text"] == text:
        return dockerfix.count_errors(issues)
    if dockerfix.count_errors(left) > dockerfix.count_errors(issues):
        print("The proposed fixes would add new errors, so nothing is offered.")
        return dockerfix.count_errors(issues)

    color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    print()
    print("\n".join(dockerfix.side_by_side(text, result["text"], dockerfix.terminal_width(), color)))
    print()
    print(str(len(result["applied"])) + " fix(es) in the proposed file" +
          (", " + str(len(left)) + " problem(s) would remain (they need you)." if left else "."))

    if not arguments.yes:
        if not sys.stdin.isatty():
            print("Not applied (run this in a terminal to be asked, or add --yes).")
            return dockerfix.count_errors(issues)
        try:
            answer = input("Apply these fixes to " + name + "? A backup is kept. [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("y", "yes"):
            print("Nothing was changed.")
            return dockerfix.count_errors(issues)

    try:
        backup = dockerfix.apply_to_file(folder, name, original_hash, result["text"])
    except sourcefix.SourceError as error:
        print("Not changed: " + str(error))
        return dockerfix.count_errors(issues)
    print("Applied. Backup: " + backup)
    return dockerfix.count_errors(left)


def run_test(arguments):
    """
    "sentinel test [FOLDER]": checks the Dockerfile before building, shows the proposed fixed file next to yours and
    applies it when you agree. Exit code: 0 no errors left, 1 errors left, 2 could not check.
    """
    from sentinel.recovery import dockerfix, sourcefix

    folder = os.path.realpath(os.path.abspath(os.path.expanduser(arguments.folder)))
    if not os.path.isdir(folder):
        print("The folder " + folder + " does not exist.")
        sys.exit(2)

    names = dockerfix.find_dockerfiles(folder, arguments.file)
    if not names:
        print("There is no Dockerfile in " + folder + ". Name it with -f.")
        sys.exit(2)

    client = None if arguments.no_images else connect_quietly()
    noted = set()
    errors = 0
    try:
        for name in names:
            errors += test_one_dockerfile(folder, name, arguments, client, noted)
    except sourcefix.SourceError as error:
        print(str(error))
        sys.exit(2)
    sys.exit(1 if errors else 0)


def stream_docker(command, arguments):
    """
    Runs `command + arguments` (for example `docker build ...`), shows its output as it comes and returns
    (exit code, the last lines of the output). Exits with 2 when the docker command is not installed.
    """
    try:
        process = subprocess.Popen(command + arguments, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, errors="replace")
    except OSError as error:
        print("Could not run docker: " + str(error))
        sys.exit(2)

    tail = deque(maxlen=80)
    for line in process.stdout:
        sys.stdout.write(line)
        tail.append(line)
    process.wait()
    return process.returncode, "".join(tail)


def stream_docker_build(arguments):
    """Runs `docker build` with the given options (see stream_docker)."""
    return stream_docker(["docker", "build"], arguments)


def offer_source_fix(folder_text, dockerfile=""):
    """
    After a build failed because an image could not be found: check the image names of the project, show the
    nearest real images and, in a terminal, ask which to use. Returns True when a line was changed (build again).
    """
    from sentinel.recovery import sourcecheck

    print()
    print("[sentinel] The build failed because an image could not be found. Checking your files ...")
    if dockerfile and os.path.basename(dockerfile) != "Dockerfile":
        print("[sentinel] This build uses '" + dockerfile + "'. Only a file named Dockerfile is checked, so "
              "look at the FROM line of that file yourself.")
        return False

    folder, results = check_source_folder(folder_text, True)
    missing = sourcecheck.missing_images(results)
    print("\n".join(sourcecheck.describe(results)))
    if not missing:
        print("[sentinel] Every image named in your files exists. Read the build error above.")
        return False
    if not sys.stdin.isatty():
        return False

    print()
    return ask_to_choose(results, folder) > 0


def run_build(arguments):
    """
    "sentinel build [docker build options] FOLDER": runs `docker build`; when it fails because an image does not
    exist, offers the nearest real images and builds again after you pick one (at most 3 builds).
    Other failures are left alone. Exit code: the one of the last `docker build`.
    """
    from sentinel.recovery import sourcecheck

    arguments = list(arguments)
    if arguments[:1] == ["--"]:
        arguments = arguments[1:]
    folder_text, dockerfile = sourcecheck.parse_build_arguments(arguments)

    code = 0
    for attempt in range(3):
        code, tail = stream_docker_build(arguments)
        if code == 0 or not sourcecheck.looks_like_missing_image(tail):
            sys.exit(code)
        if not offer_source_fix(folder_text, dockerfile):
            sys.exit(code)
        print()
        print("[sentinel] Building again ...")
    sys.exit(code)


def compose_services(folder_text):
    """The service names of the compose project in the folder, or [] when Compose cannot read it."""
    from sentinel.recovery import composemodel

    try:
        model, _ = composemodel.load(os.path.abspath(os.path.expanduser(folder_text)))
    except Exception:
        return []
    return list(model["services"]) if model else []


def run_compose(arguments):
    """
    "sentinel compose up|build|create|pull [options]": runs `docker compose` with the same options. If it fails
    because an image does not exist, offers the nearest real images and runs again (at most 3 times); any other failure
    is explained by service (failing build step, or the dependency that did not start). Exit code: docker's.
    """
    from sentinel.recovery import composerun, sourcecheck

    arguments = list(arguments)
    folder_text, subcommand = composerun.parse_arguments(arguments)
    if subcommand not in composerun.SUPPORTED:
        print("sentinel compose wraps: " + ", ".join(composerun.SUPPORTED) + ". Run other commands with docker compose.")
        sys.exit(2)

    code = 0
    for attempt in range(3):
        code, tail = stream_docker(["docker", "compose"], arguments)
        if code == 0:
            sys.exit(0)
        if sourcecheck.looks_like_missing_image(tail):
            if offer_source_fix(folder_text):
                print()
                print("[sentinel] Running again ...")
                continue
        else:
            lines = composerun.describe_failure(composerun.analyze_failure(tail, compose_services(folder_text)))
            if lines:
                print()
                print("[sentinel] What went wrong:")
                print("\n".join("  " + line for line in lines))
        sys.exit(code)
    sys.exit(code)


def run_history(limit, name="local"):
    from sentinel import hosts
    history = store.load_history(limit, host_id=hosts.resolve(name))
    print(f"Machine: {name}")

    if len(history) == 0:
        print("No problems saved yet.")
        return

    for item in history:
        evidence = {
            "name": item["container_name"],
            "image": item["image"],
            "exit_code": item["exit_code"],
            "error": item["error"],
            "logs": item["logs"],
        }
        when = item["detected_at"].replace("T", " ")
        show(item["id"], when, item["trigger"], evidence, item["findings"])


def run_notify_test():
    """
    Send one test message on each channel that is set up.
    """
    if desktop.is_available():
        print("Desktop: " + desktop.run(desktop.build_command("info", "test", ["Desktop notifications are working."]))[1])
    else:
        print("Desktop: not available (Linux with notify-send is needed).")

    if not webhook.is_configured():
        print("Webhook: not set (WEBHOOK_URL).")
        return
    payload = webhook.build_payload("info", "test message", [], "",
                                    notifier_module.format_message("info", "test message", []))
    try:
        webhook.send(payload)
    except webhook.WebhookError as error:
        print("Webhook: FAILED - " + str(error))
        return
    print("Webhook: test message delivered.")


def main():
    # Settings from a ".env" file in the current folder (for example
    # WEBHOOK_URL). A setting already set in the terminal is never replaced.
    envfile.load_default_files(os.path.dirname(store.get_db_path()))
    config.apply()

    parser = argparse.ArgumentParser(
        prog="sentinel",
        description="Detects, diagnoses and recovers failing Docker containers.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    from sentinel import hosts
    hosts.register(commands)
    commands.add_parser("check", help="check all containers right now")
    watch_parser = commands.add_parser("watch", help="keep watching, recover containers and notify the owner")
    watch_parser.add_argument("--host", action="append", help="repeat for multiple SSH machines (monitor only unless --recover)")
    watch_parser.add_argument("--recover", action="store_true",
                              help="with --host: enable full auto-recovery on registered SSH machines (needs Ansible)")
    watch_parser.add_argument("--no-recover", action="store_true",
                              help="only diagnose and notify, never change containers")

    history_parser = commands.add_parser("history", help="show saved problems")
    history_parser.add_argument("--host", default="local", help="registered machine name or local")
    history_parser.add_argument("-n", type=int, default=10, help="how many to show (default 10)")

    commands.add_parser("demo", help="see what Sentinel does, with a fake app (about 10 seconds)")
    commands.add_parser("notify-test", help="send a test pop-up and a test webhook message")

    gui_parser = commands.add_parser("gui", help="open the graphical interface in your browser")
    gui_parser.add_argument("--port", type=int, default=8765, help="port for the interface (default 8765)")
    gui_parser.add_argument("--no-browser", action="store_true", help="do not open the browser automatically")
    gui_parser.add_argument("--start", action="store_true", help="also start monitoring right away")
    gui_parser.add_argument("--no-recover", action="store_true", help="with --start: only diagnose, never change containers")

    try_parser = commands.add_parser("try-image", help="test a new image next to the running container before using it")
    try_parser.add_argument("image", help="the image to test, for example myapp:2")
    try_parser.add_argument("--container", help="the running container this image would replace (its settings are used for the test)")
    try_parser.add_argument("--wait", type=float, default=tracker.GOOD_AFTER_SECONDS,
                            help="seconds it must keep running (default: the stable time, 30)")
    try_parser.add_argument("--one-shot", action="store_true", help="the image is a job that finishes by itself: exit code 0 counts as a pass")
    try_parser.add_argument("--replace", action="store_true", help="if the test passes, replace --container with the image (the old container is kept)")
    try_parser.add_argument("--yes", action="store_true", help="with --replace: do not ask for confirmation")

    source_parser = commands.add_parser("check-source", help="check the image names in your Dockerfile and compose file")
    source_parser.add_argument("folder", nargs="?", default=".", help="the project folder (default: this folder)")
    source_parser.add_argument("--no-test", action="store_true",
                               help="do not pull and test the similar images that are found, only list them")

    test_parser = commands.add_parser("test", help="check your Dockerfile for mistakes before building and offer one fix "
                                                   "for all of them")
    test_parser.add_argument("folder", nargs="?", default=".", help="the project folder (default: this folder)")
    test_parser.add_argument("-f", "--file", help="the Dockerfile to check (default: every Dockerfile in the folder)")
    test_parser.add_argument("--no-images", action="store_true", help="do not check the image names (works offline)")
    test_parser.add_argument("--no-test", action="store_true", help="do not pull and test the similar images that are found")
    test_parser.add_argument("--yes", action="store_true", help="apply the fixes without asking")

    # "sentinel build" and "sentinel compose" are handled before the parser runs (see main): their options belong to docker.
    commands.add_parser("build", help="run 'docker build'; if an image does not exist, offer the nearest real ones "
                                      "(options are passed to docker build)", add_help=False)
    commands.add_parser("compose", help="run 'docker compose up|build|create|pull'; offer the nearest real images for a "
                                        "missing one and explain a failure by service", add_help=False)

    db_parser = commands.add_parser("db", help="check, clean up or back up the database")
    db_commands = db_parser.add_subparsers(dest="db_command", required=True)
    db_commands.add_parser("check", help="show the schema version, size and integrity")
    prune_parser = db_commands.add_parser("prune", help="delete old tickets and snapshots now")
    prune_parser.add_argument("--days", type=int, help="keep this many days (default: SENTINEL_RETENTION_DAYS or 30)")
    truncate_parser = db_commands.add_parser("truncate", help="delete data on purpose (asks first, saves a backup)")
    truncate_parser.add_argument("--tickets", action="store_true", help="clear saved problems")
    truncate_parser.add_argument("--snapshots", action="store_true", help="clear the run history used for 'what changed' and rollback")
    truncate_parser.add_argument("--all", action="store_true", help="clear tickets and snapshots")
    truncate_parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    truncate_parser.add_argument("--no-backup", action="store_true", help="do not save a backup first")
    backup_parser = db_commands.add_parser("backup", help="copy the database (safe while 'watch' runs)")
    backup_parser.add_argument("file", nargs="?", help="where to save it (default: next to the database)")

    if sys.argv[1:2] in (["build"], ["compose"]):
        try:
            (run_build if sys.argv[1] == "build" else run_compose)(sys.argv[2:])
        except KeyboardInterrupt:
            print()
            print("Stopped.")
        return

    arguments = parser.parse_args()

    try:
        if arguments.command == "host":
            hosts.run(arguments)
        elif arguments.command == "check":
            run_check()
        elif arguments.command == "notify-test":
            run_notify_test()
        elif arguments.command == "watch":
            if arguments.host and arguments.host != ["local"]:
                if arguments.recover and arguments.no_recover:
                    raise SystemExit("Use either --recover or --no-recover, not both.")
                from sentinel.remote import watch_many
                watch_many(arguments.host, show_ticket, recover=arguments.recover)
            else:
                run_watch(not arguments.no_recover)
        elif arguments.command == "db":
            run_db(arguments)
        elif arguments.command == "try-image":
            run_try_image(arguments)
        elif arguments.command == "check-source":
            run_check_source(arguments)
        elif arguments.command == "test":
            run_test(arguments)
        elif arguments.command == "gui":
            run_gui(arguments)
        elif arguments.command == "history":
            run_history(arguments.n, arguments.host)
        elif arguments.command == "demo":
            demo.run_demo(connect_to_docker())
    except KeyboardInterrupt:
        print()
        print("Stopped.")


if __name__ == "__main__":
    main()
