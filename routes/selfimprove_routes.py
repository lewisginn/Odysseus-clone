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
from src.owner_identity import INTERNAL_TOOL_USER
from src.selfimprove import evals as evals_mod
from src.selfimprove.instructions import (
    DEFAULT_TRACK, MAX_TEXT_CHARS, InstructionError, get_store,
)
from src.selfimprove.models import ensure_tables

logger = logging.getLogger(__name__)


def require_human_admin(request: Request) -> None:
    hdr = request.headers.get(INTERNAL_TOOL_HEADER)
    if hdr and secrets.compare_digest(hdr, INTERNAL_TOOL_TOKEN):
        raise HTTPException(403, "Self-improvement routes are not available to agent tools")
    if getattr(request.state, "current_user", None) == INTERNAL_TOOL_USER:
        raise HTTPException(403, "Self-improvement routes are not available to agent tools")
    require_admin(request)


class CandidateRequest(BaseModel):
    text: str = Field(..., max_length=MAX_TEXT_CHARS)
    rationale: str = Field("", max_length=4000)


class PromoteRequest(BaseModel):
    force: bool = False


class FlagsRequest(BaseModel):
    pinned: Optional[bool] = None
    enabled: Optional[bool] = None


# version_id -> asyncio.Task for evals in flight (one per version).
_running_evals: Dict[str, asyncio.Task] = {}


async def evaluate_version(version_id: str, *, generate=None, judge=None) -> Dict[str, Any]:
    """Run the eval harness for a candidate against the current live layer."""
    store = get_store()
    version = store.get_version(version_id)
    baseline = store.live_text(version["track"])
    cases = evals_mod.load_cases()
    report = await evals_mod.run_eval(
        version["text"], baseline, cases,
        generate or evals_mod.model_generate(),
        judge if judge is not None else evals_mod.model_judge(),
    )
    store.record_eval(version_id, report)
    return report


def setup_selfimprove_routes() -> APIRouter:
    ensure_tables()
    router = APIRouter(prefix="/api/selfimprove", tags=["selfimprove"],
                       dependencies=[Depends(require_human_admin)])
    store = get_store()

    def _guard(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except InstructionError as exc:
            raise HTTPException(409, str(exc))

    @router.get("/instructions")
    async def get_instructions(track: str = DEFAULT_TRACK):
        return {"track": store.get_track(track), "versions": store.list_versions(track),
                "evals_running": sorted(k for k, t in _running_evals.items() if not t.done())}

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
        return _guard(store.promote, version_id, force=req.force)

    @router.post("/instructions/versions/{version_id}/reject")
    async def reject(version_id: str):
        return _guard(store.reject, version_id)

    @router.post("/instructions/versions/{version_id}/rollback")
    async def rollback(version_id: str):
        return _guard(store.rollback, version_id)

    @router.post("/instructions/disable")
    async def disable(track: str = DEFAULT_TRACK):
        return store.disable_live(track)

    @router.post("/instructions/flags")
    async def set_flags(req: FlagsRequest, track: str = DEFAULT_TRACK):
        return store.set_flags(track, pinned=req.pinned, enabled=req.enabled)

    @router.get("/evals/cases")
    async def list_cases():
        return {"cases": [c.__dict__ for c in evals_mod.load_cases()]}

    return router
