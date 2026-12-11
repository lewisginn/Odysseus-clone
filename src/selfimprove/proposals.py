"""Improvement proposals and the approval queue (FORK_NOTES.md, milestone 4).

Rules the runner depends on:
- Only ``approved`` items are queued, in ``queue_position`` order.
- Approval stores a hash of everything the runner will act on (title, plan,
  files, kind). ``verify_approved`` recomputes it right before execution, so
  an item edited after approval never runs.
- Editing a non-pending item sends it back to ``pending``.
- ``files`` must be relative repository paths inside the area allowed for the
  item's ``kind``. The runner later refuses any change outside them.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import uuid
from typing import Any, Dict, List, Optional

from core.database import SessionLocal, utcnow_naive
from src.selfimprove import activity
from src.selfimprove.models import ForkSetting, Proposal

KINDS = ("skill", "mcp", "config", "core")
EFFORTS = ("S", "M", "L")
STATUSES = ("pending", "approved", "running", "done", "failed", "rejected")
EDITABLE = {"pending", "approved", "failed", "rejected"}
MAX_FILES = 40

# Where each kind may write. ``core`` may touch any listed file except the
# protected paths below; it is the only kind that edits existing app code.
KIND_PREFIXES = {
    "skill": ("resources/fork_skills/", "tests/test_fork_"),
    "mcp": ("mcp_servers/fork_", "tests/test_fork_"),
    "config": ("resources/selfimprove/", "static/css/selfimprove", "static/js/selfimprove/themes/",
               "tests/test_fork_"),
    "core": ("",),
}
# Never writable by an automated item, whatever its kind: the self-improvement
# safety machinery itself, auth, CI, licences and dependency manifests.
PROTECTED = (
    "src/selfimprove/", "routes/selfimprove_routes.py", "core/auth.py", "core/middleware.py",
    "src/tool_security.py", "src/prompt_security.py", "src/tools/system.py",
    "src/task_action_policy.py", ".github/", ".git/", "LICENSE", "ACKNOWLEDGMENTS.md",
    "requirements", "package.json", "package-lock.json", "pyproject.toml", "setup.py",
    "Dockerfile", "docker-compose", "docker/", ".env",
    # The sandbox recipe and its build scripts: the queue must not loosen its own box.
    "scripts/selfimprove_",
    # The gates themselves: the fork's own tests and anything that configures pytest.
    "tests/test_fork_selfimprove_", "tests/selfimprove_", "pytest.ini", "setup.cfg", "tox.ini",
)
PROTECTED_NAMES = {"conftest.py", ".gitattributes", ".gitmodules"}
# Names Windows treats as devices whatever the extension (con.txt is CON).
_RESERVED_NAMES = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
                   *(f"lpt{i}" for i in range(1, 10))}
_BAD_CHARS = re.compile(r'[\x00-\x1f<>:"|?*]')
_GIT_SHORTNAME = re.compile(r"^git~\d+$", re.I)    # NTFS 8.3 alias of .git


class ProposalError(ValueError):
    """Invalid input (HTTP 400). Subclasses mark not-found and state conflicts."""
    status_code = 400


class ProposalNotFound(ProposalError):
    status_code = 404


class ProposalConflict(ProposalError):
    """The request is valid but the proposal's current state forbids it."""
    status_code = 409


def normalize_path(raw: str) -> str:
    p = str(raw or "").strip().replace("\\", "/")
    if not p or p.startswith("/") or ":" in p.split("/")[0]:
        raise ProposalError(f"file paths must be relative to the repo: {raw!r}")
    if _BAD_CHARS.search(p):
        # ':' would write an NTFS alternate data stream; the rest are invalid on Windows.
        raise ProposalError(f"file path has characters that are not allowed: {raw!r}")
    norm = posixpath.normpath(p)
    if norm.startswith("..") or norm == ".":
        raise ProposalError(f"file path escapes the repo: {raw!r}")
    for part in norm.split("/"):
        low = part.lower()
        if part.endswith((".", " ")):
            # Windows drops trailing dots and spaces, so "core./x" would really be "core/x".
            raise ProposalError(f"file path parts may not end with a dot or space: {raw!r}")
        if low == ".git" or _GIT_SHORTNAME.match(part):
            raise ProposalError(f"file paths may not contain a .git part: {raw!r}")
        if low.split(".", 1)[0] in _RESERVED_NAMES:
            raise ProposalError(f"{part!r} is a reserved device name on Windows: {raw!r}")
    return norm


def is_protected(path: str) -> bool:
    # Case-insensitive: on Windows and macOS "CORE/Auth.py" is core/auth.py.
    low = path.lower()
    if low.rsplit("/", 1)[-1] in PROTECTED_NAMES:
        return True
    return any(low == p.rstrip("/").lower() or low.startswith(p.lower()) for p in PROTECTED)


def check_files(kind: str, files: List[str]) -> List[str]:
    if kind not in KINDS:
        raise ProposalError(f"kind must be one of {KINDS}")
    if len(files) > MAX_FILES:
        raise ProposalError(f"at most {MAX_FILES} files per proposal")
    out = []
    for f in files:
        path = normalize_path(f)
        if is_protected(path):
            raise ProposalError(f"{path} is protected and cannot be changed by a queued item")
        if not any(path.startswith(prefix) for prefix in KIND_PREFIXES[kind]):
            allowed = ", ".join(KIND_PREFIXES[kind])
            raise ProposalError(f"a {kind} proposal may only touch {allowed} (got {path})")
        if path not in out:
            out.append(path)
    return out


def approval_hash(title: str, plan: str, files: List[str], kind: str) -> str:
    blob = json.dumps({"title": title, "plan": plan, "files": files, "kind": kind},
                      sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _dict(p: Proposal) -> Dict[str, Any]:
    return {
        "id": p.id, "title": p.title, "summary": p.summary, "plan": p.plan,
        "files": json.loads(p.files_json or "[]"), "risks": p.risks, "effort": p.effort,
        "kind": p.kind, "source": p.source, "sources": json.loads(p.sources_json or "[]"),
        "status": p.status, "queue_position": p.queue_position, "held": bool(p.held),
        "approved_at": p.approved_at.isoformat() if p.approved_at else None,
        "branch": p.branch,
        "result": json.loads(p.result_json) if p.result_json else None,
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "updated_at": p.updated_at.isoformat() if p.updated_at else None,
    }


class ProposalStore:
    def __init__(self, session_factory=SessionLocal):
        self._session_factory = session_factory

    def _get(self, db, pid: str) -> Proposal:
        p = db.get(Proposal, pid)
        if p is None:
            raise ProposalNotFound(f"Unknown proposal {pid}")
        return p

    # -- settings --------------------------------------------------------

    def get_setting(self, key: str, default=None):
        db = self._session_factory()
        try:
            row = db.get(ForkSetting, key)
            return json.loads(row.value_json) if row else default
        finally:
            db.close()

    def set_setting(self, key: str, value) -> None:
        db = self._session_factory()
        try:
            row = db.get(ForkSetting, key)
            if row is None:
                db.add(ForkSetting(key=key, value_json=json.dumps(value)))
            else:
                row.value_json = json.dumps(value)
            db.commit()
        finally:
            db.close()

    # -- CRUD ------------------------------------------------------------

    def create(self, *, title: str, summary: str = "", plan: str = "", files=None,
               risks: str = "", effort: str = "M", kind: str = "skill",
               source: str = "manual", sources=None) -> Dict[str, Any]:
        title = (title or "").strip()
        if not title:
            raise ProposalError("title is required")
        if effort not in EFFORTS:
            raise ProposalError(f"effort must be one of {EFFORTS}")
        files = check_files(kind, list(files or []))
        db = self._session_factory()
        try:
            p = Proposal(id=uuid.uuid4().hex, title=title[:200], summary=summary.strip()[:8000],
                         plan=plan.strip()[:30000], files_json=json.dumps(files),
                         risks=risks.strip()[:4000], effort=effort, kind=kind,
                         source=source, sources_json=json.dumps(list(sources or [])[:30]),
                         status="pending")
            db.add(p)
            db.commit()
            out = _dict(p)
        finally:
            db.close()
        activity.log("proposal.created", f"New {source} proposal: {out['title']}", ref_id=out["id"])
        return out

    def list(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        db = self._session_factory()
        try:
            q = db.query(Proposal)
            if status:
                q = q.filter(Proposal.status.in_(status.split(",")))
            rows = q.order_by(Proposal.created_at.desc()).all()
            return [_dict(p) for p in rows]
        finally:
            db.close()

    def get(self, pid: str) -> Dict[str, Any]:
        db = self._session_factory()
        try:
            return _dict(self._get(db, pid))
        finally:
            db.close()

    def titles(self) -> List[str]:
        db = self._session_factory()
        try:
            return [t for (t,) in db.query(Proposal.title).all()]
        finally:
            db.close()

    def update(self, pid: str, **fields) -> Dict[str, Any]:
        db = self._session_factory()
        try:
            p = self._get(db, pid)
            if p.status not in EDITABLE:
                raise ProposalConflict(f"cannot edit a {p.status} proposal")
            kind = fields.get("kind", p.kind)
            files = fields.get("files", json.loads(p.files_json or "[]"))
            files = check_files(kind, list(files))
            if "effort" in fields and fields["effort"] not in EFFORTS:
                raise ProposalError(f"effort must be one of {EFFORTS}")
            for key in ("title", "summary", "plan", "risks", "effort"):
                if key in fields and fields[key] is not None:
                    setattr(p, key, str(fields[key]).strip())
            if not p.title:
                raise ProposalError("title is required")
            p.kind = kind
            p.files_json = json.dumps(files)
            was = p.status
            if was != "pending":
                # Any edit invalidates the approval: back to pending.
                p.status = "pending"
                p.queue_position = None
                p.approved_hash = None
                p.approved_at = None
            db.commit()
            out = _dict(p)
        finally:
            db.close()
        activity.log("proposal.edited", f"Edited: {out['title']}"
                     + (f" (was {was}; needs approval again)" if was != "pending" else ""),
                     ref_id=pid)
        return out

    # -- decisions -------------------------------------------------------

    def approve(self, pid: str) -> Dict[str, Any]:
        db = self._session_factory()
        try:
            p = self._get(db, pid)
            if p.status != "pending":
                raise ProposalConflict(f"only pending proposals can be approved (status: {p.status})")
            if not p.plan.strip():
                raise ProposalError("a proposal needs a plan before it can be approved")
            files = json.loads(p.files_json or "[]")
            if not files:
                raise ProposalError("a proposal needs at least one file before it can be approved")
            check_files(p.kind, files)
            from src.selfimprove.acceptance import AcceptanceError, validate_plan
            try:
                validate_plan(p.plan, p.kind)
            except AcceptanceError as exc:
                raise ProposalError(f"acceptance checks: {exc}") from exc
            last = (db.query(Proposal.queue_position)
                    .filter(Proposal.status == "approved", Proposal.queue_position.isnot(None))
                    .order_by(Proposal.queue_position.desc()).first())
            p.status = "approved"
            p.queue_position = (last[0] if last else 0) + 1
            p.approved_hash = approval_hash(p.title, p.plan, files, p.kind)
            p.approved_at = utcnow_naive()
            p.held = False
            db.commit()
            out = _dict(p)
        finally:
            db.close()
        activity.log("proposal.approved", f"Approved and queued: {out['title']}", ref_id=pid)
        return out

    def reject(self, pid: str) -> Dict[str, Any]:
        db = self._session_factory()
        try:
            p = self._get(db, pid)
            if p.status in ("running", "done"):
                raise ProposalConflict(f"cannot reject a {p.status} proposal")
            p.status = "rejected"
            p.queue_position = None
            p.approved_hash = None
            db.commit()
            out = _dict(p)
        finally:
            db.close()
        activity.log("proposal.rejected", f"Rejected: {out['title']}", ref_id=pid)
        return out

    def requeue(self, pid: str) -> Dict[str, Any]:
        """A failed item goes back to pending so it is reviewed again before running."""
        db = self._session_factory()
        try:
            p = self._get(db, pid)
            if p.status != "failed":
                raise ProposalConflict("only failed proposals can be retried")
            p.status = "pending"
            p.queue_position = None
            p.approved_hash = None
            db.commit()
            return _dict(p)
        finally:
            db.close()

    def delete(self, pid: str) -> None:
        db = self._session_factory()
        try:
            p = self._get(db, pid)
            if p.status == "running":
                raise ProposalConflict("cannot delete a running proposal")
            db.delete(p)
            db.commit()
        finally:
            db.close()

    # -- queue -----------------------------------------------------------

    def queue(self) -> List[Dict[str, Any]]:
        db = self._session_factory()
        try:
            rows = (db.query(Proposal)
                    .filter(Proposal.status.in_(("approved", "running")))
                    .order_by(Proposal.queue_position.asc()).all())
            return [_dict(p) for p in rows]
        finally:
            db.close()

    def reorder(self, ids: List[str]) -> List[Dict[str, Any]]:
        db = self._session_factory()
        try:
            rows = {p.id: p for p in db.query(Proposal).filter(Proposal.status == "approved").all()}
            order = [i for i in ids if i in rows] + [i for i in sorted(rows, key=lambda k: rows[k].queue_position or 0)
                                                     if i not in ids]
            for pos, pid in enumerate(order, 1):
                rows[pid].queue_position = pos
            db.commit()
        finally:
            db.close()
        return self.queue()

    def set_held(self, pid: str, held: bool) -> Dict[str, Any]:
        db = self._session_factory()
        try:
            p = self._get(db, pid)
            if p.status != "approved":
                raise ProposalConflict("only queued items can be held")
            p.held = bool(held)
            db.commit()
            return _dict(p)
        finally:
            db.close()

    def paused(self) -> bool:
        return bool(self.get_setting("queue_paused", False))

    def set_paused(self, paused: bool) -> None:
        self.set_setting("queue_paused", bool(paused))
        activity.log("queue.paused" if paused else "queue.resumed",
                     "Queue paused" if paused else "Queue resumed")

    # -- runner hooks ----------------------------------------------------

    def next_runnable(self) -> Optional[Dict[str, Any]]:
        db = self._session_factory()
        try:
            p = (db.query(Proposal)
                 .filter(Proposal.status == "approved", Proposal.held.is_(False))
                 .order_by(Proposal.queue_position.asc()).first())
            return _dict(p) if p else None
        finally:
            db.close()

    def verify_approved(self, pid: str) -> Dict[str, Any]:
        """Recheck the approval right before execution. Raises if it changed."""
        db = self._session_factory()
        try:
            p = self._get(db, pid)
            files = json.loads(p.files_json or "[]")
            if p.status != "approved" or not p.approved_hash:
                raise ProposalConflict("item is no longer approved")
            if p.held:
                raise ProposalConflict("item is on hold")
            if approval_hash(p.title, p.plan, files, p.kind) != p.approved_hash:
                raise ProposalConflict("item changed after approval")
            check_files(p.kind, files)
            return _dict(p)
        finally:
            db.close()

    def start(self, pid: str, approved_hash: str, branch: str) -> None:
        """Atomically move an approved item to running, only if it is still exactly
        what was verified: approved, not held, same approval hash. An edit, hold or
        reject made since ``verify_approved`` makes this raise instead of being
        overwritten by the run."""
        db = self._session_factory()
        try:
            n = (db.query(Proposal)
                 .filter(Proposal.id == pid, Proposal.status == "approved",
                         Proposal.held.is_(False), Proposal.approved_hash == approved_hash)
                 .update({Proposal.status: "running", Proposal.branch: branch},
                         synchronize_session=False))
            db.commit()
        finally:
            db.close()
        if n != 1:
            raise ProposalConflict("item changed just before it started")

    def mark(self, pid: str, status: str, *, result: Optional[Dict[str, Any]] = None,
             branch: Optional[str] = None) -> Dict[str, Any]:
        if status not in STATUSES:
            raise ProposalError(f"bad status {status}")
        db = self._session_factory()
        try:
            p = self._get(db, pid)
            p.status = status
            if status in ("done", "failed"):
                p.queue_position = None
            if result is not None:
                p.result_json = json.dumps(result, default=str)
            if branch is not None:
                p.branch = branch
            db.commit()
            return _dict(p)
        finally:
            db.close()

    def recover_interrupted(self) -> int:
        """At startup, a 'running' item was interrupted: mark it failed."""
        db = self._session_factory()
        try:
            rows = db.query(Proposal).filter(Proposal.status == "running").all()
            for p in rows:
                p.status = "failed"
                p.queue_position = None
                p.result_json = json.dumps({"ok": False, "reason": "interrupted by a restart"})
            db.commit()
            return len(rows)
        finally:
            db.close()


_store: Optional[ProposalStore] = None


def get_proposal_store() -> ProposalStore:
    global _store
    if _store is None:
        _store = ProposalStore()
    return _store
