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
