from fastapi.testclient import TestClient

from docksentinel.dashboard.app import create_app
from docksentinel.store import Store
from podfactory import make_deployment, make_pod, make_rs
from test_engine import FakeKube, make_engine


def seeded_db(tmp_path):
    db = tmp_path / "d.db"
    kube = FakeKube(make_deployment(name="web", revision=1, replicas=1, healthy=False),
                    [make_rs("web-rs1", 1, "app")])
    eng, _ = make_engine(kube, Store(db))
    eng.handle_pod(make_pod(rs="web-rs1", waiting="CrashLoopBackOff", ready=False,
                            last="OOMKilled", last_exit=137, memory="64Mi"))
    return db


def test_index_shows_incident_and_stats(tmp_path):
    c = TestClient(create_app(str(seeded_db(tmp_path))))
    r = c.get("/")
    assert r.status_code == 200
    assert "out_of_memory" in r.text and "recovered" in r.text and "100%" in r.text


def test_detail_page_and_logs_are_escaped(tmp_path):
    db = seeded_db(tmp_path)
    st = Store(db)
    st.db.execute("UPDATE incidents SET logs='<script>alert(1)</script>'"); st.db.commit()
    r = TestClient(create_app(str(db))).get("/incidents/1")
    assert r.status_code == 200 and "<script>alert(1)" not in r.text and "&lt;script&gt;" in r.text


def test_unknown_incident_is_404_and_empty_db_works(tmp_path):
    c = TestClient(create_app(str(tmp_path / "empty.db")))
    assert c.get("/incidents/99").status_code == 404
    assert c.get("/").status_code == 200
    assert c.get("/api/stats").json()["total"] == 0
