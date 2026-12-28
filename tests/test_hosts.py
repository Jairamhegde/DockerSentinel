import argparse
from unittest.mock import Mock

import pytest

from sentinel import hosts


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setenv("SENTINEL_DB", str(tmp_path / "hosts.db"))

    def invoke(*args):
        parser = argparse.ArgumentParser()
        hosts.register(parser.add_subparsers())
        hosts.run(parser.parse_args(["host", *args]))

    return invoke


def test_registry(host, capsys):
    host("add", "office", "Office.example", "--user", "dev")
    host("list")
    assert "dev@office.example" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="already registered"):
        host("add", "other", "office.example", "--user", "dev")
    host("remove", "office")
    with pytest.raises(SystemExit, match="Unknown"):
        host("test", "office")


@pytest.mark.parametrize("address", ["-ProxyCommand", "user:password@example", "host;id"])
def test_invalid_destination(host, address):
    with pytest.raises(SystemExit):
        host("add", "office", address, "--user", "dev")


@pytest.mark.parametrize("code, message", [(0, ""), (41, "python3"), (42, "Docker"), (255, "SSH failed")])
def test_connection(host, monkeypatch, code, message):
    host("add", "office", "server", "--user", "dev", "--port", "2222")
    ssh = Mock(return_value=Mock(returncode=code))
    monkeypatch.setattr(hosts.subprocess, "run", ssh)
    if code:
        with pytest.raises(SystemExit, match=message):
            host("test", "office")
    else:
        host("test", "office")
    command = ssh.call_args.args[0]
    assert "StrictHostKeyChecking=yes" in command
    assert command[-5:-1] == ["2222", "-l", "dev", "server"]


def test_host_history_isolation(host):
    store = hosts.store
    host("add", "office", "server", "--user", "dev")
    remote = hosts.resolve("office")
    evidence = dict(id="same", name="web", image="app", exit_code=1, oom_killed=False,
                    error="", restart_count=0, health="", status="exited", finished_at="today", logs="")
    for machine in ("local", remote):
        assert store.save_diagnosis("crash", evidence, [], host_id=machine)[1]
        assert not store.save_diagnosis("crash", evidence, [], host_id=machine)[1]
        store.save_action("web", "restart", "ok", host_id=machine)
        store.save_event("info", "watch", "started", host_id=machine)
        store.save_snapshot("web", "same", {}, host_id=machine)
    store.mark_snapshot("same", "good", host_id=remote)
    assert store.last_good_snapshot("web") is None
    assert store.last_good_snapshot("web", host_id=remote)
    assert len(store.list_candidates()) == 1
    host("remove", "office")
    host("add", "office", "server", "--user", "dev")
    for read in (store.load_history, store.load_actions, store.load_events):
        assert [row["host_id"] for row in read(10)] == ["local"]
        assert [row["host_id"] for row in read(10, host_id=remote)] == [remote]
        assert not read(10, host_id=hosts.resolve("office"))


def test_upgrade_local_history(host):
    import sqlite3
    from contextlib import closing

    store = hosts.store
    with closing(sqlite3.connect(store.get_db_path())) as db:
        for migration in store.MIGRATIONS[:-1]:
            for statement in migration:
                db.execute(statement)
        db.execute(f"PRAGMA user_version = {len(store.MIGRATIONS) - 1}")
        db.execute("INSERT INTO diagnoses VALUES (12,'today','id','web','app','crash',1,0,'','now','[]','')")
        db.execute("INSERT INTO snapshots VALUES (1,'web','id','today','good','{}')")
        db.commit()
    assert store.load_history(1)[0]["id"] == 12
    assert store.get_ticket(12)["host_id"] == "local"
    assert store.last_good_snapshot("web")["data"] == {}


def test_remote_crash_goes_only_to_registered_machine(host, monkeypatch):
    from threading import Event
    from sentinel import remote

    host("add", "office", "server", "--user", "dev")
    machine = dict(name="office", id=hosts.resolve("office"))
    client = Mock()
    client.containers.list.return_value = []
    stop = Event()

    def events(**kwargs):
        yield {"Action": "die", "Actor": {"ID": "abc", "Attributes": {"exitCode": "1"}}}
        stop.set()

    client.events.side_effect = events
    evidence = dict(id="abc", name="web", image="app", exit_code=1, oom_killed=False,
                    error="", restart_count=0, health="", status="exited", finished_at="today", logs="", app_key="web", snapshot={})
    monkeypatch.setattr(remote.collector, "get_evidence", lambda client, cid: evidence)
    show = Mock()
    remote.monitor(client, machine, show, stop)
    show.assert_called_once()
    assert not hosts.store.load_history(10)
    assert hosts.store.load_history(10, host_id=machine["id"])[0]["container_name"] == "web"
    assert not hosts.store.load_events()


def test_parallel_watch_isolates_outage(host, monkeypatch):
    from contextlib import contextmanager
    from threading import Event
    from sentinel import remote

    for name in ("office", "lab"):
        host("add", name, name, "--user", "dev")
    offline = Event()
    observed = []
    save = hosts.store.save_event

    def log(*args, **kwargs):
        save(*args, **kwargs)
        offline.set()

    @contextmanager
    def connect(machine, stop):
        if machine["name"] == "lab":
            raise OSError("offline")
        yield "unix:///fake"

    def monitor(client, machine, show, stop):
        if offline.wait(2):
            observed.append(machine["name"])
        stop.set()

    monkeypatch.setattr(remote.store, "save_event", log)
    monkeypatch.setattr(remote, "tunnel", connect)
    monkeypatch.setattr(remote.docker, "DockerClient", Mock())
    monkeypatch.setattr(remote, "monitor", monitor)
    remote.watch_many(["office", "lab", "office"], Mock())
    assert observed == ["office"]
    assert len(hosts.store.load_events(host_id=hosts.resolve("lab"))) == 1
    assert not hosts.store.load_events(host_id=hosts.resolve("office"))


def test_removed_container_logs_unavailable():
    from sentinel.diagnosis.rules import check_general_exit

    finding, = check_general_exit(dict(name="demo", status="removed", exit_code=1, logs=""))
    assert "removed" in finding["cause"]
    assert not finding["command"]


@pytest.mark.parametrize("logs", ["", "Demo failure"])
def test_auto_removed_container_still_visible_at_inspection(logs):
    from sentinel.diagnosis.rules import check_general_exit

    finding, = check_general_exit(dict(name="demo", status="exited", auto_remove=True,
                                       exit_code=1, logs=logs))
    assert not finding["command"]
    assert "without --rm" in finding["fix"]
    assert (logs or "could not capture") in finding["cause"]
