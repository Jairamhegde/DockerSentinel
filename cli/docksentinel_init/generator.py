"""Step 2 of `init`: fill Jinja2 templates from the profile. No AI: same input, same files."""
from __future__ import annotations

import json
import shlex
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

TEMPLATES = Path(__file__).parent / "templates"


class WouldOverwrite(Exception):
    def __init__(self, files: list[str]):
        self.files = files
        super().__init__("Refusing to overwrite: " + ", ".join(files))


def plan(profile: dict) -> dict[str, str]:
    """Map output path -> template name."""
    return {
        "Dockerfile": f"Dockerfile.{profile['stack']}.j2",
        ".dockerignore": "dockerignore.j2",
        "k8s/deployment.yaml": "deployment.yaml.j2",
        "k8s/service.yaml": "service.yaml.j2",
        ".github/workflows/build.yml": "build.yml.j2",
    }


def render_all(profile: dict, image: str | None = None) -> dict[str, str]:
    env = Environment(loader=FileSystemLoader(TEMPLATES), undefined=StrictUndefined,
                      keep_trailing_newline=True)
    ctx = {"p": profile, "image": image or profile["k8s_name"],
           "cmd_json": json.dumps(shlex.split(profile["start_command"]))}
    return {out: env.get_template(tpl).render(**ctx) for out, tpl in plan(profile).items()}


def write_files(repo: str | Path, files: dict[str, str]) -> list[str]:
    """Write everything or nothing: if any target exists, change no file at all."""
    repo = Path(repo)
    existing = [name for name in files if (repo / name).exists()]
    if existing:
        raise WouldOverwrite(existing)
    for name, text in files.items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return list(files)
