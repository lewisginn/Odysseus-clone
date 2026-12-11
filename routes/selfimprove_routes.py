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
from typing import Any, Dict, List, Optional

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
from src.selfimprove.proposals import EFFORTS, KINDS, ProposalError, get_proposal_store
from src.selfimprove.service import evaluate_version, run_deep_dive, run_research, run_rewrite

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


class ProposalRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    summary: str = Field("", max_length=8000)
    plan: str = Field("", max_length=30000)
    files: list = Field(default_factory=list, max_length=40)
    risks: str = Field("", max_length=4000)
    effort: str = Field("M", pattern="^(S|M|L)$")
    kind: str = Field("skill", pattern="^(skill|mcp|config|core)$")


class ProposalPatch(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=200)
    summary: Optional[str] = Field(None, max_length=8000)
    plan: Optional[str] = Field(None, max_length=30000)
    files: Optional[list] = Field(None, max_length=40)
    risks: Optional[str] = Field(None, max_length=4000)
    effort: Optional[str] = Field(None, pattern="^(S|M|L)$")
    kind: Optional[str] = Field(None, pattern="^(skill|mcp|config|core)$")


class ResearchRequest(BaseModel):
    focus: Optional[str] = Field(default=None, max_length=300)
    deep: bool = False   # one multi-round DeepResearcher run instead of search snippets


class QueueRunRequest(BaseModel):
    max_items: Optional[int] = Field(default=None, ge=1, le=50)


class BgModelRequest(BaseModel):
    endpoint_url: str = Field("", max_length=500)
    model: str = Field("", max_length=200)


class ResearchOptionsRequest(BaseModel):
    fetch_pages: Optional[bool] = None


class EvalCaseRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=4000)
    checks: List[Dict[str, Any]] = Field(default_factory=list, max_length=20)
    rubric: str = Field("", max_length=2000)


class EnabledRequest(BaseModel):
    enabled: bool


class MergeRequest(BaseModel):
    head: str = Field(..., min_length=40, max_length=40)


class ReorderRequest(BaseModel):
    ids: list = Field(default_factory=list, max_length=500)


class PauseRequest(BaseModel):
    paused: bool


class HoldRequest(BaseModel):
    held: bool


class FlagsRequest(BaseModel):
    pinned: Optional[bool] = None
    enabled: Optional[bool] = None


# version_id -> asyncio.Task for evals in flight (one per version).
_running_evals: Dict[str, asyncio.Task] = {}


_rewrite_task: Optional[asyncio.Task] = None
_research_task: Optional[asyncio.Task] = None
_queue_task: Optional[asyncio.Task] = None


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

    # -- integration branch -> running branch (explicit, reviewed) -----------
    @router.get("/integration")
    async def integration_status():
        from src.selfimprove import integration
        return await asyncio.to_thread(integration.status)

    @router.get("/integration/diff")
    async def integration_diff():
        from src.selfimprove import integration
        return await asyncio.to_thread(integration.diff)

    @router.post("/integration/merge")
    async def integration_merge(req: MergeRequest):
        from src.selfimprove import integration
        try:
            return await asyncio.to_thread(integration.merge, req.head)
        except integration.IntegrationError as exc:
            raise HTTPException(409, str(exc))

    # -- background-worker model (milestone 7) ------------------------------
    @router.get("/settings")
    async def get_settings():
        from src.selfimprove import bgmodel, research
        return {**bgmodel.all_config(), "research": research.get_options()}

    @router.put("/settings/research")
    async def put_research_options(req: ResearchOptionsRequest):
        from src.selfimprove import research
        return {"research": research.set_options(fetch_pages=req.fetch_pages)}

    @router.put("/settings/bg-model/jobs/{job}")
    async def put_job_model(job: str, req: BgModelRequest):
        from src.selfimprove import bgmodel
        try:
            return {"job": job, "config": bgmodel.set_job_config(job, req.endpoint_url, req.model)}
        except bgmodel.BgModelError as exc:
            raise HTTPException(400, str(exc))

    @router.put("/settings/bg-model")
    async def put_bg_model(req: BgModelRequest):
        from src.selfimprove import bgmodel
        try:
            return {"bg_model": bgmodel.set_config(req.endpoint_url, req.model)}
        except bgmodel.BgModelError as exc:
            raise HTTPException(400, str(exc))

    @router.post("/settings/bg-model/test")
    async def test_bg_model(req: Optional[BgModelRequest] = None):
        from src.selfimprove import bgmodel
        try:
            if req and (req.endpoint_url or req.model):
                return await bgmodel.test_connection(req.endpoint_url, req.model)
            return await bgmodel.test_connection()
        except bgmodel.BgModelError as exc:
            raise HTTPException(400, str(exc))

    @router.get("/activity/digest")
    async def activity_digest(since_id: int = 0):
        from src.selfimprove import integration
        out = activity.digest(since_id)
        try:
            st = await asyncio.to_thread(integration.status)
            out["ready_to_merge"] = len(st.get("commits") or []) if st.get("available") else 0
        except Exception:
            out["ready_to_merge"] = 0
        return out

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

    # -- eval case editor -----------------------------------------------------
    @router.get("/evals/editor")
    async def editor_cases():
        return {"cases": evals_mod.list_cases_detailed(), "file": evals_mod.editor_path()}

    @router.put("/evals/editor/{case_id}")
    async def editor_save(case_id: str, req: EvalCaseRequest):
        try:
            case = evals_mod.save_case({"id": case_id, **req.model_dump()})
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        activity.log("evals.case_saved", f"Eval case saved: {case_id}")
        return {"case": case}

    @router.delete("/evals/editor/{case_id}")
    async def editor_delete(case_id: str):
        try:
            evals_mod.delete_case(case_id)
        except KeyError:
            raise HTTPException(404, "No editor case with that id")
        activity.log("evals.case_deleted", f"Eval case removed: {case_id}")
        return {"ok": True}

    @router.post("/evals/editor/{case_id}/enabled")
    async def editor_enable(case_id: str, req: EnabledRequest):
        try:
            evals_mod.set_case_enabled(case_id, req.enabled)
        except KeyError:
            raise HTTPException(404, "Only bundled cases can be switched off; delete your own instead")
        activity.log("evals.case_toggled", f"Eval case {case_id} {'on' if req.enabled else 'off'}")
        return {"ok": True}

    # -- proposals and queue (milestone 4) ---------------------------------
    pstore = get_proposal_store()
    try:
        # A restart mid-item leaves it 'running': fail it so the queue moves on.
        if pstore.recover_interrupted():
            activity.log("queue.recovered", "Marked items interrupted by a restart as failed")
    except Exception:
        logger.exception("Could not recover interrupted queue items")
    try:
        # ...and check the git settings it may have left changed, then drop its worktree.
        from src.selfimprove.runner import recover_after_restart
        found = recover_after_restart()
        if found["worktrees"]:
            activity.log("queue.recovered", f"Removed {len(found['worktrees'])} leftover worktree(s)",
                         detail=found)
    except Exception:
        logger.exception("Could not check git settings after a restart")

    def _p(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ProposalError as exc:
            raise HTTPException(exc.status_code, str(exc))

    @router.get("/proposals")
    async def list_proposals(status: Optional[str] = None):
        return {"proposals": pstore.list(status), "kinds": list(KINDS), "efforts": list(EFFORTS),
                "research_running": bool(_research_task and not _research_task.done())}

    @router.post("/research/run")
    async def start_research(req: Optional[ResearchRequest] = None):
        global _research_task
        if _research_task and not _research_task.done():
            return {"status": "running"}
        focus = (req.focus if req else None) or None
        deep = bool(req and req.deep)

        async def _run():
            try:
                result = await (run_deep_dive(focus=focus) if deep else run_research(focus=focus))
                logger.info("Manual %s: %s", "deep dive" if deep else "research cycle",
                            result.get("status"))
            except Exception:
                logger.exception("Manual research cycle failed")
                activity.log("research.error", "Research cycle crashed; see server log")

        _research_task = asyncio.create_task(_run())
        return {"status": "started"}

    @router.post("/proposals")
    async def create_proposal(req: ProposalRequest):
        return _p(pstore.create, title=req.title, summary=req.summary, plan=req.plan,
                  files=[str(f) for f in req.files], risks=req.risks, effort=req.effort,
                  kind=req.kind, source="manual")

    @router.get("/proposals/{pid}")
    async def get_proposal(pid: str):
        return _p(pstore.get, pid)

    @router.patch("/proposals/{pid}")
    async def edit_proposal(pid: str, req: ProposalPatch):
        fields = {k: v for k, v in req.model_dump().items() if v is not None}
        if "files" in fields:
            fields["files"] = [str(f) for f in fields["files"]]
        return _p(pstore.update, pid, **fields)

    @router.post("/proposals/{pid}/approve")
    async def approve_proposal(pid: str):
        return _p(pstore.approve, pid)

    @router.post("/proposals/{pid}/reject")
    async def reject_proposal(pid: str):
        return _p(pstore.reject, pid)

    @router.post("/proposals/{pid}/retry")
    async def retry_proposal(pid: str):
        return _p(pstore.requeue, pid)

    @router.delete("/proposals/{pid}")
    async def delete_proposal(pid: str):
        _p(pstore.delete, pid)
        return {"deleted": pid}

    @router.get("/queue")
    async def get_queue():
        from src.selfimprove.runner import runner_busy
        history = pstore.list("done,failed")[:30]
        from src.selfimprove import sandbox
        try:
            box = await asyncio.to_thread(sandbox.status)
        except ValueError as exc:            # a bad ODYSSEUS_SELFIMPROVE_SANDBOX value
            box = {"backend": "invalid", "image": "", "ready": False, "problem": str(exc)}
        return {"paused": pstore.paused(), "items": pstore.queue(), "history": history,
                "runner_busy": runner_busy() or bool(_queue_task and not _queue_task.done()),
                "sandbox": box}

    @router.post("/queue/run")
    async def start_queue(req: Optional[QueueRunRequest] = None):
        global _queue_task
        from src.selfimprove.runner import run_queue, runner_busy
        if runner_busy() or (_queue_task and not _queue_task.done()):
            return {"status": "running"}
        if pstore.paused():
            raise HTTPException(409, "The queue is paused; resume it first")
        max_items = req.max_items if req else None

        async def _run():
            try:
                await run_queue(max_items=max_items)
            except Exception:
                logger.exception("Queue runner crashed")
                activity.log("queue.error", "Queue runner crashed; see server log")

        _queue_task = asyncio.create_task(_run())
        return {"status": "started"}

    @router.post("/queue/reorder")
    async def reorder_queue(req: ReorderRequest):
        return {"items": pstore.reorder([str(i) for i in req.ids])}

    @router.post("/queue/pause")
    async def pause_queue(req: PauseRequest):
        pstore.set_paused(req.paused)
        return {"paused": pstore.paused()}

    @router.post("/queue/{pid}/hold")
    async def hold_item(pid: str, req: HoldRequest):
        return _p(pstore.set_held, pid, req.held)

    outer.include_router(router)
    return outer
