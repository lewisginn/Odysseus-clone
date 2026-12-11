"""Per-message feedback that drives instruction rewrites (FORK_NOTES.md, milestone 3)."""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from core.database import ChatMessage, Session as ChatSession, SessionLocal
from src.selfimprove.models import MessageFeedback

MAX_NOTE_CHARS = 1000
EXCERPT_CHARS = 1200


class FeedbackError(ValueError):
    pass


class FeedbackStore:
    def __init__(self, session_factory=SessionLocal):
        self._session_factory = session_factory

    def record(self, message_id: str, rating: int, note: str = "", user: str = "") -> Dict[str, Any]:
        """Upsert one user's rating of one assistant message.

        ``user`` is the authenticated username ("" in single-user/auth-off
        modes). A user may only rate messages in sessions they own; legacy
        sessions with no owner are open to everyone.
        """
        if rating not in (1, -1):
            raise FeedbackError("rating must be 1 or -1")
        note = (note or "").strip()[:MAX_NOTE_CHARS]
        db = self._session_factory()
        try:
            msg = db.get(ChatMessage, message_id)
            if msg is None:
                raise FeedbackError("Unknown message")
            if msg.role != "assistant":
                raise FeedbackError("Only assistant messages can be rated")
            sess = db.get(ChatSession, msg.session_id)
            if user and sess is not None and sess.owner and sess.owner != user:
                raise FeedbackError("Unknown message")  # do not reveal other users' ids
            row = (db.query(MessageFeedback)
                   .filter(MessageFeedback.message_id == message_id,
                           MessageFeedback.owner == (user or ""))
                   .first())
            if row is None:
                row = MessageFeedback(id=uuid.uuid4().hex, message_id=message_id,
                                      session_id=msg.session_id, owner=user or "")
                db.add(row)
            # A changed rating is new information: make it usable again.
            if row.rating != rating or (row.note or "") != note:
                row.consumed_by = None
            row.rating = rating
            row.note = note
            db.commit()
            return {"id": row.id, "message_id": message_id, "rating": rating, "note": note}
        finally:
            db.close()

    def clear(self, message_id: str, user: str = "") -> bool:
        db = self._session_factory()
        try:
            n = (db.query(MessageFeedback)
                 .filter(MessageFeedback.message_id == message_id,
                         MessageFeedback.owner == (user or ""))
                 .delete())
            db.commit()
            return bool(n)
        finally:
            db.close()

    def ratings_for(self, message_ids: List[str], user: str = "") -> Dict[str, int]:
        if not message_ids:
            return {}
        db = self._session_factory()
        try:
            rows = (db.query(MessageFeedback.message_id, MessageFeedback.rating)
                    .filter(MessageFeedback.message_id.in_(message_ids[:500]),
                            MessageFeedback.owner == (user or ""))
                    .all())
            return {m: r for m, r in rows}
        finally:
            db.close()

    def pending(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Unconsumed feedback, newest first, with the exchange it rates."""
        db = self._session_factory()
        try:
            rows = (db.query(MessageFeedback)
                    .filter(MessageFeedback.consumed_by.is_(None))
                    .order_by(MessageFeedback.created_at.desc())
                    .limit(limit).all())
            out = []
            for r in rows:
                msg = db.get(ChatMessage, r.message_id)
                if msg is None:
                    continue
                prompt = (db.query(ChatMessage)
                          .filter(ChatMessage.session_id == msg.session_id,
                                  ChatMessage.role == "user",
                                  ChatMessage.timestamp <= msg.timestamp)
                          .order_by(ChatMessage.timestamp.desc())
                          .first())
                out.append({
                    "id": r.id, "rating": r.rating, "note": r.note, "owner": r.owner or "",
                    "prompt": (prompt.content if prompt else "")[:EXCERPT_CHARS],
                    "reply": (msg.content or "")[:EXCERPT_CHARS],
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                })
            return out
        finally:
            db.close()

    def counts(self) -> Dict[str, int]:
        db = self._session_factory()
        try:
            q = db.query(MessageFeedback).filter(MessageFeedback.consumed_by.is_(None))
            return {"pending_up": q.filter(MessageFeedback.rating == 1).count(),
                    "pending_down": q.filter(MessageFeedback.rating == -1).count()}
        finally:
            db.close()

    def mark_consumed(self, feedback_ids: List[str], by: str) -> None:
        if not feedback_ids:
            return
        db = self._session_factory()
        try:
            (db.query(MessageFeedback)
             .filter(MessageFeedback.id.in_(feedback_ids))
             .update({MessageFeedback.consumed_by: by}, synchronize_session=False))
            db.commit()
        finally:
            db.close()


_store: Optional[FeedbackStore] = None


def get_feedback_store() -> FeedbackStore:
    global _store
    if _store is None:
        _store = FeedbackStore()
    return _store
