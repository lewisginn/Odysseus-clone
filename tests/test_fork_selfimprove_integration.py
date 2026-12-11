"""Fork: reviewing and merging the integration branch into the running branch."""

import subprocess
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.selfimprove import activity
from src.selfimprove import integration as IG
from src.selfimprove.models import ensure_tables
from src.selfimprove.runner import RunnerConfig

PID = "a" * 32


def sh(*args, cwd):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, msg):
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", msg, cwd=repo)


@pytest.fixture
def repo(tmp_path):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    ensure_tables(engine)
    activity.set_session_factory(sessionmaker(bind=engine, autoflush=False))
    r = tmp_path / "repo"
    r.mkdir()
    (r / "a.txt").write_text("1\n")
    sh("git", "init", "-q", "-b", "main", cwd=r)
    sh("git", "add", "-A", cwd=r)
    commit(r, "init")
    yield r
    from core.database import SessionLocal
    activity.set_session_factory(SessionLocal)


def cfg(repo):
    return RunnerConfig(repo=repo, worktree_root=repo.parent / "wt", target_branch="selfimprove/integration",
                        item_timeout=60, test_timeout=60, memory_mb=0, python=sys.executable)


def queue_commit(repo, text="2\n"):
    """Simulate the queue: a commit on the integration branch only."""
    sh("git", "branch", "-f", "selfimprove/integration", "HEAD", cwd=repo)
    wt = repo.parent / "q"
    sh("git", "worktree", "add", "-q", str(wt), "selfimprove/integration", cwd=repo)
    (wt / "a.txt").write_text(text)
    commit(wt, f"selfimprove: change a\n\nAll gates passed.\n\nProposal: {PID}")
    sh("git", "worktree", "remove", "--force", str(wt), cwd=repo)
    return sh("git", "rev-parse", "selfimprove/integration", cwd=repo)


def test_status_without_branch(repo):
    st = IG.status(cfg(repo))
    assert st["available"] and not st["exists"] and not st["can_merge"]


def test_review_and_merge(repo):
    head = queue_commit(repo)
    st = IG.status(cfg(repo))
    assert st["can_merge"] and st["current"] == "main" and st["head"] == head
    assert [c["proposal_id"] for c in st["commits"]] == [PID]
    d = IG.diff(cfg(repo))
    assert "-1\n+2" in d["diff"] and not d["truncated"] and d["head"] == head

    with pytest.raises(IG.IntegrationError, match="changed since you reviewed"):
        IG.merge("b" * 40, cfg(repo))
    res = IG.merge(head, cfg(repo))
    assert res == {"merged": 1, "branch": "main", "head": head, "restart_required": True}
    assert (repo / "a.txt").read_text() == "2\n"
    assert activity.recent(limit=1)[0]["kind"] == "integration.merged"
    st = IG.status(cfg(repo))
    assert not st["can_merge"] and "already has everything" in st["reason"]


def test_refuses_dirty_detached_and_diverged(repo):
    head = queue_commit(repo)
    (repo / "a.txt").write_text("local edit\n")
    st = IG.status(cfg(repo))
    assert not st["can_merge"] and "uncommitted" in st["reason"]
    with pytest.raises(IG.IntegrationError, match="uncommitted"):
        IG.merge(head, cfg(repo))
    sh("git", "checkout", "-q", "--", "a.txt", cwd=repo)

    (repo / "b.txt").write_text("untracked is fine\n")
    assert IG.status(cfg(repo))["can_merge"]

    sh("git", "checkout", "-q", "--detach", cwd=repo)
    assert "detached" in IG.status(cfg(repo))["reason"]
    sh("git", "checkout", "-q", "main", cwd=repo)

    (repo / "a.txt").write_text("diverge\n")
    commit(repo, "user work")
    st = IG.status(cfg(repo))
    assert not st["can_merge"] and "diverged" in st["reason"]


def test_merge_route_requires_full_sha():
    from routes.selfimprove_routes import MergeRequest
    with pytest.raises(Exception):
        MergeRequest(head="abc")


def test_diff_without_branch(repo):
    assert IG.diff(cfg(repo)) == {"diff": "", "truncated": False, "head": None}
