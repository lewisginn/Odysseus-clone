"""Review and merge the integration branch into the branch you run.

The queue only ever fast-forwards ``selfimprove/integration``. Bringing that
work into the checkout the app runs from is a separate, explicit step: you
review the commits and the diff, then click Merge. The merge is a
fast-forward only, refused when the working tree has uncommitted changes or
HEAD is detached, and logged. Python code needs a restart to take effect.
"""

from __future__ import annotations

import re
import subprocess
from typing import Any, Dict, List, Optional

from src.selfimprove import activity
from src.selfimprove.runner import RunnerConfig, RunnerError, git

MAX_DIFF_CHARS = 200_000
_PROPOSAL_RE = re.compile(r"^Proposal: ([0-9a-f]{32})$", re.M)


class IntegrationError(RuntimeError):
    pass


def _cfg(cfg: Optional[RunnerConfig]) -> RunnerConfig:
    return cfg or RunnerConfig.from_env()


def status(cfg: Optional[RunnerConfig] = None) -> Dict[str, Any]:
    cfg = _cfg(cfg)
    repo, branch = cfg.repo, cfg.target_branch
    if git(["rev-parse", "--is-inside-work-tree"], repo, check=False) != "true":
        return {"available": False, "reason": "the app is not running from a git checkout"}
    current = git(["symbolic-ref", "--quiet", "--short", "HEAD"], repo, check=False)
    exists = bool(git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], repo, check=False))
    out: Dict[str, Any] = {"available": True, "branch": branch, "current": current or None,
                           "exists": exists, "commits": [], "dirty": False, "can_merge": False}
    if not exists:
        out["reason"] = "nothing has been merged by the queue yet"
        return out
    out["head"] = git(["rev-parse", f"refs/heads/{branch}"], repo)
    log = git(["log", "--format=%H%x1f%s%x1f%b%x1e", f"HEAD..{branch}"], repo)
    for rec in filter(None, (r.strip() for r in log.split("\x1e"))):
        sha, subject, body = (rec.split("\x1f") + ["", ""])[:3]
        m = _PROPOSAL_RE.search(body)
        out["commits"].append({"sha": sha, "subject": subject, "proposal_id": m.group(1) if m else None})
    out["dirty"] = bool(git(["status", "--porcelain", "--untracked-files=no"], repo))
    ff = _is_ancestor(repo, "HEAD", branch)
    out["fast_forward"] = ff
    if not current:
        out["reason"] = "HEAD is detached; check out a branch first"
    elif not out["commits"]:
        out["reason"] = "the running branch already has everything"
    elif out["dirty"]:
        out["reason"] = "the working tree has uncommitted changes; commit or stash them first"
    elif not ff:
        out["reason"] = (f"{branch} and {current} have diverged; merge them by hand "
                         f"(git merge {branch})")
    else:
        out["can_merge"] = True
    return out


def _is_ancestor(repo, a: str, b: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", a, b], cwd=str(repo),
                          capture_output=True).returncode == 0


def diff(cfg: Optional[RunnerConfig] = None) -> Dict[str, Any]:
    """The diff to review, pinned to the integration commit it was taken at.

    The UI merges that ``head``, so work the queue adds while you read is never
    merged under a diff that didn't show it.
    """
    cfg = _cfg(cfg)
    tip = git(["rev-parse", "--verify", "--quiet", f"refs/heads/{cfg.target_branch}"], cfg.repo,
              check=False)
    if not tip:
        return {"diff": "", "truncated": False, "head": None}
    text = git(["diff", "--stat", "--patch", f"HEAD...{tip}"], cfg.repo, timeout=60)
    truncated = len(text) > MAX_DIFF_CHARS
    return {"diff": text[:MAX_DIFF_CHARS], "truncated": truncated, "head": tip}


def merge(expected_head: str, cfg: Optional[RunnerConfig] = None) -> Dict[str, Any]:
    """Fast-forward the running branch to the integration branch.

    ``expected_head`` is the integration commit the user reviewed; if the queue
    merged more since, the merge is refused so nothing unreviewed slips in.
    """
    cfg = _cfg(cfg)
    st = status(cfg)
    if not st.get("can_merge"):
        raise IntegrationError(st.get("reason") or "cannot merge")
    tip = git(["rev-parse", f"refs/heads/{cfg.target_branch}"], cfg.repo)
    if not expected_head or tip != expected_head:
        raise IntegrationError("the integration branch changed since you reviewed it; review again")
    before = git(["rev-parse", "HEAD"], cfg.repo)
    try:
        git(["merge", "--ff-only", "--quiet", tip], cfg.repo, timeout=120)
    except RunnerError as exc:
        raise IntegrationError(str(exc)) from None
    ids = [c["proposal_id"] for c in st["commits"] if c["proposal_id"]]
    activity.log("integration.merged",
                 f"Merged {len(st['commits'])} queue commit(s) into {st['current']}; restart to load them",
                 detail={"from": before, "to": tip, "proposals": ids})
    return {"merged": len(st["commits"]), "branch": st["current"], "head": tip,
            "restart_required": True}
