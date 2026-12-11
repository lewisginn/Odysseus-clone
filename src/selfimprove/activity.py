"""Append-only activity log for the self-improvement system (FORK_NOTES.md).

Everything that happens while the user is away is recorded here: rewrite
cycles, promotions, research runs, proposals and queue items. Logging never
raises: a log failure must not break the operation it describes.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from core.database import SessionLocal
from src.selfimprove.models import ActivityEvent

logger = logging.getLogger(__name__)
_session_factory = SessionLocal

KEEP_EVENTS = 20_000      # the log keeps this many newest events
PRUNE_EVERY = 500         # writes between prune passes
_writes = 0


def set_session_factory(factory) -> None:
    """Tests point the log at their own database."""
    global _session_factory
    _session_factory = factory


def log(kind: str, summary: str, ref_id: Optional[str] = None,
        detail: Optional[Dict[str, Any]] = None) -> None:
    global _writes
    try:
        db = _session_factory()
        try:
            db.add(ActivityEvent(kind=kind, ref_id=ref_id, summary=str(summary)[:2000],
                                 detail_json=json.dumps(detail, default=str) if detail else None))
            db.commit()
            _writes += 1
            if _writes % PRUNE_EVERY == 0:
                prune(db)
        finally:
            db.close()
    except Exception:
        logger.exception("activity log write failed (%s)", kind)


def prune(db=None, keep: Optional[int] = None) -> int:
    """Delete all but the newest ``keep`` events. Returns how many went."""
    keep = KEEP_EVENTS if keep is None else keep
    own = db is None
    db = db or _session_factory()
    try:
        from sqlalchemy import func
        newest = db.query(func.max(ActivityEvent.id)).scalar()
        if not newest or newest <= keep:
            return 0
        n = (db.query(ActivityEvent).filter(ActivityEvent.id <= newest - keep)
             .delete(synchronize_session=False))
        db.commit()
        return n
    finally:
        if own:
            db.close()


def recent(limit: int = 100, kind_prefix: Optional[str] = None,
           before_id: Optional[int] = None) -> List[Dict[str, Any]]:
    db = _session_factory()
    try:
        q = db.query(ActivityEvent)
        if kind_prefix:
            q = q.filter(ActivityEvent.kind.like(f"{kind_prefix}%"))
        if before_id:
            q = q.filter(ActivityEvent.id < before_id)
        rows = q.order_by(ActivityEvent.id.desc()).limit(max(1, min(limit, 500))).all()
        return [{
            "id": r.id, "kind": r.kind, "ref_id": r.ref_id, "summary": r.summary,
            "detail": json.loads(r.detail_json) if r.detail_json else None,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        } for r in rows]
    finally:
        db.close()


# -- "while you were away" digest ---------------------------------------------
# What happened since the event id the UI last showed you, grouped into the
# few things worth knowing on return. Anything needing a look is listed too.

DIGEST_GROUPS = {
    "drafted": ("proposal.created", "New research proposal"),
    "merged": ("queue.item_done", None),
    "failed": ("queue.item_failed", None),
    "promoted": ("rewrite.promoted", None),
    "rewrite_candidates": ("rewrite.candidate", None),
}
ATTENTION_KINDS = ("queue.item_failed", "queue.gate.git_safety", "queue.gate.integrity",
                   "research.error", "rewrite.error", "queue.error")


def digest(since_id: int = 0, attention_limit: int = 5) -> Dict[str, Any]:
    db = _session_factory()
    try:
        latest = db.query(ActivityEvent.id).order_by(ActivityEvent.id.desc()).first()
        latest_id = latest[0] if latest else 0
        rows = (db.query(ActivityEvent.id, ActivityEvent.kind, ActivityEvent.summary, ActivityEvent.ref_id)
                .filter(ActivityEvent.id > max(0, int(since_id)))
                .order_by(ActivityEvent.id.desc()).limit(5000).all())
    finally:
        db.close()
    counts = {k: 0 for k in DIGEST_GROUPS}
    attention = []
    for rid, kind, summary, ref in rows:
        for group, (want, prefix) in DIGEST_GROUPS.items():
            if kind == want and (prefix is None or (summary or "").startswith(prefix)):
                counts[group] += 1
        if kind in ATTENTION_KINDS and len(attention) < attention_limit:
            attention.append({"id": rid, "kind": kind, "summary": summary, "ref_id": ref})
    return {"since_id": int(since_id), "latest_id": latest_id, "events": len(rows),
            "counts": counts, "attention": attention}
