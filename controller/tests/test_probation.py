"""Probation: a recovery that does not last must be marked unstable."""
import sqlite3

from docksentinel.store import Store
from podfactory import make_deployment, make_pod, make_rs
from test_engine import FakeKube, make_engine


def oom_pod(rs="web-rs1", mem="64Mi"):
    return make_pod(rs=rs, waiting="CrashLoopBackOff", ready=False,
                    last="OOMKilled", last_exit=137, memory=mem)


def recovered_engine():
    """An engine that has just recovered 'web' once (incident #1)."""
    kube = FakeKube(make_deployment(name="web", revision=1, replicas=1, healthy=False),
                    [make_rs(f"web-rs{i}", i, "app") for i in range(1, 4)])
    eng, clock = make_engine(kube)
    out = eng.handle_pod(oom_pod())
    assert out.status == "recovered"
    return eng, clock, kube


def test_repeat_failure_in_probation_marks_previous_unstable_and_links():
    eng, clock, _ = recovered_engine()
    assert eng.store.good_revision("demo", "web") == 2   # recovery marked rev 2 good
    clock.t += 120                                        # past the cooldown, still in probation
    out = eng.handle_pod(oom_pod(rs="web-rs2", mem="128Mi"))
    first, second = eng.store.recent(2)[1], eng.store.recent(2)[0]
    assert first["status"] == "unstable"
    assert second["previous_incident_id"] == first["id"]
    assert "UNSTABLE" in out.detail


def test_unstable_revision_is_not_kept_as_last_good():
    eng, clock, _ = recovered_engine()
    clock.t += 120
    eng.handle_pod(oom_pod(rs="web-rs2", mem="128Mi"))
    assert eng.store.good_revision("demo", "web") != 2
    assert eng.store.is_revoked("demo", "web", 2)


def test_revoked_revision_is_not_relearned_when_pods_look_healthy():
    store = Store(":memory:")
    store.revoke_good("demo", "web", 1)
    kube = FakeKube(make_deployment(revision=1, healthy=True), [])
    eng, clock = make_engine(kube, store)
    eng.refresh_good_revisions("demo")
    clock.t += 31
    eng.refresh_good_revisions("demo")
    assert store.good_revision("demo", "web") is None


def test_failure_after_probation_is_a_new_unlinked_incident():
    eng, clock, _ = recovered_engine()
    # Pretend the first recovery finished 11 minutes ago (probation is 10).
    eng.store.db.execute("UPDATE incidents SET finished_at='2000-01-01T00:00:00+00:00'")
    clock.t += 120
    eng.handle_pod(oom_pod(rs="web-rs2", mem="128Mi"))
    first, second = eng.store.recent(2)[1], eng.store.recent(2)[0]
    assert first["status"] == "recovered"
    assert second["previous_incident_id"] is None


def test_unstable_recoveries_still_count_toward_the_retry_limit():
    eng, clock, _ = recovered_engine()
    clock.t += 120
    eng.handle_pod(oom_pod(rs="web-rs2", mem="128Mi"))
    assert eng.store.actions_since("demo", "web", 60) == 2


def test_old_database_file_is_upgraded(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE incidents (id INTEGER PRIMARY KEY AUTOINCREMENT, detected_at TEXT,"
               " namespace TEXT, deployment TEXT, pod TEXT, container TEXT, signal TEXT,"
               " rule TEXT, cause TEXT, action TEXT, status TEXT, detail TEXT,"
               " recovery_seconds REAL)")
    db.commit(); db.close()
    store = Store(path)   # must not crash, must add the new columns
    cols = {r["name"] for r in store.db.execute("PRAGMA table_info(incidents)")}
    assert {"previous_incident_id", "finished_at", "marked_revision"} <= cols
