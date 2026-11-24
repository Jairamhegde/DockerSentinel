"""`docksentinel init <repo>`: analyze a repo and generate its deployment files."""
from __future__ import annotations

import argparse
import sys

from .analyzer import UnsupportedRepo, analyze
from .generator import WouldOverwrite, render_all, write_files


def describe(p: dict) -> str:
    lines = [
        f"  stack      : {p['stack']} {p['version']} ({p['package_manager']})",
        f"  start      : {p['start_command']}" + (f"   build: {p['build_command']}" if p['build_command'] else ""),
        f"  port       : {p['port']}  (from {p['port_source']})",
        f"  env vars   : {', '.join(p['env_vars']) or '-'}",
        f"  databases  : {', '.join(p['databases']) or '-'}",
    ]
    lines += [f"  note       : {n}" for n in p["notes"]]
    if p["databases"]:
        lines.append("  note       : the app needs a database; DockSentinel does not create one.")
    return "\n".join(lines)


def run(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="docksentinel init", description=__doc__)
    ap.add_argument("repo", help="path to the repository")
    ap.add_argument("--image", help="image name without tag (default: the app name; "
                                    "use ghcr.io/<you>/<app> for CI)")
    ap.add_argument("--dry-run", action="store_true", help="show the profile, write nothing")
    args = ap.parse_args(argv)
    try:
        profile = analyze(args.repo)
        print("Analyzed repository:\n" + describe(profile))
        if args.dry_run:
            return 0
        written = write_files(args.repo, render_all(profile, args.image))
    except UnsupportedRepo as e:
        print(f"Cannot continue: {e}", file=sys.stderr)
        return 2
    except WouldOverwrite as e:
        print("Refusing to overwrite existing files (nothing was written):\n  "
              + "\n  ".join(e.files), file=sys.stderr)
        return 3
    print("\nCreated:\n  " + "\n  ".join(written))
    print(f"\nNext: docker build -t {args.image or profile['k8s_name']}:0.1.0 {args.repo}"
          f"  &&  kubectl apply -f {args.repo}/k8s/")
    return 0


if __name__ == "__main__":
    sys.exit(run())
