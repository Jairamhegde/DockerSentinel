import json
import os
from datetime import datetime, timedelta
from unittest.mock import Mock

import docker
import pytest

from sentinel import hosts
from sentinel.monitoring import tracker
from sentinel.recovery import versions
from sentinel.storage import store


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setenv("SENTINEL_DB", str(tmp_path / "versions.db"))
    monkeypatch.delenv("SENTINEL_KEEP_VERSIONS", raising=False)
    return store


def save_good(app_key, container_id, image_id, when, *, image="app:1", cmd="sh app.sh", host_id="local"):
    data = {
        "image.id": image_id,
        "image.name": image,
        "command": cmd,
        "entrypoint": "",
    }
    conn = store.connect()
    conn.execute(
        "INSERT INTO snapshots (app_key, container_id, taken_at, status, data, host_id) VALUES (?, ?, ?, 'good', ?, ?)",
        (app_key, container_id, when, json.dumps(data), host_id),
    )
    conn.commit()
    conn.close()


def make_container(name="web", cid="a" * 64, image_id="sha256:" + "3" * 64, image="app:3", labels=None):
    container = Mock()
    container.id = cid
    container.name = name
    container.attrs = {
        "Id": cid,
        "Name": "/" + name,
        "Image": image_id,
        "Config": {
            "Image": image, "Cmd": ["sh", "app.sh"], "Entrypoint": None,
            "User": "", "WorkingDir": "/app", "Env": [], "Labels": labels or {},
        },
        "HostConfig": {
            "Memory": 0, "NanoCpus": 0, "RestartPolicy": {"Name": "no"},
            "PortBindings": {}, "NetworkMode": "bridge",
        },
        "Mounts": [],
        "NetworkSettings": {"Networks": {"bridge": {}}},
        "State": {"Status": "running", "StartedAt": "2027-01-02T10:00:00Z"},
    }
    return container


def test_keep_good_versions_env(temp_db, monkeypatch):
    assert store.keep_good_versions() == 5
    monkeypatch.setenv("SENTINEL_KEEP_VERSIONS", "3")
    assert store.keep_good_versions() == 3
    monkeypatch.setenv("SENTINEL_KEEP_VERSIONS", "0")
    assert store.keep_good_versions() == 1
    monkeypatch.setenv("SENTINEL_KEEP_VERSIONS", "invalid")
    assert store.keep_good_versions() == 5


def test_list_good_snapshots_dedups_and_isolates_hosts(temp_db):
    img1 = "sha256:" + "1" * 64
    img2 = "sha256:" + "2" * 64
    save_good("name:web", "c1", img1, "2027-01-01T10:00:00", image="app:v1", cmd="sh v1.sh")
    save_good("name:web", "c2", img1, "2027-01-01T12:00:00", image="app:v1", cmd="sh v1.sh")
    save_good("name:web", "c3", img2, "2027-01-02T10:00:00", image="app:v2", cmd="sh v2.sh")
    save_good("name:web", "r1", img1, "2027-01-02T11:00:00", image="remote:v1", host_id="remote-1")

    local_versions = store.list_good_snapshots("name:web", host_id="local")
    assert [v["image_id"] for v in local_versions] == [img2, img1]
    assert local_versions[1]["runs"] == 2
    assert local_versions[1]["first_seen"] == "2027-01-01T10:00:00"
    assert local_versions[1]["taken_at"] == "2027-01-01T12:00:00"

    remote_versions = store.list_good_snapshots("name:web", host_id="remote-1")
    assert len(remote_versions) == 1
    assert remote_versions[0]["image"] == "remote:v1"


def test_prune_keeps_latest_n_distinct_good_images(temp_db, monkeypatch):
    monkeypatch.setenv("SENTINEL_KEEP_VERSIONS", "2")
    now = datetime(2027, 2, 1)
    old = now - timedelta(days=90)
    save_good("name:web", "c1", "sha256:" + "1" * 64, (old - timedelta(days=3)).isoformat(timespec="seconds"))
    save_good("name:web", "c2", "sha256:" + "2" * 64, (old - timedelta(days=2)).isoformat(timespec="seconds"))
    save_good("name:web", "c3", "sha256:" + "3" * 64, (old - timedelta(days=1)).isoformat(timespec="seconds"))
    save_good("name:web", "c3-dup", "sha256:" + "3" * 64, old.isoformat(timespec="seconds"))

    removed = store.prune(30, now=now)
    assert removed["snapshots"] == 2
    left = [v["image_id"] for v in store.list_good_snapshots("name:web")]
    assert left == ["sha256:" + "3" * 64, "sha256:" + "2" * 64]


def test_keep_good_image_tags_distinct_and_rotates(temp_db, monkeypatch):
    monkeypatch.setenv("SENTINEL_KEEP_VERSIONS", "2")
    client = Mock()
    img1 = "sha256:" + "1" * 64
    img2 = "sha256:" + "2" * 64
    img3 = "sha256:" + "3" * 64
    save_good("name:web", "c1", img1, "2027-01-01T10:00:00")
    save_good("name:web", "c2", img2, "2027-01-01T11:00:00")
    save_good("name:web", "c3", img3, "2027-01-01T12:00:00")

    tracker.keep_good_image(client, "name:web", img3, host_id="local")
    client.images.get.assert_called_once_with(img3)
    client.images.get.return_value.tag.assert_called_once_with(
        "sentinel-good", tracker.good_image_tag("name:web", img3)
    )
    client.images.remove.assert_called_once_with(
        "sentinel-good:" + tracker.good_image_tag("name:web", img1), force=False
    )
    assert len(tracker.good_image_tag("name:" + "x" * 200, img1)) <= 128


def test_list_versions_marks_availability_and_current(temp_db):
    img1 = "sha256:" + "1" * 64
    img2 = "sha256:" + "2" * 64
    img3 = "sha256:" + "3" * 64
    save_good("name:web", "c1", img1, "2027-01-01T10:00:00", image="app:v1")
    save_good("name:web", "c2", img2, "2027-01-01T11:00:00", image="app:v2")
    save_good("name:web", "c3", img3, "2027-01-01T12:00:00", image="app:v3")

    client = Mock()
    client.containers.get.return_value = make_container(image_id=img3)

    def get_image(ref):
        if ref == img1:
            raise docker.errors.ImageNotFound("missing")
        return Mock(attrs={"Config": {}})

    client.api.history.return_value = []
    client.api.inspect_image.return_value = {"RootFS": {"Layers": []}, "Config": {"Env": []}}
    client.images.get.side_effect = get_image
    result = versions.list_versions(client, "web")
    by_id = {item["image_id"]: item for item in result["versions"]}
    assert by_id[img3]["current"] is True and by_id[img3]["available"] is True
    assert by_id[img2]["current"] is False and by_id[img2]["available"] is True
    assert by_id[img1]["current"] is False and by_id[img1]["available"] is False


def test_rollback_safety_guards(temp_db, monkeypatch):
    img1 = "sha256:" + "1" * 64
    img3 = "sha256:" + "3" * 64
    untrusted = "sha256:" + "9" * 64
    save_good("name:web", "c1", img1, "2027-01-01T10:00:00")
    save_good("name:web", "c3", img3, "2027-01-01T12:00:00")

    client = Mock()
    client.info.return_value = {"ID": "engine-a"}
    client.containers.get.return_value = make_container(image_id=img3)

    assert versions.rollback_to_version(client, "local", "web", untrusted)[1] == 400
    assert versions.rollback_to_version(client, "local", "web", img3)[1] == 409
    assert versions.rollback_to_version(client, "remote-1", "web", img1)[1] == 503
    assert versions.rollback_to_version(client, "remote-1", "web", img1,
                                        expected_engine="wrong", docker_host="unix:///s")[1] == 409
    assert versions.rollback_to_version(client, "local", "web", img1,
                                        expected_container_id="b" * 64)[1] == 409

    # Compose containers are refused
    client.containers.get.return_value = make_container(
        image_id=img3,
        labels={"com.docker.compose.project": "demo", "com.docker.compose.service": "web"},
    )
    assert versions.rollback_to_version(client, "local", "web", img1)[1] == 409

    # Test-copy failure aborts without calling replace_container
    client.containers.get.return_value = make_container(image_id=img3)
    client.images.get.side_effect = lambda ref: Mock(attrs={"Config": {}})
    replace = Mock()
    monkeypatch.setattr(versions.preflight, "replace_container", replace)
    monkeypatch.setattr(versions.preflight, "run_candidate",
                        lambda *a, **kw: {"passed": False, "error": False, "reason": "exited 1"})
    ok, status, msg = versions.rollback_to_version(client, "local", "web", img1, test_first=True, sleep=lambda s: None)
    assert not ok and status == 409 and "Nothing was changed" in msg
    replace.assert_not_called()
    assert store.load_actions(1)[0]["result"] == "failed"


def test_rollback_success_and_remote_tunnel(temp_db, monkeypatch):
    img1 = "sha256:" + "1" * 64
    img3 = "sha256:" + "3" * 64
    save_good("name:web", "c1", img1, "2027-01-01T10:00:00", host_id="rem")
    save_good("name:web", "c3", img3, "2027-01-01T12:00:00", host_id="rem")

    client = Mock()
    client.info.return_value = {"ID": "engine-r"}
    container = make_container(image_id=img3)
    client.containers.get.return_value = container
    client.images.get.return_value = Mock(attrs={"Config": {}})
    replace = Mock(return_value=(True, "replaced web"))
    monkeypatch.setattr(versions.preflight, "replace_container", replace)
    monkeypatch.setattr(versions.preflight, "run_candidate",
                        lambda *a, **kw: {"passed": True, "error": False, "reason": "ok"})

    ok, status, msg = versions.rollback_to_version(
        client, "rem", "web", img1,
        expected_engine="engine-r", expected_container_id=container.id,
        test_first=True, docker_host="unix:///tmp/r.sock", sleep=lambda s: None,
    )
    assert ok and status == 200
    assert replace.call_args.kwargs == {"docker_host": "unix:///tmp/r.sock"}
    assert store.load_actions(1, host_id="rem")[0]["result"] == "recovered"
    assert not store.load_actions(1, host_id="local")


def test_api_version_routes_enforce_policy(temp_db, monkeypatch):
    from contextlib import nullcontext
    from sentinel import remote
    from sentinel.interface.api import ApiError, ApiServer
    from sentinel.recovery import automation

    conn = store.connect()
    conn.execute("INSERT INTO hosts (id, name, address, username, port) VALUES ('h1', 'demo1', '127.0.0.1', 'demo', 2201)")
    conn.commit()
    conn.close()

    client = Mock()
    client.info.return_value = {"ID": "eng1"}
    client.api.history.return_value = []
    client.api.inspect_image.return_value = {"RootFS": {"Layers": []}, "Config": {"Env": []}}
    client.containers.get.return_value = make_container()
    monkeypatch.setattr(remote, "tunnel", lambda machine, stop: nullcontext("unix:///fake"))
    monkeypatch.setattr(remote.docker, "DockerClient", Mock(return_value=client))
    monkeypatch.setattr(automation, "ansible_available", lambda: True)

    server = ApiServer(Mock())
    status, data = server.dispatch("GET", "/api/containers/web/versions", {"host": ["h1"]}, {})
    assert status == 200 and data["engine"] == "eng1" and data["can_rollback"] is True

    with pytest.raises(ApiError) as err:
        server.dispatch("POST", "/api/containers/web/rollback", {}, {"image_id": "sha256:" + "1" * 64})
    assert err.value.status == 400

    server.allow_remote_recovery = False
    with pytest.raises(ApiError) as err:
        server.dispatch("POST", "/api/containers/web/rollback", {}, {
            "machine": "h1", "name": "demo1", "engine": "eng1",
            "image_id": "sha256:" + "1" * 64, "confirm": True,
        })
    assert err.value.status == 403

    server.allow_remote_recovery = True
    session = Mock(automatic=False)
    session.worker.is_alive.return_value = True
    session.stop.is_set.return_value = False
    server.sessions["h1"] = session
    with pytest.raises(ApiError) as err:
        server.dispatch("POST", "/api/containers/web/rollback", {}, {
            "machine": "h1", "name": "demo1", "engine": "eng1",
            "image_id": "sha256:" + "1" * 64, "confirm": True,
        })
    assert err.value.status == 409
