"""Step 1 of `init`: look at a repository and describe it as a plain dict (the "profile").

Only simple, explainable rules here (file names, package.json, regexes): no guessing by AI.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

SKIP_DIRS = {"node_modules", ".git", "dist", "build", "__pycache__", ".venv", "venv", "k8s"}
SOURCE_EXT = {".js", ".mjs", ".cjs", ".ts", ".py"}
SUPPORTED_NODE_MAJORS = (22, 24)   # Node 20 and older are end-of-life

# Dependency name -> what the app needs next to it
DB_HINTS = {"pg": "postgres", "postgres": "postgres", "psycopg2": "postgres",
            "psycopg2-binary": "postgres", "asyncpg": "postgres", "sqlalchemy": "sql",
            "mysql2": "mysql", "mongoose": "mongodb", "mongodb": "mongodb", "pymongo": "mongodb",
            "redis": "redis", "ioredis": "redis"}


class UnsupportedRepo(Exception):
    """The repo is not a single-service Node.js or Python app we know how to handle."""


def _source_files(repo: Path, limit: int = 200):
    n = 0
    for path in sorted(repo.rglob("*")):
        if any(part in SKIP_DIRS for part in path.relative_to(repo).parts):
            continue
        if path.is_file() and path.suffix in SOURCE_EXT:
            yield path
            n += 1
            if n >= limit:
                return


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _find_port(repo: Path) -> tuple[int, str]:
    """Return (port, how we found it)."""
    patterns = [
        r"process\.env\.PORT\s*(?:\|\||\?\?)\s*['\"]?(\d{2,5})",   # PORT || 3000
        r"\.listen\(\s*(\d{2,5})",                                  # listen(3000)
        r"\bPORT\s*=\s*(\d{2,5})",                                  # const PORT = 3000
        r"port\s*=\s*(\d{2,5})",                                    # python: port=8000
        r"environ(?:\.get)?\(\s*['\"]PORT['\"]\s*,\s*['\"]?(\d{2,5})",
        r"--port[ =](\d{2,5})",
    ]
    for f in _source_files(repo):
        text = _read(f)
        for pat in patterns:
            m = re.search(pat, text)
            if m:
                return int(m.group(1)), f"{f.relative_to(repo)}"
    return 3000, "default (no port found in the code)"


def _find_env_vars(repo: Path) -> list[str]:
    names: set[str] = set()
    for f in _source_files(repo):
        text = _read(f)
        names.update(re.findall(r"process\.env\.([A-Z][A-Z0-9_]*)", text))
        names.update(re.findall(r"os\.environ(?:\.get)?[\[(]\s*['\"]([A-Z][A-Z0-9_]*)", text))
        names.update(re.findall(r"os\.getenv\(\s*['\"]([A-Z][A-Z0-9_]*)", text))
    example = repo / ".env.example"
    if example.exists():
        for line in _read(example).splitlines():
            m = re.match(r"\s*([A-Z][A-Z0-9_]*)\s*=", line)
            if m:
                names.add(m.group(1))
    return sorted(names - {"NODE_ENV", "PORT", "PATH", "HOME"})


def _k8s_name(raw: str) -> str:
    """Kubernetes names: lowercase letters, digits and '-', max 63 chars."""
    name = re.sub(r"[^a-z0-9-]+", "-", raw.split("/")[-1].lower()).strip("-")
    return (name or "app")[:50]


def _analyze_node(repo: Path) -> dict:
    pkg = json.loads(_read(repo / "package.json"))
    scripts = pkg.get("scripts") or {}
    notes: list[str] = []

    wanted = re.search(r"\d+", str((pkg.get("engines") or {}).get("node", "")))
    major = int(wanted.group()) if wanted else 22
    if major not in SUPPORTED_NODE_MAJORS:
        notes.append(f"package.json asks for Node {major}, which is end-of-life; using Node 22 LTS.")
        major = 22

    if "start" in scripts:
        start = "npm start"
    elif pkg.get("main"):
        start = f"node {pkg['main']}"
    elif (repo / "index.js").exists():
        start = "node index.js"
    else:
        raise UnsupportedRepo("No start script, 'main' or index.js: cannot tell how to run the app.")

    if (repo / "yarn.lock").exists():
        manager, lock = "yarn", "yarn.lock"
    elif (repo / "package-lock.json").exists():
        manager, lock = "npm", "package-lock.json"
    else:
        manager, lock = "npm", None
        notes.append("No lockfile found: builds are not reproducible. Commit package-lock.json.")

    deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
    return {"stack": "node", "version": str(major), "package_manager": manager, "lockfile": lock,
            "start_command": start, "build_command": "npm run build" if "build" in scripts else None,
            "name": pkg.get("name") or repo.resolve().name, "deps": sorted(deps), "notes": notes}


def _analyze_python(repo: Path) -> dict:
    notes: list[str] = []
    req = repo / "requirements.txt"
    reqs = [re.split(r"[<>=!~\[; ]", ln.strip(), maxsplit=1)[0].lower()
            for ln in _read(req).splitlines() if ln.strip() and not ln.startswith("#")]
    if not req.exists():
        notes.append("No requirements.txt found: the image will install nothing.")

    entry = next((f for f in ("main.py", "app.py", "server.py", "run.py") if (repo / f).exists()), None)
    if "fastapi" in reqs and entry:
        start = f"uvicorn {entry[:-3]}:app --host 0.0.0.0 --port 8000"
        if "uvicorn" not in reqs:
            notes.append("fastapi without uvicorn in requirements.txt: add uvicorn.")
    elif "flask" in reqs and entry:
        start = "flask --app {} run --host 0.0.0.0 --port 8000".format(entry[:-3])
    elif entry:
        start = f"python {entry}"
    else:
        raise UnsupportedRepo("No main.py/app.py/server.py/run.py: cannot tell how to run the app.")
    return {"stack": "python", "version": "3.12", "package_manager": "pip",
            "lockfile": "requirements.txt" if req.exists() else None,
            "start_command": start, "build_command": None,
            "name": repo.resolve().name, "deps": sorted(reqs), "notes": notes}


def analyze(repo: str | Path) -> dict:
    """Return the profile of a repo: stack, version, commands, port, env vars, databases."""
    repo = Path(repo)
    if not repo.is_dir():
        raise UnsupportedRepo(f"{repo} is not a directory.")
    if (repo / "package.json").exists():
        profile = _analyze_node(repo)
    elif (repo / "requirements.txt").exists() or (repo / "pyproject.toml").exists() \
            or any(repo.glob("*.py")):
        profile = _analyze_python(repo)
    else:
        raise UnsupportedRepo("Found neither package.json nor Python files. "
                              "Supported: single-service Node.js and Python apps.")

    port, port_source = _find_port(repo)
    if profile["stack"] == "python" and port_source.startswith("default"):
        port = 8000
    if profile["stack"] == "python" and "--port 8000" in profile["start_command"]:
        port = 8000
    profile.update(
        port=port, port_source=port_source,
        k8s_name=_k8s_name(profile["name"]),
        env_vars=_find_env_vars(repo),
        databases=sorted({DB_HINTS[d] for d in profile["deps"] if d in DB_HINTS}),
    )
    return profile
