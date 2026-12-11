"""Fork activity log: retention."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.selfimprove import activity
from src.selfimprove.models import ensure_tables


@pytest.fixture
def log(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    ensure_tables(engine)
    activity.set_session_factory(sessionmaker(bind=engine, autoflush=False))
    monkeypatch.setattr(activity, "_writes", 0)
    yield activity
    from core.database import SessionLocal
    activity.set_session_factory(SessionLocal)


def test_prune_keeps_newest(log):
    for i in range(10):
        log.log("t.x", f"e{i}")
    assert log.prune(keep=4) == 6
    assert [e["summary"] for e in log.recent()] == ["e9", "e8", "e7", "e6"]
    assert log.prune(keep=4) == 0


def test_log_prunes_itself_periodically(log, monkeypatch):
    monkeypatch.setattr(log, "KEEP_EVENTS", 3)
    monkeypatch.setattr(log, "PRUNE_EVERY", 5)
    for i in range(5):
        log.log("t.x", f"e{i}")
    assert [e["summary"] for e in log.recent()] == ["e4", "e3", "e2"]
    for i in range(5, 9):
        log.log("t.x", f"e{i}")
    assert len(log.recent()) == 7          # not yet the next prune pass
