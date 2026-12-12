"""
Command line interface.

    sentinel check         check all containers right now and print problems
    sentinel watch         keep running: detect, save and print new problems,
                           recover containers with Ansible, notify on Telegram
    sentinel watch --no-recover   the same, but never change containers
    sentinel history       show problems saved earlier
    sentinel demo          see what Sentinel does, with a fake app (about 10 seconds)
    sentinel notify-test   check the Telegram setup and send a test message
    sentinel users add +91XXXXXXXXXX --name Ravi [--admin]
                           allow a phone number to register for Telegram alerts
    sentinel users list | remove <phone>
    sentinel gui           open the graphical interface in your browser
    sentinel try-image IMAGE [--container NAME] [--replace]
                           test a new image next to the running container first
    sentinel db check | backup [file] | prune --days N | truncate --all
                           look after the database (health, old data, copy)

This file connects the collector (Docker), the rules (diagnosis), the
store (SQLite), the ticket printer, the recovery manager (Ansible) and
the notifier (Telegram) together.
"""

import argparse
import os
import sys
import threading
import time
import webbrowser
from datetime import datetime

import docker

from sentinel.recovery import automation
from sentinel.notifications import bot
from sentinel.monitoring import collector
from sentinel.interface import demo
from sentinel import config, envfile
from sentinel.watcher import Watcher
from sentinel.notifications import notifier as notifier_module
from sentinel.storage import store
from sentinel.monitoring import tracker
from sentinel.accounts import users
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

    if notifier_module.is_configured():
        active = [user for user in users.list_users() if user["status"] == users.STATUS_ACTIVE]
        username = bot.bot_username()
        print("Telegram alerts: ON - " + str(len(active)) + " registered user(s)")
        if username:
            print("    New users register at https://t.me/" + username +
                  " (admin allows numbers with 'sentinel users add')")
    else:
        print("Telegram alerts: OFF (set SENTINEL_TELEGRAM_TOKEN, see 'sentinel notify-test')")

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
            time.sleep(1)       # the work happens in the Watcher's threads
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
    accounts = arguments.everything
    tickets = arguments.tickets or arguments.all or accounts
    snapshots = arguments.snapshots or arguments.all or accounts
    if not (tickets or snapshots):
        print("Say what to clear: --tickets, --snapshots, --all (both) or --everything (also users and subscribers).")
        sys.exit(1)

    what = []
    if tickets:
        what.append("tickets")
    if snapshots:
        what.append("snapshots (including the 'last good' versions used for rollback)")
    if accounts:
        what.append("users, subscribers and settings")
    print("This will permanently delete: " + ", ".join(what) + ".")
    print("Database: " + store.get_db_path())

    if not arguments.yes:
        if input("Type 'yes' to continue: ").strip().lower() != "yes":
            print("Cancelled. Nothing was deleted.")
            return

    if not arguments.no_backup:
        print("Backup saved to " + store.backup())

    removed = store.truncate(tickets=tickets, snapshots=snapshots, accounts=accounts)
    print("Deleted " + ", ".join(str(count) + " " + table for table, count in removed.items()) + ".")


def run_gui(arguments):
    """
    "sentinel gui": start the interface (a local web page) and open it in the
    browser. Monitoring is NOT started automatically unless --start is given,
    so the user chooses the mode (monitor only or automatic recovery) in the page.
    Runs until Ctrl+C.
    """
    from sentinel.interface import api

    watcher = Watcher(printer=safe_print)
    server = api.ApiServer(watcher, port=arguments.port)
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
    "sentinel try-image IMAGE": start the new image as a separate test copy, watch
    it for a while, and say whether it is safe to use. With --replace, the running
    container is replaced only if the test passes (the old one is kept).

    Exit code: 0 = the test passed, 1 = the image failed the test, 2 = the test
    could not be run (Docker not reachable, image missing, bad options).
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


def run_history(limit):
    history = store.load_history(limit)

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
    Check the Telegram setup and send a test message to every registered user.
    """
    if not notifier_module.is_configured():
        print("SENTINEL_TELEGRAM_TOKEN is not set.")
        print("  1. In Telegram, open @BotFather, send /newbot and follow the steps.")
        print("  2. export SENTINEL_TELEGRAM_TOKEN=\"<the token BotFather gives you>\"")
        print("  3. Allow your own number:   sentinel users add +91XXXXXXXXXX --name \"You\" --admin")
        print("  4. Start Sentinel (sentinel watch), open your bot in Telegram, press Start")
        print("     and share your phone number.")
        return

    username = bot.bot_username()
    if username == "":
        print("The token was refused by Telegram. Check SENTINEL_TELEGRAM_TOKEN.")
        return
    print("Bot: https://t.me/" + username)

    active = [user for user in users.list_users() if user["status"] == users.STATUS_ACTIVE]
    if len(active) == 0:
        print("No registered users yet. Add a number with 'sentinel users add', start 'sentinel watch',")
        print("then open the bot link above, press Start and share your phone number.")
        return

    text = notifier_module.format_message("info", "test message", [
        "Telegram alerts are working. Send /status to see what you receive.",
    ])
    for user in active:
        try:
            notifier_module.send_message(user["chat_id"], text)
            print("  sent to " + user["name"] + " (" + users.mask_phone(user["phone"]) + ")")
        except notifier_module.TelegramError as error:
            print("  FAILED for " + user["name"] + ": " + str(error))


def run_users(arguments):
    """
    sentinel users add / list / remove
    """
    if arguments.users_command == "add":
        phone = " ".join(arguments.phone)
        try:
            user, created = users.add_user(phone, arguments.name or "", admin=arguments.admin)
        except users.PhoneError as error:
            print(error)
            sys.exit(1)
        if not user["name"]:
            users.update(user["phone"], name=user["phone"])
        what = "Added" if created else "Updated"
        print(what + " " + user["phone"] + (" as admin" if arguments.admin else "") + ".")
        if user["status"] == users.STATUS_INVITED:
            username = bot.bot_username() if notifier_module.is_configured() else ""
            link = "https://t.me/" + username if username else "your Sentinel bot in Telegram"
            print("Next: they open " + link + ", press Start and share their phone number.")
        return

    if arguments.users_command == "remove":
        try:
            removed = users.remove_user(" ".join(arguments.phone))
        except users.PhoneError as error:
            print(error)
            sys.exit(1)
        print("Removed." if removed else "No user with that number.")
        return

    all_users = users.list_users()
    if len(all_users) == 0:
        print("No users yet. Add one:  sentinel users add +91XXXXXXXXXX --name \"Name\" [--admin]")
        return
    print("%-18s %-16s %-7s %-8s %s" % ("NAME", "PHONE", "ROLE", "STATUS", "ALERTS / CONTAINERS"))
    for user in all_users:
        alerts = "all" if len(user["alert_types"]) == len(users.ALERT_TYPES) else ",".join(user["alert_types"]) or "none"
        containers = "all" if user["containers"] is None else ",".join(user["containers"])
        print("%-18s %-16s %-7s %-8s %s / %s" % (user["name"][:18], user["phone"], user["role"],
                                                 user["status"], alerts, containers))


def main():
    # Settings from a ".env" file in the current folder (for example
    # WEBHOOK_URL). A setting already set in the terminal is never replaced.
    envfile.load_default_files(os.path.dirname(store.get_db_path()))
    # Settings saved in the interface (never override a real environment variable).
    config.apply()

    parser = argparse.ArgumentParser(
        prog="sentinel",
        description="Detects, diagnoses and recovers failing Docker containers.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("check", help="check all containers right now")
    watch_parser = commands.add_parser("watch", help="keep watching, recover containers and notify the owner")
    watch_parser.add_argument("--no-recover", action="store_true",
                              help="only diagnose and notify, never change containers")

    history_parser = commands.add_parser("history", help="show saved problems")
    history_parser.add_argument("-n", type=int, default=10, help="how many to show (default 10)")

    commands.add_parser("demo", help="see what Sentinel does, with a fake app (about 10 seconds)")
    commands.add_parser("notify-test", help="check the Telegram setup and send a test message")

    web_parser = commands.add_parser("web", help="sign-up page where people enter their email/Telegram for alerts")
    web_parser.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to let other devices open it")
    web_parser.add_argument("--port", type=int, default=8080)

    users_parser = commands.add_parser("users", help="manage who receives Telegram alerts")
    users_commands = users_parser.add_subparsers(dest="users_command", required=True)
    add_parser = users_commands.add_parser("add", help="allow a phone number to register for alerts")
    add_parser.add_argument("phone", nargs="+", help="with country code, e.g. +91 98765 43210")
    add_parser.add_argument("--name", help="the person's name")
    add_parser.add_argument("--admin", action="store_true", help="also receives admin messages")
    remove_parser = users_commands.add_parser("remove", help="remove a user")
    remove_parser.add_argument("phone", nargs="+")
    users_commands.add_parser("list", help="show all users")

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

    db_parser = commands.add_parser("db", help="check, clean up or back up the database")
    db_commands = db_parser.add_subparsers(dest="db_command", required=True)
    db_commands.add_parser("check", help="show the schema version, size and integrity")
    prune_parser = db_commands.add_parser("prune", help="delete old tickets and snapshots now")
    prune_parser.add_argument("--days", type=int, help="keep this many days (default: SENTINEL_RETENTION_DAYS or 30)")
    truncate_parser = db_commands.add_parser("truncate", help="delete data on purpose (asks first, saves a backup)")
    truncate_parser.add_argument("--tickets", action="store_true", help="clear saved problems")
    truncate_parser.add_argument("--snapshots", action="store_true", help="clear the run history used for 'what changed' and rollback")
    truncate_parser.add_argument("--all", action="store_true", help="clear tickets and snapshots (users are kept)")
    truncate_parser.add_argument("--everything", action="store_true", help="also clear users, subscribers and settings")
    truncate_parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    truncate_parser.add_argument("--no-backup", action="store_true", help="do not save a backup first")
    backup_parser = db_commands.add_parser("backup", help="copy the database (safe while 'watch' runs)")
    backup_parser.add_argument("file", nargs="?", help="where to save it (default: next to the database)")

    arguments = parser.parse_args()

    try:
        if arguments.command == "check":
            run_check()
        elif arguments.command == "notify-test":
            run_notify_test()
        elif arguments.command == "web":
            from sentinel.interface import web
            web.run_web(arguments.host, arguments.port)
        elif arguments.command == "users":
            run_users(arguments)
        elif arguments.command == "watch":
            run_watch(not arguments.no_recover)
        elif arguments.command == "db":
            run_db(arguments)
        elif arguments.command == "try-image":
            run_try_image(arguments)
        elif arguments.command == "gui":
            run_gui(arguments)
        elif arguments.command == "history":
            run_history(arguments.n)
        elif arguments.command == "demo":
            demo.run_demo(connect_to_docker())
    except KeyboardInterrupt:
        print()
        print("Stopped.")


if __name__ == "__main__":
    main()
