"""Fork: HTTP-level checks for /api/selfimprove (guards, research, proposals, queue)."""

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
from src.selfimprove import activity, feedback, instructions, proposals
from src.selfimprove.models import ensure_tables

SKILL = "resources/fork_skills/dev/sv-lint/SKILL.md"


@pytest.fixture
def env(monkeypatch):
    import routes.selfimprove_routes as R

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    ensure_tables(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    activity.set_session_factory(factory)
    monkeypatch.setattr(proposals, "_store", proposals.ProposalStore(factory))
    monkeypatch.setattr(instructions, "_store", instructions.InstructionStore(factory))
    monkeypatch.setattr(feedback, "_store", feedback.FeedbackStore(factory))
    monkeypatch.setattr(R, "ensure_tables", lambda *a, **k: None)
    admin = {"ok": True}

    def fake_require_admin(request):
        if not admin["ok"]:
            from fastapi import HTTPException
            raise HTTPException(403, "Admin only")

    monkeypatch.setattr(R, "require_admin", fake_require_admin)
    calls = []

    async def fake_research(**kwargs):
        calls.append(kwargs)
        proposals._store.create(title="From research", plan="1. x", files=[SKILL],
                                kind="skill", source="research")
        return {"status": "created", "message": "1 new"}

    monkeypatch.setattr(R, "run_research", fake_research)
    monkeypatch.setattr(R, "_research_task", None)
    app = FastAPI()
    app.include_router(R.setup_selfimprove_routes())
    with TestClient(app) as client:
        yield client, admin, calls
    from core.database import SessionLocal
    activity.set_session_factory(SessionLocal)


def test_agent_loopback_is_refused_even_for_admin(env):
    client, _, _ = env
    r = client.get("/api/selfimprove/proposals", headers={INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN})
    assert r.status_code == 403 and "agent tools" in r.json()["detail"]
    r = client.post("/api/selfimprove/research/run", headers={INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN})
    assert r.status_code == 403


def test_non_admin_refused(env):
    client, admin, _ = env
    admin["ok"] = False
    for method, path in [("get", "/api/selfimprove/queue"), ("post", "/api/selfimprove/research/run"),
                         ("post", "/api/selfimprove/queue/pause")]:
        assert getattr(client, method)(path).status_code in (403, 422)


def test_research_run_with_focus(env):
    client, _, calls = env
    r = client.post("/api/selfimprove/research/run", json={"focus": "FPGA tools"})
    assert r.json()["status"] in ("started", "running")
    for _ in range(50):
        if calls:
            break
        time.sleep(0.02)
    assert calls == [{"focus": "FPGA tools"}]
    for _ in range(50):
        data = client.get("/api/selfimprove/proposals").json()
        if not data["research_running"]:
            break
        time.sleep(0.02)
    assert [p["title"] for p in data["proposals"]] == ["From research"]
    assert client.post("/api/selfimprove/research/run", json={"focus": "x" * 301}).status_code == 422


def test_proposal_lifecycle_over_http(env):
    client, _, _ = env
    r = client.post("/api/selfimprove/proposals", json={
        "title": "Lint skill", "plan": "1. write", "files": [SKILL], "kind": "skill", "effort": "S"})
    assert r.status_code == 200
    pid = r.json()["id"]
    bad = client.post("/api/selfimprove/proposals", json={
        "title": "x", "plan": "y", "files": ["core/auth.py"], "kind": "core"})
    assert bad.status_code == 400 and "protected" in bad.json()["detail"]
    assert client.get("/api/selfimprove/proposals/nope").status_code == 404
    assert client.post(f"/api/selfimprove/proposals/{pid}/approve").status_code == 200
    again = client.post(f"/api/selfimprove/proposals/{pid}/approve")
    assert again.status_code == 409
    q = client.get("/api/selfimprove/queue").json()
    assert [i["id"] for i in q["items"]] == [pid] and q["paused"] is False
    assert client.post("/api/selfimprove/queue/pause", json={"paused": True}).status_code == 200
    assert client.get("/api/selfimprove/queue").json()["paused"] is True
    r = client.patch(f"/api/selfimprove/proposals/{pid}", json={"plan": "1. changed"})
    assert r.json()["status"] == "pending"          # editing un-approves
    assert client.get("/api/selfimprove/queue").json()["items"] == []


def test_queue_run_route(env, monkeypatch):
    client, _, _ = env
    import src.selfimprove.runner as runner
    import routes.selfimprove_routes as R

    seen = []

    async def fake_run_queue(**kwargs):
        seen.append(kwargs)
        return {"status": "empty", "ran": []}

    monkeypatch.setattr(runner, "run_queue", fake_run_queue)
    monkeypatch.setattr(R, "_queue_task", None)
    assert client.post("/api/selfimprove/queue/run", json={"max_items": 0}).status_code == 422
    r = client.post("/api/selfimprove/queue/run", json={"max_items": 1})
    assert r.json()["status"] in ("started", "running")
    for _ in range(50):
        if seen:
            break
        time.sleep(0.02)
    assert seen == [{"max_items": 1}]
    assert client.get("/api/selfimprove/queue").json()["runner_busy"] in (True, False)

    monkeypatch.setattr(R, "_queue_task", None)
    client.post("/api/selfimprove/queue/pause", json={"paused": True})
    assert client.post("/api/selfimprove/queue/run").status_code == 409


def test_startup_recovers_interrupted_items(monkeypatch):
    import routes.selfimprove_routes as R
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    ensure_tables(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    activity.set_session_factory(factory)
    store = proposals.ProposalStore(factory)
    p = store.create(title="t", plan="1", files=[SKILL], kind="skill")
    store.approve(p["id"])
    store.mark(p["id"], "running")
    monkeypatch.setattr(proposals, "_store", store)
    monkeypatch.setattr(R, "ensure_tables", lambda *a, **k: None)
    try:
        R.setup_selfimprove_routes()
        assert store.get(p["id"])["status"] == "failed"
        assert store.get(p["id"])["result"]["reason"] == "interrupted by a restart"
    finally:
        from core.database import SessionLocal
        activity.set_session_factory(SessionLocal)


def test_bg_model_settings_routes(env, monkeypatch):
    client, admin, _ = env
    monkeypatch.delenv("ODYSSEUS_BG_ENDPOINT", raising=False)
    monkeypatch.delenv("ODYSSEUS_BG_MODEL", raising=False)
    assert client.get("/api/selfimprove/settings").json()["bg_model"]["source"] == "default"
    r = client.put("/api/selfimprove/settings/bg-model", json={"endpoint_url": "http://pc2:11434/v1", "model": ""})
    assert r.status_code == 400
    r = client.put("/api/selfimprove/settings/bg-model",
                   json={"endpoint_url": "http://pc2:11434/v1", "model": "qwen2.5:7b"})
    assert r.json()["bg_model"] == {"endpoint_url": "http://pc2:11434/v1", "model": "qwen2.5:7b",
                                    "source": "settings"}
    from src.selfimprove import bgmodel

    async def fake_test(url=None, model=None, **kw):
        return {"ok": True, "reply": "OK", "seconds": 0.1, "endpoint_url": url, "model": model}

    monkeypatch.setattr(bgmodel, "test_connection", fake_test)
    r = client.post("/api/selfimprove/settings/bg-model/test",
                    json={"endpoint_url": "http://pc2:11434/v1", "model": "x"})
    assert r.json()["ok"] and r.json()["model"] == "x"

    r = client.put("/api/selfimprove/settings/bg-model/jobs/implement",
                   json={"endpoint_url": "http://localhost:11434/v1", "model": "coder:14b"})
    assert r.status_code == 200 and r.json()["config"]["source"] == "job"
    s = client.get("/api/selfimprove/settings").json()
    assert s["jobs"]["implement"]["model"] == "coder:14b"
    assert s["jobs"]["research"]["source"] == "settings"
    assert client.put("/api/selfimprove/settings/bg-model/jobs/chat",
                      json={"endpoint_url": "http://x/v1", "model": "m"}).status_code == 400
    admin["ok"] = False
    assert client.put("/api/selfimprove/settings/bg-model", json={}).status_code == 403
    assert client.put("/api/selfimprove/settings/bg-model/jobs/evals", json={}).status_code == 403


def test_research_options_route(env):
    client, admin, _ = env
    assert client.get("/api/selfimprove/settings").json()["research"] == {"fetch_pages": False}
    r = client.put("/api/selfimprove/settings/research", json={"fetch_pages": True})
    assert r.status_code == 200 and r.json()["research"]["fetch_pages"] is True
    assert client.get("/api/selfimprove/settings").json()["research"]["fetch_pages"] is True
    admin["ok"] = False
    assert client.put("/api/selfimprove/settings/research", json={"fetch_pages": False}).status_code == 403


def test_queue_reports_sandbox(env, monkeypatch):
    client, _, _ = env
    from src.selfimprove import sandbox
    sandbox._status_cache.clear()
    monkeypatch.delenv("ODYSSEUS_SELFIMPROVE_SANDBOX", raising=False)
    assert client.get("/api/selfimprove/queue").json()["sandbox"]["backend"] == "none"
    monkeypatch.setenv("ODYSSEUS_SELFIMPROVE_SANDBOX", "podman")
    box = client.get("/api/selfimprove/queue").json()["sandbox"]
    assert box["backend"] == "invalid" and not box["ready"] and "must be one of" in box["problem"]
    sandbox._status_cache.clear()


def test_eval_editor_routes(env, monkeypatch, tmp_path):
    client, admin, _ = env
    from src.selfimprove import evals as E
    monkeypatch.setattr(E, "USER_EVALS_DIR", str(tmp_path / "evals"))
    cases = client.get("/api/selfimprove/evals/editor").json()["cases"]
    assert cases and all(c["source"] == "bundled" for c in cases)
    first = cases[0]["id"]
    r = client.put("/api/selfimprove/evals/editor/my-case",
                   json={"prompt": "Q?", "checks": [{"type": "contains", "value": "x"}]})
    assert r.status_code == 200 and r.json()["case"]["id"] == "my-case"
    assert client.put("/api/selfimprove/evals/editor/bad id", json={"prompt": "Q", "rubric": "r"}).status_code == 400
    assert client.put("/api/selfimprove/evals/editor/x", json={"prompt": "Q"}).status_code == 400
    assert client.post(f"/api/selfimprove/evals/editor/{first}/enabled", json={"enabled": False}).status_code == 200
    ids = [c["id"] for c in client.get("/api/selfimprove/evals/cases").json()["cases"]]
    assert "my-case" in ids and first not in ids
    assert client.post("/api/selfimprove/evals/editor/my-case/enabled", json={"enabled": False}).status_code == 404
    assert client.delete("/api/selfimprove/evals/editor/my-case").status_code == 200
    assert client.delete("/api/selfimprove/evals/editor/my-case").status_code == 404
    admin["ok"] = False
    assert client.put("/api/selfimprove/evals/editor/z", json={"prompt": "Q", "rubric": "r"}).status_code == 403


def test_activity_digest(env, monkeypatch):
    client, _, _ = env
    from src.selfimprove import activity, integration
    monkeypatch.setattr(integration, "status", lambda cfg=None: {"available": True, "commits": [{}, {}]})
    start = client.get("/api/selfimprove/activity/digest").json()["latest_id"]
    activity.log("proposal.created", "New research proposal: A")
    activity.log("proposal.created", "New manual proposal: B")       # yours: not "drafted"
    activity.log("queue.item_done", "Merged into selfimprove/integration: A")
    activity.log("queue.item_failed", "Failed (tests gate failed): C")
    activity.log("queue.gate.git_safety", "git-safety: FAILED ...")
    d = client.get(f"/api/selfimprove/activity/digest?since_id={start}").json()
    assert d["counts"] == {"drafted": 1, "merged": 1, "failed": 1, "promoted": 0, "rewrite_candidates": 0}
    assert d["events"] == 5 and d["latest_id"] > start and d["ready_to_merge"] == 2
    assert [a["kind"] for a in d["attention"]] == ["queue.gate.git_safety", "queue.item_failed"]
    assert client.get(f"/api/selfimprove/activity/digest?since_id={d['latest_id']}").json()["events"] == 0


def test_research_run_deep_uses_deep_dive(env, monkeypatch):
    import routes.selfimprove_routes as R
    client, _, calls = env
    deep_calls = []

    async def fake_deep(**kwargs):
        deep_calls.append(kwargs)
        return {"status": "nothing_new"}

    monkeypatch.setattr(R, "run_deep_dive", fake_deep)
    r = client.post("/api/selfimprove/research/run", json={"focus": "FPGA", "deep": True})
    assert r.json()["status"] in ("started", "running")
    for _ in range(50):
        if deep_calls:
            break
        time.sleep(0.02)
    assert deep_calls == [{"focus": "FPGA"}] and calls == []
