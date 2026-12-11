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


def set_session_factory(factory) -> None:
    """Tests point the log at their own database."""
    global _session_factory
    _session_factory = factory


def log(kind: str, summary: str, ref_id: Optional[str] = None,
        detail: Optional[Dict[str, Any]] = None) -> None:
    try:
        db = _session_factory()
        try:
            db.add(ActivityEvent(kind=kind, ref_id=ref_id, summary=str(summary)[:2000],
                                 detail_json=json.dumps(detail, default=str) if detail else None))
            db.commit()
        finally:
            db.close()
    except Exception:
        logger.exception("activity log write failed (%s)", kind)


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
