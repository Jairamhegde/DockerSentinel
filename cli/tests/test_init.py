import shutil
from pathlib import Path

import pytest
import yaml

from docksentinel_init.analyzer import UnsupportedRepo, analyze
from docksentinel_init.generator import WouldOverwrite, render_all, write_files
from docksentinel_init.main import run

SAMPLE = Path(__file__).parent.parent / "examples" / "sample-node-app"


@pytest.fixture
def repo(tmp_path):
    dest = tmp_path / "app"
    shutil.copytree(SAMPLE, dest)
    return dest


def test_analyzer_reads_the_node_profile(repo):
    p = analyze(repo)
    assert (p["stack"], p["version"], p["start_command"]) == ("node", "22", "npm start")
    assert p["port"] == 3000 and p["k8s_name"] == "hello-api"
    assert p["env_vars"] == ["DATABASE_URL", "GREETING"] and p["databases"] == ["postgres"]
    assert any("end-of-life" in n for n in p["notes"])    # engines said Node 20


def test_generated_files_are_valid_and_follow_best_practices(repo):
    files = render_all(analyze(repo), image="hello-api")
    dep = yaml.safe_load(files["k8s/deployment.yaml"])
    c = dep["spec"]["template"]["spec"]["containers"][0]
    assert dep["metadata"]["labels"]["docksentinel.io/enabled"] == "true"
    assert c["readinessProbe"] and c["resources"]["limits"]["memory"] and c["resources"]["requests"]
    assert not c["image"].endswith(":latest")
    assert yaml.safe_load(files["k8s/service.yaml"])["spec"]["ports"][0]["targetPort"] == 3000
    wf = yaml.safe_load(files[".github/workflows/build.yml"])
    assert "${{ github.sha }}" in files[".github/workflows/build.yml"] and "build" in wf["jobs"]
    docker = files["Dockerfile"]
    assert "FROM node:22-alpine" in docker and "USER node" in docker and ":latest" not in docker.split("FROM")[1].splitlines()[0]


def test_refuses_to_overwrite_and_writes_nothing(repo):
    (repo / "Dockerfile").write_text("mine")
    with pytest.raises(WouldOverwrite):
        write_files(repo, render_all(analyze(repo)))
    assert (repo / "Dockerfile").read_text() == "mine"
    assert not (repo / "k8s").exists()


def test_main_exit_codes(repo, tmp_path, capsys):
    assert run([str(repo)]) == 0 and (repo / "k8s" / "deployment.yaml").exists()
    assert run([str(repo)]) == 3            # second run: files exist
    empty = tmp_path / "empty"; empty.mkdir()
    assert run([str(empty)]) == 2


def test_python_app(tmp_path):
    (tmp_path / "requirements.txt").write_text("fastapi==0.110\nuvicorn\npsycopg2-binary\n")
    (tmp_path / "main.py").write_text("import os\nDB = os.environ['DATABASE_URL']\napp = None\n")
    p = analyze(tmp_path)
    assert p["stack"] == "python" and p["port"] == 8000 and "uvicorn main:app" in p["start_command"]
    assert p["databases"] == ["postgres"] and p["env_vars"] == ["DATABASE_URL"]
    assert 'CMD ["uvicorn", "main:app"' in render_all(p)["Dockerfile"]


def test_not_a_supported_repo(tmp_path):
    with pytest.raises(UnsupportedRepo):
        analyze(tmp_path)
