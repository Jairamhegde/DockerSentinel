"""Remote machine registration and read-only connection checks."""

import ipaddress
import re
import sqlite3
import subprocess
import uuid
from contextlib import closing

from sentinel.storage import store


def register(commands):
    parser = commands.add_parser("host", help="manage remote Docker machines")
    actions = parser.add_subparsers(dest="operation", required=True)
    actions.add_parser("list")
    add = actions.add_parser("add", help="register an SSH destination")
    add.add_argument("name")
    add.add_argument("address")
    add.add_argument("--user", required=True)
    add.add_argument("--port", type=int, default=22)
    for action in ("remove", "test"):
        actions.add_parser(action).add_argument("name")


def normalize_address(address):
    try:
        return str(ipaddress.ip_address(address))
    except ValueError:
        labels = address.rstrip(".").split(".")
        if len(address) > 253 or any(
            not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
            for label in labels
        ):
            raise ValueError("Enter a hostname or IP address.")
        return address.rstrip(".").lower()


def check(host):
    command = [
        "ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
        "-o", "ConnectTimeout=8", "-o", "ClearAllForwardings=yes",
        "-p", str(host["port"]), "-l", host["username"], host["address"],
        "python3 --version >/dev/null 2>&1 || exit 41; "
        "docker --host unix:///var/run/docker.sock info >/dev/null 2>&1 || exit 42",
    ]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=20)
    except subprocess.TimeoutExpired:
        raise ValueError("Connection check timed out.")
    except OSError:
        raise ValueError("Could not start the local SSH client.")
    if result.returncode == 41:
        raise ValueError("SSH connected. Check that python3 is installed.")
    if result.returncode == 42:
        raise ValueError("SSH connected. Check Docker, its socket and user permissions.")
    if result.returncode:
        raise ValueError("SSH failed. Check the address, known_hosts entry and SSH key.")


def resolve(name):
    if name.lower() == "local":
        return "local"
    with closing(store.connect()) as db:
        row = db.execute("SELECT id FROM hosts WHERE name = ?", (name,)).fetchone()
    if row is None:
        raise SystemExit("Unknown machine.")
    return row["id"]


def run(args):
    try:
        with closing(store.connect()) as db, db:
            if args.operation == "list":
                for host in db.execute("SELECT * FROM hosts ORDER BY name"):
                    print(f"{host['name']}  {host['username']}@{host['address']}  port {host['port']}")
                return
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}", args.name):
                raise ValueError("Use a short machine name starting with a letter or digit.")
            if args.operation == "add":
                if args.name.lower() == "local":
                    raise ValueError("The name local is reserved for the local watcher.")
                if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.-]*", args.user):
                    raise ValueError("Invalid SSH username.")
                if not 1 <= args.port <= 65535:
                    raise ValueError("Port must be between 1 and 65535.")
                db.execute("INSERT INTO hosts (id, name, address, username, port) VALUES (?, ?, ?, ?, ?)",
                           (str(uuid.uuid4()), args.name, normalize_address(args.address), args.user, args.port))
                print(f"Registered {args.name}. Run sentinel host test {args.name} to check connectivity.")
                return
            host = db.execute("SELECT * FROM hosts WHERE name = ?", (args.name,)).fetchone()
            if host is None:
                raise ValueError("Unknown machine.")
            if args.operation == "remove":
                db.execute("DELETE FROM hosts WHERE id = ?", (host["id"],))
                print(f"Removed {args.name}.")
                return
        check(host)
        print(f"{args.name}: SSH, Python 3 and Docker are available.")
    except sqlite3.IntegrityError:
        raise SystemExit("Machine name or address and port already registered.")
    except (ValueError, sqlite3.Error) as error:
        raise SystemExit(str(error))
