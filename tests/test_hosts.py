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
        for migration in store.MIGRATIONS[:-2]:
            for statement in migration:
                db.execute(statement)
        db.execute(f"PRAGMA user_version = {len(store.MIGRATIONS) - 2}")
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
    client.info.return_value = {"ID": "demo-engine"}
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

    def monitor(client, machine, show, stop, on_ready):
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


def test_reconnect_only_after_stream_opens_and_capture_crash(host, monkeypatch):
    from contextlib import nullcontext
    from requests.exceptions import ChunkedEncodingError
    from sentinel import remote

    host("add", "lab", "server", "--user", "dev")
    machine = dict(name="lab", id=hosts.resolve("lab"))
    stop = Mock()
    stop.is_set.return_value = False
    delays = []

    def wait(seconds):
        delays.append(seconds)
        if len(delays) >= 4:
            stop.is_set.return_value = True

    stop.wait.side_effect = wait
    client = Mock()
    client.info.return_value = {"ID": "demo-engine"}
    client.containers.list.return_value = []

    def crash():
        yield {"Action": "die", "Actor": {"ID": "xyz", "Attributes": {
            "name": "demo", "image": "app", "exitCode": "1"}}, "timeNano": 123}
        raise ChunkedEncodingError("stream disconnected")

    client.events.side_effect = [OSError(), OSError(), crash(), OSError()]
    monkeypatch.setattr(remote, "tunnel", lambda host, stop: nullcontext("unix:///fake"))
    monkeypatch.setattr(remote.docker, "DockerClient", Mock(return_value=client))
    monkeypatch.setattr(remote.collector, "get_evidence", lambda client, cid: None)
    monkeypatch.setattr(remote.collector, "close_when_stopped", Mock())
    show = Mock()
    remote.watch(machine, show, stop)
    assert delays == [30, 60, 30, 60]
    assert client.close.call_count == 4
    show.assert_called_once()
    events = hosts.store.load_events(host_id=machine["id"])
    assert [row["level"] for row in reversed(events)] == ["warning", "info", "ticket", "warning"]
    assert not hosts.store.load_history(10)


def test_two_engine_demo_routes_same_name_to_distinct_histories(host, monkeypatch):
    from threading import Event
    from demos import two_engines
    from sentinel import remote

    machines = []
    clients = []
    for name in ("office", "lab"):
        host("add", name, name, "--user", "dev")
        machine = dict(name=name, id=hosts.resolve(name))
        machines.append(machine)
        client = Mock()
        client.info.return_value = {"ID": name}
        client.containers.list.return_value = []
        clients.append(client)

    monkeypatch.setattr(remote.collector, "get_evidence", lambda client, cid: None)

    def run(image, args, name, **kwargs):
        index = int(args[-1][-1]) - 1
        client = clients[index]
        client.events.return_value = iter([{"Action": "die", "Actor": {"ID": "same", "Attributes": {
            "name": name, "image": image, "exitCode": str(index + 1)}}, "timeNano": 456}])
        with pytest.raises(OSError, match="stream ended"):
            remote.monitor(client, machines[index], Mock(), Event())

    for client in clients:
        client.containers.run.side_effect = run
    watcher = Mock()
    watcher.poll.return_value = None
    two_engines.verify(machines, clients, "alpine:3.21", watcher)


def test_two_engine_demo_refuses_aliases_before_start(host, monkeypatch):
    from contextlib import nullcontext
    from demos import two_engines

    for name in ("office", "lab"):
        host("add", name, name, "--user", "dev")
    client = Mock()
    client.info.return_value = {"ID": "same"}
    monkeypatch.setattr(two_engines.sys, "argv", ["two_engines", "office", "lab"])
    monkeypatch.setattr(two_engines, "tunnel", lambda machine, stop: nullcontext("unix:///fake"))
    monkeypatch.setattr(two_engines.docker, "DockerClient", Mock(return_value=client))
    with pytest.raises(SystemExit, match="distinct Docker Engines"):
        two_engines.main()
    client.containers.run.assert_not_called()


def test_machine_dashboard(host, monkeypatch):
    from contextlib import nullcontext
    from sentinel import remote
    from sentinel.interface.api import ApiServer, ApiError

    host("add", "office", "server", "--user", "dev")
    machine = hosts.resolve("office")
    query = {"host": [machine]}
    watcher = Mock()
    server = ApiServer(watcher)
    listing = server.dispatch("GET", "/api/hosts", {}, {})[1]["hosts"]
    assert listing == [{"id": "local", "name": "This computer"}, {"id": machine, "name": "office"}]

    client = Mock()
    client.api.containers.return_value = [{"Names": ["/web"], "Id": "abc", "State": "running"}]
    monkeypatch.setattr(remote, "tunnel", lambda machine, stop: nullcontext("unix:///fake"))
    monkeypatch.setattr(remote.docker, "DockerClient", Mock(return_value=client))
    data = server.get_containers(query, {})[1]
    assert data["docker_ok"] and data["containers"][0]["name"] == "web"
    client.close.assert_called_once()
    client.api.containers.side_effect = OSError()
    assert server.get_containers(query, {})[1]["containers"] == []
    watcher.list_containers.assert_not_called()

    evidence = dict(id="web", name="web", image="app", exit_code=1, oom_killed=False,
                    error="", finished_at="today", logs="")
    ticket, _ = hosts.store.save_diagnosis("crash", evidence, [], host_id=machine)
    assert server.get_tickets({}, {})[1]["tickets"] == []
    assert server.get_tickets(query, {})[1]["tickets"][0]["id"] == ticket
    assert server.get_ticket(query, {}, str(ticket))[1]["ticket"]["host_id"] == machine
    with pytest.raises(ApiError):
        server.get_ticket({}, {}, str(ticket))
    with pytest.raises(ApiError):
        server.dispatch("POST", f"/api/tickets/{ticket}/health-fix", query, {})
    with pytest.raises(ApiError):
        server.get_containers({"host": ["unknown"]}, {})


@pytest.fixture
def stopped_machine(host, monkeypatch):
    from contextlib import nullcontext
    from sentinel import remote
    from sentinel.interface.api import ApiServer

    host("add", "lab", "server", "--user", "dev")
    target = dict(machine=hosts.resolve("lab"), name="lab", engine="engine-b", id="a" * 64, container="web")
    client = Mock()
    client.info.return_value = {"ID": target["engine"]}
    container = client.containers.get.return_value
    container.id = target["id"]
    container.name = target["container"]
    container.attrs = {"State": {"Status": "exited", "FinishedAt": "today", "ExitCode": 1}}
    client.api.containers.return_value = [{"Names": ["/web"], "Id": container.id, "State": "exited"}]
    monkeypatch.setattr(remote, "tunnel", lambda machine, stop: nullcontext("unix:///fake"))
    monkeypatch.setattr(remote.docker, "DockerClient", Mock(return_value=client))
    monkeypatch.setattr("sentinel.recovery.remote.time.sleep", lambda seconds: None)
    return ApiServer(Mock()), target, client, container


def test_manual_restart_verifies_target_and_result(stopped_machine):
    server, target, client, container = stopped_machine
    query = {"host": [target["machine"]]}
    listing = server.get_containers(query, {})[1]
    assert listing["containers"][0]["id"] == container.id
    assert listing["containers"][0]["restartable"]

    def start():
        container.attrs["State"]["Status"] = "running"

    container.start.side_effect = start
    result = server.dispatch("POST", "/api/remote/restart", {}, target)
    assert result[0] == 200
    container.start.assert_called_once()
    assert container.reload.call_count == 5
    assert hosts.store.load_actions(host_id=target["machine"])[0]["result"] == "recovered"
    assert not hosts.store.load_actions()


@pytest.mark.parametrize("change", [{"machine": "local"}, {"machine": "missing"}, {"engine": "other"},
                                    {"id": "web"}, {"container": "other"}, {"name": "other"}])
def test_reject_wrong_remote_target(stopped_machine, change):
    from sentinel.interface.api import ApiError
    server, target, client, container = stopped_machine
    with pytest.raises(ApiError):
        server.dispatch("POST", "/api/remote/restart", {}, {**target, **change})
    container.start.assert_not_called()
    server.watcher.list_containers.assert_not_called()


@pytest.mark.parametrize("status", ["running", "paused", "restarting", "dead"])
def test_no_restart_if_state_changed(stopped_machine, status):
    from sentinel.interface.api import ApiError
    server, target, client, container = stopped_machine
    container.attrs["State"]["Status"] = status
    with pytest.raises(ApiError):
        server.dispatch("POST", "/api/remote/restart", {}, target)
    container.start.assert_not_called()


def test_immediate_failure_logged(stopped_machine):
    from sentinel.interface.api import ApiError
    server, target, client, container = stopped_machine
    with pytest.raises(ApiError, match="exit 1"):
        server.dispatch("POST", "/api/remote/restart", {}, target)
    assert hosts.store.load_actions(host_id=target["machine"])[0]["result"] == "failed"


def test_automatic_restart_is_opt_in_and_limited(stopped_machine):
    from sentinel.remote import Session
    server, target, client, container = stopped_machine
    machine = dict(id=target["machine"], name=target["name"])
    evidence = dict(id=container.id, name=container.name, finished_at="today")
    Session(machine, "engine-b", False).recover(client, evidence)
    container.start.assert_not_called()
    session = Session(machine, "engine-b", True)
    session.recover(client, evidence)
    session.recover(client, evidence)
    container.start.assert_called_once()
    assert "Automatic" in hosts.store.load_actions(host_id=machine["id"])[0]["detail"]


def test_docker_policy_and_stale_crashes_are_skipped(stopped_machine):
    from sentinel.remote import Session
    server, target, client, container = stopped_machine
    machine = dict(id=target["machine"], name=target["name"])
    container.attrs["HostConfig"] = {"RestartPolicy": {"Name": "always"}}
    Session(machine, "engine-b", True).recover(client, dict(id=container.id, name="web", finished_at="today"))
    container.attrs["HostConfig"] = {}
    Session(machine, "engine-b", True).recover(client, dict(id=container.id, name="web", finished_at="yesterday"))
    container.start.assert_not_called()


def test_no_recover_and_monitor_only_block_mutation(stopped_machine):
    from sentinel.interface.api import ApiError
    server, target, client, container = stopped_machine
    server.allow_remote_recovery = False
    for operation in ("automatic", "restart"):
        with pytest.raises(ApiError) as error:
            server.dispatch("POST", "/api/remote/" + operation, {}, target)
        assert error.value.status == 403

    server.allow_remote_recovery = True
    session = Mock(automatic=False)
    session.worker.is_alive.return_value = True
    session.stop.is_set.return_value = False
    server.sessions[target["machine"]] = session
    with pytest.raises(ApiError, match="monitor-only"):
        server.dispatch("POST", "/api/remote/restart", {}, target)
    with pytest.raises(ApiError, match="Stop"):
        server.dispatch("POST", "/api/remote/automatic", {}, target)
    server.dispatch("POST", "/api/remote/stop", {}, target)
    session.stop.set.assert_called_once()
    container.start.assert_not_called()


def test_distinct_engine_recovery_preserves_control(host, monkeypatch):
    from contextlib import nullcontext
    from demos import recovery
    from sentinel import remote

    machines = []
    clients = []
    for name in ("first", "second"):
        host("add", name, name, "--user", "dev")
        machines.append(dict(name=name, id=hosts.resolve(name)))
        client = Mock()
        client.info.return_value = {"ID": name}
        item = client.containers.create.return_value
        item.id = "c" * 64
        item.attrs = {"Id": item.id, "State": {"Status": "exited"}}
        item.status = "exited"
        item.wait.return_value = {"StatusCode": 1}
        client.containers.get.return_value = item
        clients.append(client)

    def create(image, command, name, **kwargs):
        target.name = name
        return target

    def start():
        if target.start.call_count == 2:
            target.attrs["State"]["Status"] = "running"
            target.status = "running"

    target = clients[1].containers.create.return_value
    clients[1].containers.create.side_effect = create
    target.start.side_effect = start
    monkeypatch.setattr(remote, "tunnel", lambda machine, stop: nullcontext(machine["name"]))
    monkeypatch.setattr(remote.docker, "DockerClient", lambda base_url, timeout: clients[["first", "second"].index(base_url)])
    monkeypatch.setattr("sentinel.recovery.remote.time.sleep", lambda seconds: None)
    recovery.verify(machines, clients, ["first", "second"], "alpine:3.21")
    clients[0].containers.get.assert_not_called()
    for client in clients:
        client.containers.create.return_value.remove.assert_called_once()


def test_remote_scan_records_failed_start_without_mutation(host, monkeypatch):
    from threading import Event
    from sentinel import remote

    host("add", "office", "server", "--user", "dev")
    machine = dict(name="office", id=hosts.resolve("office"))
    client = Mock()
    client.info.return_value = {"ID": "lab"}
    candidate = Mock(id="abc")
    client.containers.list.side_effect = [[], [candidate]]
    stop = Event()
    received = Event()
    evidence = dict(id="abc", name="web", image="app", exit_code=128, oom_killed=False,
                    error="port unavailable", restart_count=0, health="", status="created",
                    finished_at="today", logs="", app_key="web", snapshot={})
    monkeypatch.setattr(remote.collector, "get_evidence", lambda client, cid: evidence)
    monkeypatch.setattr(remote.collector, "SCAN_INTERVAL", 0.01)

    def listen(*args, on_ready):
        on_ready()
        assert received.wait(3)
        stop.set()

    monkeypatch.setattr(remote.collector, "watch_events", listen)
    remote.monitor(client, machine, lambda *args: received.set(), stop)
    assert hosts.store.load_history(1, host_id=machine["id"])[0]["trigger"] == "failed to start"
    assert not hosts.store.load_history(1)
    client.images.get.assert_not_called()
    client.containers.get.assert_not_called()


def test_remote_event_log_is_scoped(host):
    from sentinel.interface.api import ApiServer

    host("add", "office", "server", "--user", "dev")
    machine = hosts.resolve("office")
    hosts.store.save_event("warning", "ssh", "office offline", host_id=machine)
    server = ApiServer(Mock())
    assert not server.get_events({}, {})[1]["events"]
    data = server.dispatch("GET", "/api/events", {"host": [machine]}, {})[1]
    assert [item["message"] for item in data["events"]] == ["office offline"]


def test_corrections_and_image_suggestions_are_host_scoped(host):
    store = hosts.store
    host("add", "office", "server", "--user", "dev")
    remote_id = hosts.resolve("office")
    old = {"command": ["shh"], "entrypoint": None}
    new = {"command": ["sh"], "entrypoint": None}
    store.save_correction("web", "app:1", old, new, "local fix", host_id="local")
    store.save_correction("web", "app:2", old, new, "remote fix", host_id=remote_id)
    store.save_image_suggestion("web", "alpin:3", [{"image": "alpine:3"}], "local img", host_id="local")
    store.save_image_suggestion("web", "ngin:1", [{"image": "nginx:1"}], "remote img", host_id=remote_id)
    store.update_correction("web", host_id=remote_id, applied=1)
    store.update_image_suggestion("web", host_id=remote_id, status="applied", chosen="nginx:1")

    assert [row["reason"] for row in store.load_corrections(host_id="local")] == ["local fix"]
    assert not store.load_corrections(host_id="local")[0]["applied"]
    assert [row["reason"] for row in store.load_corrections(host_id=remote_id)] == ["remote fix"]
    assert store.load_corrections(host_id=remote_id)[0]["applied"]
    assert store.load_image_suggestions(host_id="local")[0]["status"] == "pending"
    assert store.load_image_suggestions(host_id=remote_id)[0]["chosen"] == "nginx:1"


def test_ansible_playbook_targets_tunnel_socket(monkeypatch):
    from sentinel.recovery import automation

    captured = {}

    def fake_run(command, capture_output, text, timeout, env):
        captured["env"] = env
        return Mock(returncode=0, stdout="ok", stderr="")

    monkeypatch.setenv("DOCKER_TLS_VERIFY", "1")
    monkeypatch.setenv("DOCKER_CERT_PATH", "/wrong")
    monkeypatch.setenv("DOCKER_CONTEXT", "desktop-linux")
    monkeypatch.setattr(automation, "ansible_available", lambda: True)
    monkeypatch.setattr(automation.subprocess, "run", fake_run)

    ok, _ = automation.run_playbook("restart", {"container_name": "web", "container_image": "sha256:abc"},
                                    docker_host="unix:///tmp/sentinel-test/docker.sock")
    assert ok
    assert captured["env"]["DOCKER_HOST"] == "unix:///tmp/sentinel-test/docker.sock"
    for key in ("DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH", "DOCKER_CONTEXT"):
        assert key not in captured["env"]


def test_remote_recovery_manager_uses_tunnel_and_engine_guard(host, monkeypatch):
    from sentinel.recovery import automation, engine

    host("add", "demo1", "127.0.0.1", "--user", "demo", "--port", "2201")
    host_id = hosts.resolve("demo1")
    notifier = Mock()
    printed = []
    manager = engine.RecoveryManager(
        notifier, printed.append, enabled=True,
        host_id=host_id, host_name="demo1", expected_engine="engine-remote",
    )
    client = Mock()
    client.info.return_value = {"ID": "engine-remote"}
    container = client.containers.get.return_value
    container.attrs = {
        "Name": "/payment-api",
        "Image": "sha256:img",
        "Config": {"Image": "demo-app:1.0", "Cmd": ["sh"], "Entrypoint": None},
        "HostConfig": {"Memory": 0, "RestartPolicy": {"Name": "no"}},
        "State": {"Status": "exited", "Running": False, "ExitCode": 1, "OOMKilled": False},
    }
    manager.set_endpoint("unix:///tmp/sentinel-demo/docker.sock", client)
    evidence = dict(
        id="a" * 64, name="payment-api", image="demo-app:1.0", exit_code=1, oom_killed=False,
        error="", restart_count=0, health="", status="exited", finished_at="now",
        logs="db:5432 connect: connection refused", app_key="name:payment-api", snapshot=None, version="v1",
    )
    playbook = Mock(return_value=(True, "changed=1"))
    monkeypatch.setattr(automation, "run_playbook", playbook)
    monkeypatch.setattr(engine.tracker, "change_analysis", lambda ev, host_id="local": ([], None))
    monkeypatch.setattr(engine.tracker, "version_match", lambda ev, host_id="local": None)

    manager.handle("crashed", evidence, [{"cause": "refused", "fix": "retry"}])
    playbook.assert_called_once()
    assert playbook.call_args.kwargs == {"docker_host": "unix:///tmp/sentinel-demo/docker.sock"}
    assert hosts.store.load_actions(host_id=host_id)[0]["result"] == "ok"
    assert not hosts.store.load_actions(host_id="local")
    assert notifier.notify.call_args.args[1].startswith("[demo1] ")

    # Engine mismatch must refuse before any mutation.
    client.info.return_value = {"ID": "wrong-engine"}
    playbook.reset_mock()
    manager.handle("crashed", {**evidence, "finished_at": "later"}, [])
    playbook.assert_not_called()
    assert hosts.store.load_actions(host_id=host_id)[0]["result"] == "gave_up"


def test_remote_monitor_forwards_all_triggers_to_recovery_manager(host, monkeypatch):
    from threading import Event
    from sentinel import remote

    host("add", "lab", "server", "--user", "dev")
    machine = dict(name="lab", id=hosts.resolve("lab"))
    client = Mock()
    client.info.return_value = {"ID": "engine-lab"}
    client.containers.list.return_value = []
    stop = Event()
    recovery = Mock(enabled=True, expected_engine="engine-lab")

    def listen(cli, on_problem, on_start, on_exit, stop_event, on_ready):
        on_ready()
        on_problem("unhealthy", dict(id="u1", name="api", image="img", exit_code=0, oom_killed=False,
                                     error="", restart_count=0, health="unhealthy", status="running",
                                     finished_at="t1", logs="", app_key="api", snapshot={}))
        on_problem("failed to start", dict(id="f1", name="bad", image="img", exit_code=127, oom_killed=False,
                                           error="exec: shh", restart_count=0, health="", status="created",
                                           finished_at="t2", logs="", app_key="bad", snapshot={}))
        stop_event.set()

    monkeypatch.setattr(remote.collector, "watch_events", listen)
    monkeypatch.setattr(remote.memory, "watch_memory", lambda on_leak, stop_event, client=None: stop_event.wait(1))
    remote.monitor(client, machine, Mock(), stop, endpoint="unix:///tmp/lab.sock", recovery=recovery)
    assert [call.args[0] for call in recovery.on_failure.call_args_list] == ["unhealthy", "failed to start"]
    recovery.set_endpoint.assert_any_call("unix:///tmp/lab.sock", client)
    recovery.set_endpoint.assert_any_call(None, None)


def test_remote_automatic_requires_ansible(stopped_machine, monkeypatch):
    from sentinel.interface.api import ApiError
    from sentinel.recovery import automation

    server, target, client, container = stopped_machine
    monkeypatch.setattr(automation, "ansible_available", lambda: False)
    listing = server.get_containers({"host": [target["machine"]]}, {})[1]
    assert listing["ansible"] is False
    with pytest.raises(ApiError, match="Ansible"):
        server.dispatch("POST", "/api/remote/automatic", {}, target)
