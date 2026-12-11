"""Fork routes for the self-improvement features (FORK_NOTES.md).

Every route needs a human admin. Upstream's ``require_admin`` also admits the
agent's in-process tool loopback, so ``require_human_admin`` rejects that first.
The ``/api/selfimprove`` prefix is also on the ``app_api`` blocklist in
``src/tools/system.py``. Both layers exist so the assistant can never approve
its own changes.
"""

import asyncio
import logging
import secrets
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN, require_admin
from src.auth_helpers import require_user
from src.owner_identity import INTERNAL_TOOL_USER
from src.selfimprove import evals as evals_mod
from src.selfimprove.instructions import (
    DEFAULT_TRACK, MAX_TEXT_CHARS, InstructionError, get_store,
)
from src.selfimprove.models import ensure_tables
from src.selfimprove import activity
from src.selfimprove.feedback import FeedbackError, get_feedback_store
from src.selfimprove.service import evaluate_version, run_rewrite

logger = logging.getLogger(__name__)


def reject_agent_loopback(request: Request) -> None:
    hdr = request.headers.get(INTERNAL_TOOL_HEADER)
    if hdr and secrets.compare_digest(hdr, INTERNAL_TOOL_TOKEN):
        raise HTTPException(403, "Self-improvement routes are not available to agent tools")
    if getattr(request.state, "current_user", None) == INTERNAL_TOOL_USER:
        raise HTTPException(403, "Self-improvement routes are not available to agent tools")


def require_human_admin(request: Request) -> None:
    reject_agent_loopback(request)
    require_admin(request)


def require_human_user(request: Request) -> str:
    reject_agent_loopback(request)
    return require_user(request) or ""


class CandidateRequest(BaseModel):
    text: str = Field(..., max_length=MAX_TEXT_CHARS)
    rationale: str = Field("", max_length=4000)


class PromoteRequest(BaseModel):
    force: bool = False


class FeedbackRequest(BaseModel):
    message_id: str = Field(..., min_length=1, max_length=200)
    rating: int = Field(..., ge=-1, le=1)
    note: str = Field("", max_length=1000)


class RatingsQuery(BaseModel):
    message_ids: list = Field(default_factory=list, max_length=500)


class FlagsRequest(BaseModel):
    pinned: Optional[bool] = None
    enabled: Optional[bool] = None


# version_id -> asyncio.Task for evals in flight (one per version).
_running_evals: Dict[str, asyncio.Task] = {}


_rewrite_task: Optional[asyncio.Task] = None


def setup_selfimprove_routes() -> APIRouter:
    ensure_tables()
    outer = APIRouter()

    # -- feedback: any signed-in human, on their own messages ---------------
    fb = APIRouter(prefix="/api/selfimprove/feedback", tags=["selfimprove"])
    fstore = get_feedback_store()

    @fb.post("")
    async def rate_message(req: FeedbackRequest, user: str = Depends(require_human_user)):
        try:
            if req.rating == 0:
                return {"cleared": fstore.clear(req.message_id, user)}
            return fstore.record(req.message_id, req.rating, req.note, user)
        except FeedbackError as exc:
            raise HTTPException(400, str(exc))

    @fb.post("/ratings")
    async def my_ratings(req: RatingsQuery, user: str = Depends(require_human_user)):
        ids = [str(i) for i in req.message_ids if isinstance(i, str)]
        return {"ratings": fstore.ratings_for(ids, user)}

    outer.include_router(fb)

    router = APIRouter(prefix="/api/selfimprove", tags=["selfimprove"],
                       dependencies=[Depends(require_human_admin)])
    store = get_store()

    @router.get("/feedback/pending")
    async def pending_feedback():
        return {"counts": fstore.counts(), "items": fstore.pending(limit=50)}

    @router.post("/instructions/rewrite")
    async def start_rewrite():
        global _rewrite_task
        if _rewrite_task and not _rewrite_task.done():
            return {"status": "running"}

        async def _run():
            try:
                result = await run_rewrite(min_items=1)
                logger.info("Manual rewrite cycle: %s", result.get("status"))
            except Exception:
                logger.exception("Manual rewrite cycle failed")
                activity.log("rewrite.error", "Manual rewrite cycle crashed; see server log")

        _rewrite_task = asyncio.create_task(_run())
        return {"status": "started"}

    @router.get("/activity")
    async def get_activity(limit: int = 100, kind: Optional[str] = None,
                           before_id: Optional[int] = None):
        return {"events": activity.recent(limit=limit, kind_prefix=kind, before_id=before_id)}

    def _guard(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except InstructionError as exc:
            raise HTTPException(409, str(exc))

    @router.get("/instructions")
    async def get_instructions(track: str = DEFAULT_TRACK):
        return {"track": store.get_track(track), "versions": store.list_versions(track),
                "evals_running": sorted(k for k, t in _running_evals.items() if not t.done()),
                "rewrite_running": bool(_rewrite_task and not _rewrite_task.done()),
                "feedback": fstore.counts()}

    @router.get("/instructions/versions/{version_id}")
    async def get_version(version_id: str):
        return _guard(store.get_version, version_id)

    @router.get("/instructions/versions/{version_id}/diff")
    async def get_diff(version_id: str, against: Optional[str] = None):
        return {"diff": _guard(store.diff_between, against, version_id)}

    @router.post("/instructions/candidates")
    async def create_candidate(req: CandidateRequest, track: str = DEFAULT_TRACK):
        return _guard(store.create_candidate, req.text, req.rationale, "manual", track)

    @router.post("/instructions/versions/{version_id}/evaluate")
    async def start_eval(version_id: str):
        _guard(store.get_version, version_id)
        task = _running_evals.get(version_id)
        if task and not task.done():
            return {"status": "running"}

        async def _run():
            try:
                await evaluate_version(version_id)
            except Exception:
                logger.exception("Instruction eval failed for %s", version_id)
                store.record_eval(version_id, {"passed": False, "reasons": ["eval crashed; see server log"]})
            finally:
                _running_evals.pop(version_id, None)

        _running_evals[version_id] = asyncio.create_task(_run())
        return {"status": "started"}

    @router.post("/instructions/versions/{version_id}/promote")
    async def promote(version_id: str, req: PromoteRequest):
        v = _guard(store.promote, version_id, force=req.force)
        activity.log("instructions.promoted", f"You promoted v{v['number']}"
                     + (" without eval" if req.force else ""), ref_id=version_id)
        return v

    @router.post("/instructions/versions/{version_id}/reject")
    async def reject(version_id: str):
        return _guard(store.reject, version_id)

    @router.post("/instructions/versions/{version_id}/rollback")
    async def rollback(version_id: str):
        v = _guard(store.rollback, version_id)
        activity.log("instructions.rollback", f"You rolled back to v{v['number']}", ref_id=version_id)
        return v

    @router.post("/instructions/disable")
    async def disable(track: str = DEFAULT_TRACK):
        activity.log("instructions.baseline", "You turned the instruction layer back to baseline")
        return store.disable_live(track)

    @router.post("/instructions/flags")
    async def set_flags(req: FlagsRequest, track: str = DEFAULT_TRACK):
        return store.set_flags(track, pinned=req.pinned, enabled=req.enabled)

    @router.get("/evals/cases")
    async def list_cases():
        return {"cases": [c.__dict__ for c in evals_mod.load_cases()]}

    outer.include_router(router)
    return outer
