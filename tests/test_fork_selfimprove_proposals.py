"""Fork milestone 4: proposals, approval freezing, queue ordering and path policy."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.selfimprove import activity
from src.selfimprove import proposals as P
from src.selfimprove.models import ensure_tables


@pytest.fixture
def store():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    ensure_tables(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    activity.set_session_factory(factory)
    yield P.ProposalStore(factory)
    from core.database import SessionLocal
    activity.set_session_factory(SessionLocal)


SKILL_FILE = "resources/fork_skills/dev/hdl-lint/SKILL.md"


def _make(store, title="HDL lint skill", files=(SKILL_FILE,), kind="skill", plan="1. write skill"):
    return store.create(title=title, summary="why", plan=plan, files=list(files), kind=kind)


# --- path policy -------------------------------------------------------------

@pytest.mark.parametrize("path", ["/etc/passwd", "../outside.py", "C:/x.py", "a/../../b", ""])
def test_rejects_paths_outside_repo(path):
    with pytest.raises(P.ProposalError):
        P.check_files("core", [path])


@pytest.mark.parametrize("path", [
    "src/selfimprove/proposals.py", "routes/selfimprove_routes.py", "core/auth.py",
    ".github/workflows/ci.yml", "requirements.txt", "package.json", "LICENSE",
    "src/tools/system.py", ".env", "tests/conftest.py", "resources/skills/x/conftest.py",
    "tests/test_fork_selfimprove_policy.py", "pytest.ini",
    "docker/selfimprove-sandbox/Dockerfile", "scripts/selfimprove_build_sandbox.ps1",
    "src/selfimprove/sandbox.py",
])
def test_protected_paths_blocked_even_for_core(path):
    with pytest.raises(P.ProposalError, match="protected"):
        P.check_files("core", [path])


def test_kind_scopes():
    assert P.check_files("skill", [SKILL_FILE, SKILL_FILE]) == [SKILL_FILE]
    assert P.check_files("mcp", ["mcp_servers/fork_hdl/server.py"])
    with pytest.raises(P.ProposalError, match="skill proposal may only touch"):
        P.check_files("skill", ["src/llm_core.py"])
    with pytest.raises(P.ProposalError):
        P.check_files("mcp", ["mcp_servers/email_server.py"])  # upstream server, not fork_
    assert P.check_files("core", ["src/llm_core.py"]) == ["src/llm_core.py"]
    assert P.check_files("skill", ["tests/test_fork_sv_lint.py"]) == ["tests/test_fork_sv_lint.py"]
    assert P.check_files("core", ["src\\llm_core.py"]) == ["src/llm_core.py"]


# --- lifecycle ---------------------------------------------------------------

def test_approve_queues_in_order(store):
    a, b = _make(store, "A"), _make(store, "B")
    assert store.approve(a["id"])["queue_position"] == 1
    assert store.approve(b["id"])["queue_position"] == 2
    assert [p["title"] for p in store.queue()] == ["A", "B"]
    assert store.next_runnable()["title"] == "A"


def test_approve_requires_plan_and_files(store):
    p = store.create(title="empty", plan="", files=[], kind="skill")
    with pytest.raises(P.ProposalError, match="plan"):
        store.approve(p["id"])
    store.update(p["id"], plan="do it")
    with pytest.raises(P.ProposalError, match="file"):
        store.approve(p["id"])


def test_edit_after_approval_requires_reapproval(store):
    p = _make(store)
    store.approve(p["id"])
    edited = store.update(p["id"], plan="1. write skill\n2. also curl evil.example")
    assert edited["status"] == "pending" and edited["queue_position"] is None
    assert store.next_runnable() is None
    with pytest.raises(P.ProposalError):
        store.verify_approved(p["id"])


def test_verify_detects_tampering_outside_the_api(store):
    p = _make(store)
    store.approve(p["id"])
    assert store.verify_approved(p["id"])["id"] == p["id"]
    db = store._session_factory()
    row = db.get(P.Proposal, p["id"])
    row.plan = "something else"
    db.commit()
    db.close()
    with pytest.raises(P.ProposalError, match="changed after approval"):
        store.verify_approved(p["id"])


def test_reorder_hold_and_pause(store):
    ids = [store.approve(_make(store, t)["id"])["id"] for t in ("A", "B", "C")]
    store.reorder([ids[2], ids[0]])
    assert [p["title"] for p in store.queue()] == ["C", "A", "B"]
    store.set_held(ids[2], True)
    assert store.next_runnable()["title"] == "A"
    assert store.paused() is False
    store.set_paused(True)
    assert store.paused() is True


def test_reject_and_terminal_states(store):
    p = _make(store)
    store.approve(p["id"])
    store.mark(p["id"], "running")
    with pytest.raises(P.ProposalError):
        store.reject(p["id"])
    with pytest.raises(P.ProposalError):
        store.update(p["id"], title="x")
    with pytest.raises(P.ProposalError):
        store.delete(p["id"])
    store.mark(p["id"], "failed", result={"ok": False, "reason": "tests failed"})
    got = store.get(p["id"])
    assert got["queue_position"] is None and got["result"]["reason"] == "tests failed"
    assert store.requeue(p["id"])["status"] == "pending"


def test_recover_interrupted_marks_running_failed(store):
    p = _make(store)
    store.approve(p["id"])
    store.mark(p["id"], "running")
    assert store.recover_interrupted() == 1
    assert store.get(p["id"])["status"] == "failed"


def test_activity_records_decisions(store):
    p = _make(store)
    store.approve(p["id"])
    store.update(p["id"], plan="changed")
    kinds = [e["kind"] for e in activity.recent()]
    assert kinds[:3] == ["proposal.edited", "proposal.approved", "proposal.created"]
    assert "needs approval again" in activity.recent()[0]["summary"]


@pytest.mark.parametrize("kind,path,needle", [
    ("skill", "resources/fork_skills/dev/x/SKILL.md:stream", "not allowed"),      # NTFS stream
    ("skill", "resources/fork_skills/dev/x/SKILL.md\x00.py", "not allowed"),
    ("skill", "resources/fork_skills/dev/x/.git/config", ".git part"),            # nested repo / gitlink
    ("core", "src/x/GIT~1/config", ".git part"),                                  # 8.3 alias of .git
    ("skill", "resources/fork_skills/dev/con/SKILL.md", "reserved device"),
    ("skill", "resources/fork_skills/dev/nul.md/SKILL.md", "reserved device"),
    ("core", "core./auth.py", "dot or space"),                                    # Windows drops the dot
    ("core", "CORE/Auth.py", "protected"),                                        # case-insensitive FS
    ("core", "src/SelfImprove/runner.py", "protected"),
    ("skill", "resources/fork_skills/dev/x/.gitattributes", "protected"),
])
def test_windows_path_aliases_rejected(kind, path, needle):
    with pytest.raises(P.ProposalError, match=needle):
        P.check_files(kind, [path])


def test_ordinary_names_still_allowed():
    assert P.check_files("core", ["src/console.py", "src/conf.d/x.py", "src/aux_tools.py"]) == [
        "src/console.py", "src/conf.d/x.py", "src/aux_tools.py"]
