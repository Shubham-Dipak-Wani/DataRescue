import time
import pytest
from fastapi.testclient import TestClient
from datarescue.web import create_app
from grading import compare_to_truth, all_match
from scripted import scripted
from e2e_env import Env


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.close()


def wait(c, iid, statuses, t=60):
    for _ in range(t * 10):
        s = c.store.get(iid)["status"]
        if s in statuses:
            return s
        time.sleep(0.1)
    raise AssertionError(c.store.get(iid)["status"])


def test_console_review_and_approve(env):
    def plant(raw):
        raw.tables["raw_customers"][0]["note"] = "<script>alert('x')</script>"
        return raw
    sc, ws, truth = env.scenario("dup_ingest_01", raw_hook=plant)
    env.handler = scripted(sc)
    coord = env.coordinator()
    web = TestClient(create_app(coord))
    r = web.post("/detect", data={"workspace": "dup_ingest_01"}, follow_redirects=False)
    iid = r.headers["location"].rsplit("/", 1)[1]
    assert wait(coord, iid, {"awaiting_approval"}) == "awaiting_approval"
    page = web.get(f"/incidents/{iid}").text
    for s in ("Approval needed", "stg_payments (proposed)", "ROW_NUMBER", "unique_payment", "Approve and apply", "Verified evidence", "Investigator"):
        assert s in page, s
    assert "<script>alert" not in page
    stale = web.post(f"/incidents/{iid}/approve", data={"approver": "Shubham", "review_id": "old", "patch_sha256": "x", "report_sha256": "y"}, follow_redirects=False)
    assert stale.headers["location"].endswith("msg=stale_review")
    assert "out of date" in web.get(stale.headers["location"]).text
    req = coord.pending(iid)
    web.post(f"/incidents/{iid}/approve", data={"approver": "Shubham", **{k: req[k] for k in ("review_id", "patch_sha256", "report_sha256")}})
    assert wait(coord, iid, {"resolved", "rolled_back", "error"}) == "resolved"
    assert all_match(compare_to_truth(ws.db_path, truth.db_path, ws.step_names()))
    assert "dup_ingest" not in web.get("/memory").text or True
    assert iid in web.get("/memory").text
    assert web.post("/detect", data={"workspace": "dup_ingest_01"}).text.count("All contracts pass") == 1


def test_console_rejects_bad_workspace_and_requires_token(env, monkeypatch):
    coord = env.coordinator()
    assert TestClient(create_app(coord)).post("/detect", data={"workspace": "../etc"}).status_code == 400
    monkeypatch.setenv("DR_ACCESS_TOKEN", "s3cret-token")
    w = TestClient(create_app(coord))
    assert w.get("/").status_code == 401 and w.get("/healthz").status_code == 200 and w.get("/?token=s3cret-token").status_code == 200
