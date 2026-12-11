"""Fork milestone 7: background-worker model and host, separate from the chat model."""

import asyncio

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.selfimprove import activity, bgmodel, evals, proposals
from src.selfimprove.models import ensure_tables

URL = "http://192.168.1.50:11434/v1"


@pytest.fixture
def store(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    ensure_tables(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    activity.set_session_factory(factory)
    s = proposals.ProposalStore(factory)
    monkeypatch.setattr(proposals, "_store", s)
    monkeypatch.delenv("ODYSSEUS_BG_ENDPOINT", raising=False)
    monkeypatch.delenv("ODYSSEUS_BG_MODEL", raising=False)
    yield s
    from core.database import SessionLocal
    activity.set_session_factory(SessionLocal)


@pytest.mark.parametrize("url,model,msg", [
    (URL, "", "both"), ("", "qwen", "both"), ("ftp://x/v1", "m", r"http\(s\) URL"),
    ("http://user:pw@host:11434/v1", "m", "credentials"), ("not a url", "m", r"http\(s\) URL"),
])
def test_validate_rejects(url, model, msg):
    with pytest.raises(bgmodel.BgModelError, match=msg):
        bgmodel.validate(url, model)


def test_validate_normalizes():
    assert bgmodel.validate(f" {URL}/ ", " qwen2.5:7b ") == {"endpoint_url": URL, "model": "qwen2.5:7b"}
    assert bgmodel.validate("", "") == {"endpoint_url": "", "model": ""}


def test_no_default_model(store):
    assert bgmodel.get_config()["source"] == "default"
    assert bgmodel.overrides() == {} and evals._bg_overrides() == {}


def test_precedence_settings_over_env(store, monkeypatch):
    monkeypatch.setenv("ODYSSEUS_BG_ENDPOINT", "http://env-host:11434/v1")
    assert bgmodel.get_config() == {"endpoint_url": "", "model": "", "source": "default", "partial_env": True}
    monkeypatch.setenv("ODYSSEUS_BG_MODEL", "env-model")
    assert bgmodel.overrides() == {"override_url": "http://env-host:11434/v1", "override_model": "env-model"}

    cfg = bgmodel.set_config(URL, "qwen2.5:7b")
    assert cfg["source"] == "settings"
    assert evals._bg_overrides() == {"override_url": URL, "override_model": "qwen2.5:7b"}
    assert activity.recent(limit=1)[0]["kind"] == "settings.bg_model"

    assert bgmodel.set_config("", "")["source"] == "env"     # clearing falls back to env


def test_connection_uses_only_that_endpoint(store, monkeypatch):
    import src.llm_core as llm_core
    import src.task_endpoint as task_endpoint
    seen = {}

    def fake_candidates(**kw):
        return [(kw["override_url"], kw["override_model"], {"Authorization": "Bearer from-endpoint"}),
                ("http://fallback/v1", "chat", {})]

    async def fake_call(cands, messages, **kw):
        seen["cands"], seen["kw"] = cands, kw
        return " OK "

    monkeypatch.setattr(task_endpoint, "resolve_task_candidates", fake_candidates)
    monkeypatch.setattr(llm_core, "llm_call_async_with_fallback", fake_call)
    res = asyncio.run(bgmodel.test_connection(URL, "qwen"))
    assert res["ok"] and res["reply"] == "OK"
    assert seen["cands"] == [(URL, "qwen", {"Authorization": "Bearer from-endpoint"})]  # no fallback
    assert seen["kw"]["max_retries"] == 0

    async def boom(cands, messages, **kw):
        raise ConnectionError("connection refused")

    monkeypatch.setattr(llm_core, "llm_call_async_with_fallback", boom)
    res = asyncio.run(bgmodel.test_connection(URL, "qwen"))
    assert not res["ok"] and "refused" in res["error"]
    assert asyncio.run(bgmodel.test_connection())["ok"] is False   # nothing configured


def test_job_override_beats_shared_model(store):
    bgmodel.set_config(URL, "qwen2.5:7b")
    assert bgmodel.get_config("implement")["source"] == "settings"   # inherits the shared one
    cfg = bgmodel.set_job_config("implement", "http://localhost:11434/v1", "qwen2.5-coder:14b")
    assert cfg == {"endpoint_url": "http://localhost:11434/v1", "model": "qwen2.5-coder:14b", "source": "job"}
    assert bgmodel.overrides("implement")["override_model"] == "qwen2.5-coder:14b"
    assert bgmodel.overrides("research")["override_model"] == "qwen2.5:7b"
    assert evals._bg_overrides("evals")["override_model"] == "qwen2.5:7b"
    assert bgmodel.overrides()["override_model"] == "qwen2.5:7b"
    assert bgmodel.set_job_config("implement", "", "")["source"] == "settings"
    assert store.get_setting(bgmodel.JOBS_KEY) in (None, {})


def test_job_override_without_shared_model(store):
    bgmodel.set_job_config("research", URL, "llama3.1:8b")
    assert bgmodel.overrides("research") == {"override_url": URL, "override_model": "llama3.1:8b"}
    assert bgmodel.overrides("evals") == {} and bgmodel.overrides() == {}


def test_unknown_job_rejected(store):
    with pytest.raises(bgmodel.BgModelError, match="unknown job"):
        bgmodel.set_job_config("chat", URL, "m")
    with pytest.raises(bgmodel.BgModelError, match="unknown job"):
        bgmodel.get_config("nope")
    with pytest.raises(bgmodel.BgModelError, match="both"):
        bgmodel.set_job_config("evals", URL, "")


def test_model_complete_routes_by_job(store, monkeypatch):
    import src.task_endpoint as task_endpoint
    from src.selfimprove import rewrite
    seen = []

    async def fake_call(messages, **kw):
        seen.append(kw.get("override_model"))
        return "ok"

    monkeypatch.setattr(task_endpoint, "task_llm_call_async", fake_call)
    bgmodel.set_config(URL, "shared")
    bgmodel.set_job_config("implement", URL, "coder")
    asyncio.run(rewrite.model_complete(job="implement")([]))
    asyncio.run(rewrite.model_complete()([]))
    asyncio.run(rewrite.model_complete(job="implement", override_model="explicit")([]))
    assert seen == ["coder", "shared", "explicit"]


def test_health_recorded_for_saved_model_only(store, monkeypatch):
    import src.llm_core as llm_core
    import src.task_endpoint as task_endpoint
    monkeypatch.setattr(task_endpoint, "resolve_task_candidates", lambda **kw: [])

    async def ok(cands, messages, **kw):
        return "OK"

    monkeypatch.setattr(llm_core, "llm_call_async_with_fallback", ok)
    assert bgmodel.get_health() is None
    asyncio.run(bgmodel.test_connection(URL, "unsaved"))
    assert bgmodel.get_health() is None            # testing a draft is not the saved model's health
    bgmodel.set_config(URL, "qwen")
    asyncio.run(bgmodel.test_connection())
    h = bgmodel.get_health()
    assert h["ok"] and h["model"] == "qwen" and not h["stale"]

    async def down(cands, messages, **kw):
        raise ConnectionError("refused")

    monkeypatch.setattr(llm_core, "llm_call_async_with_fallback", down)
    asyncio.run(bgmodel.test_connection())
    assert bgmodel.get_health()["ok"] is False
    bgmodel.set_config(URL, "other")
    assert bgmodel.get_health()["stale"] is True
    cfg = bgmodel.all_config()
    assert set(cfg["jobs"]) == set(bgmodel.JOBS) and cfg["jobs"]["evals"]["label"]


def test_real_calls_record_each_jobs_last_outcome(store, monkeypatch):
    import src.task_endpoint as te
    from src.selfimprove import rewrite

    async def ok(messages, **kw):
        return "fine"

    async def down(messages, **kw):
        raise RuntimeError("all candidates failed: connection refused")

    monkeypatch.setattr(te, "task_llm_call_async", ok)
    assert asyncio.run(rewrite.model_complete(job="research")([])) == "fine"
    monkeypatch.setattr(te, "task_llm_call_async", down)
    with pytest.raises(RuntimeError):
        asyncio.run(evals.model_judge()("r", "p", "a"))

    jobs = bgmodel.all_config()["jobs"]
    assert jobs["research"]["last_call"]["ok"] is True
    assert jobs["evals"]["last_call"] == {"ok": False, "at": jobs["evals"]["last_call"]["at"],
                                          "error": "all candidates failed: connection refused"}
    assert jobs["implement"]["last_call"] is None


def test_record_call_ignores_unknown_jobs(store):
    bgmodel.record_call("nope", True)
    assert bgmodel.last_calls() == {}


def test_eval_generate_and_judge_ignore_reasoning(store, monkeypatch):
    import src.task_endpoint as te
    replies = iter(["<think>As an AI I should say the score is 0.1 here</think>Short answer.",
                    '<think>maybe "score": 0.1?</think>{"score": 0.9, "why": "ok"}'])

    async def fake(messages, **kw):
        return next(replies)

    monkeypatch.setattr(te, "task_llm_call_async", fake)
    assert asyncio.run(evals.model_generate()("sys", "hi")) == "Short answer."
    assert asyncio.run(evals.model_judge()("r", "p", "a")) == 0.9


@pytest.mark.parametrize("raw,expected", [
    ("<think>x</think>answer", "answer"),
    ("reasoning without an opening tag</think>\nanswer", "answer"),
    ("answer<think>cut off reasoning", "answer"),
    ("plain answer", "plain answer"),
    ("", ""),
])
def test_strip_think(raw, expected):
    from src.selfimprove.jsonreply import strip_think
    assert strip_think(raw) == expected
