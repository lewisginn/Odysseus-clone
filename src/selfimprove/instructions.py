"""Versioned instruction layer the assistant can refine (FORK_NOTES.md, milestone 2).

The layer is one block of text per track, injected ahead of the preset system
prompt on every chat and agent turn (see ``apply_live_instructions``). It never
edits user presets. An empty or missing live version injects nothing, so a fresh
install behaves exactly like upstream.

Promotion rules:
- Only a ``candidate`` can be promoted, and only with a passing eval report.
  A manual candidate can skip the eval with ``force=True``, because the user
  wrote it. Automatic sources (feedback, background) can never skip it.
- A pinned track refuses automatic promotions. Manual promotion and rollback
  still work.
- Rollback makes any previously live (``retired``) version live again. It needs
  no eval, because that version already passed one.
"""

from __future__ import annotations

import difflib
import json
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from core.database import SessionLocal
from src.selfimprove.models import InstructionTrack, InstructionVersion

DEFAULT_TRACK = "assistant"
AUTOMATIC_SOURCES = {"feedback", "background"}
SOURCES = {"manual"} | AUTOMATIC_SOURCES
MAX_TEXT_CHARS = 20_000

_cache_lock = threading.Lock()
_live_cache: Dict[str, tuple] = {}  # track -> (expires_at, text)
_CACHE_TTL = 5.0


class InstructionError(ValueError):
    """A request the store refuses (bad state, failed gate, pinned track)."""


def _invalidate(track: str) -> None:
    with _cache_lock:
        _live_cache.pop(track, None)


def _unified_diff(old: str, new: str, old_label: str, new_label: str) -> str:
    # One diff line per output line, even when a text lacks a trailing newline.
    return "\n".join(difflib.unified_diff(
        old.splitlines(), new.splitlines(),
        fromfile=old_label, tofile=new_label, lineterm="",
    ))


def _version_dict(v: InstructionVersion, live_id: Optional[str] = None) -> Dict[str, Any]:
    return {
        "id": v.id,
        "track": v.track,
        "number": v.number,
        "parent_id": v.parent_id,
        "text": v.text,
        "diff": v.diff,
        "rationale": v.rationale,
        "source": v.source,
        "status": v.status,
        "is_live": v.id == live_id,
        "eval": json.loads(v.eval_json) if v.eval_json else None,
        "created_at": v.created_at.isoformat() if v.created_at else None,
    }


def _track_dict(t: InstructionTrack) -> Dict[str, Any]:
    return {"name": t.name, "live_version_id": t.live_version_id,
            "pinned": bool(t.pinned), "enabled": bool(t.enabled)}


class InstructionStore:
    def __init__(self, session_factory=SessionLocal):
        self._session_factory = session_factory

    # -- helpers -----------------------------------------------------------

    def _track(self, db, name: str, create: bool = True) -> Optional[InstructionTrack]:
        t = db.get(InstructionTrack, name)
        if t is None and create:
            t = InstructionTrack(name=name, pinned=False, enabled=True)
            db.add(t)
            db.flush()
        return t

    def _version(self, db, version_id: str) -> InstructionVersion:
        v = db.get(InstructionVersion, version_id)
        if v is None:
            raise InstructionError(f"Unknown version {version_id}")
        return v

    # -- reads -------------------------------------------------------------

    def live_text(self, track: str = DEFAULT_TRACK) -> str:
        now = time.monotonic()
        with _cache_lock:
            hit = _live_cache.get(track)
            if hit and hit[0] > now:
                return hit[1]
        db = self._session_factory()
        try:
            t = self._track(db, track, create=False)
            text = ""
            if t is not None and t.enabled and t.live_version_id:
                v = db.get(InstructionVersion, t.live_version_id)
                text = (v.text or "").strip() if v else ""
        finally:
            db.close()
        with _cache_lock:
            _live_cache[track] = (now + _CACHE_TTL, text)
        return text

    def get_track(self, track: str = DEFAULT_TRACK) -> Dict[str, Any]:
        db = self._session_factory()
        try:
            t = self._track(db, track)
            db.commit()
            return _track_dict(t)
        finally:
            db.close()

    def list_versions(self, track: str = DEFAULT_TRACK) -> List[Dict[str, Any]]:
        db = self._session_factory()
        try:
            t = self._track(db, track, create=False)
            live_id = t.live_version_id if t else None
            rows = (db.query(InstructionVersion)
                    .filter(InstructionVersion.track == track)
                    .order_by(InstructionVersion.number.desc()).all())
            return [_version_dict(v, live_id) for v in rows]
        finally:
            db.close()

    def get_version(self, version_id: str) -> Dict[str, Any]:
        db = self._session_factory()
        try:
            v = self._version(db, version_id)
            t = self._track(db, v.track, create=False)
            return _version_dict(v, t.live_version_id if t else None)
        finally:
            db.close()

    def diff_between(self, from_id: Optional[str], to_id: str) -> str:
        db = self._session_factory()
        try:
            to_v = self._version(db, to_id)
            if from_id:
                from_v = self._version(db, from_id)
                return _unified_diff(from_v.text, to_v.text, f"v{from_v.number}", f"v{to_v.number}")
            return to_v.diff
        finally:
            db.close()

    # -- writes ------------------------------------------------------------

    def create_candidate(self, text: str, rationale: str = "", source: str = "manual",
                         track: str = DEFAULT_TRACK) -> Dict[str, Any]:
        if source not in SOURCES:
            raise InstructionError(f"source must be one of {sorted(SOURCES)}")
        text = (text or "").strip()
        if len(text) > MAX_TEXT_CHARS:
            raise InstructionError(f"Instruction text exceeds {MAX_TEXT_CHARS} characters")
        db = self._session_factory()
        try:
            t = self._track(db, track)
            parent = db.get(InstructionVersion, t.live_version_id) if t.live_version_id else None
            parent_text = parent.text if parent else ""
            if parent is not None and parent_text.strip() == text:
                raise InstructionError("Candidate is identical to the live version")
            last = (db.query(InstructionVersion.number)
                    .filter(InstructionVersion.track == track)
                    .order_by(InstructionVersion.number.desc()).first())
            number = (last[0] if last else 0) + 1
            v = InstructionVersion(
                id=uuid.uuid4().hex, track=track, number=number,
                parent_id=parent.id if parent else None, text=text,
                diff=_unified_diff(parent_text, text,
                                   f"v{parent.number}" if parent else "empty", f"v{number}"),
                rationale=(rationale or "").strip()[:4000], source=source, status="candidate",
            )
            db.add(v)
            db.commit()
            return _version_dict(v, t.live_version_id)
        finally:
            db.close()

    def record_eval(self, version_id: str, report: Dict[str, Any]) -> Dict[str, Any]:
        db = self._session_factory()
        try:
            v = self._version(db, version_id)
            v.eval_json = json.dumps(report)
            db.commit()
            t = self._track(db, v.track, create=False)
            return _version_dict(v, t.live_version_id if t else None)
        finally:
            db.close()

    def promote(self, version_id: str, *, force: bool = False,
                only_if_based_on_live: bool = False) -> Dict[str, Any]:
        db = self._session_factory()
        track = None
        try:
            v = self._version(db, version_id)
            track = v.track
            if v.status != "candidate":
                raise InstructionError(f"Only candidates can be promoted (status: {v.status})")
            t = self._track(db, v.track)
            automatic = v.source in AUTOMATIC_SOURCES
            if automatic and t.pinned:
                raise InstructionError("Track is pinned: automatic rewrites are blocked")
            if only_if_based_on_live and v.parent_id != t.live_version_id:
                # Drafted against instructions that are no longer live (the owner
                # rolled back or promoted something else meanwhile): promoting it
                # unattended would silently undo their change.
                raise InstructionError("Live instructions changed since this draft was written")
            report = json.loads(v.eval_json) if v.eval_json else None
            passed = bool(report and report.get("passed"))
            if not passed and (automatic or not force):
                raise InstructionError("Candidate has no passing eval report")
            self._make_live(db, t, v)
            db.commit()
            return _version_dict(v, t.live_version_id)
        finally:
            db.close()
            if track:
                _invalidate(track)

    def reject(self, version_id: str) -> Dict[str, Any]:
        db = self._session_factory()
        try:
            v = self._version(db, version_id)
            if v.status != "candidate":
                raise InstructionError(f"Only candidates can be rejected (status: {v.status})")
            v.status = "rejected"
            db.commit()
            t = self._track(db, v.track, create=False)
            return _version_dict(v, t.live_version_id if t else None)
        finally:
            db.close()

    def rollback(self, version_id: str) -> Dict[str, Any]:
        db = self._session_factory()
        track = None
        try:
            v = self._version(db, version_id)
            track = v.track
            if v.status not in ("retired", "live"):
                raise InstructionError("Only a previously live version can be rolled back to")
            t = self._track(db, v.track)
            self._make_live(db, t, v)
            db.commit()
            return _version_dict(v, t.live_version_id)
        finally:
            db.close()
            if track:
                _invalidate(track)

    def disable_live(self, track: str = DEFAULT_TRACK) -> Dict[str, Any]:
        """Roll back to "no instructions": the upstream baseline."""
        db = self._session_factory()
        try:
            t = self._track(db, track)
            if t.live_version_id:
                old = db.get(InstructionVersion, t.live_version_id)
                if old is not None:
                    old.status = "retired"
            t.live_version_id = None
            db.commit()
            return _track_dict(t)
        finally:
            db.close()
            _invalidate(track)

    def set_flags(self, track: str = DEFAULT_TRACK, *, pinned: Optional[bool] = None,
                  enabled: Optional[bool] = None) -> Dict[str, Any]:
        db = self._session_factory()
        try:
            t = self._track(db, track)
            if pinned is not None:
                t.pinned = bool(pinned)
            if enabled is not None:
                t.enabled = bool(enabled)
            db.commit()
            return _track_dict(t)
        finally:
            db.close()
            _invalidate(track)

    @staticmethod
    def _make_live(db, t: InstructionTrack, v: InstructionVersion) -> None:
        if t.live_version_id and t.live_version_id != v.id:
            old = db.get(InstructionVersion, t.live_version_id)
            if old is not None:
                old.status = "retired"
        v.status = "live"
        t.live_version_id = v.id


_store: Optional[InstructionStore] = None


def get_store() -> InstructionStore:
    global _store
    if _store is None:
        _store = InstructionStore()
    return _store


def apply_live_instructions(system_prompt: Optional[str],
                            track: str = DEFAULT_TRACK) -> Optional[str]:
    """Chat/agent hook: put the live instruction layer ahead of the preset prompt.

    Fails open. A storage error must never break chat, so it returns the prompt
    unchanged.
    """
    try:
        layer = get_store().live_text(track)
    except Exception:
        return system_prompt
    if not layer:
        return system_prompt
    return f"{layer}\n\n{system_prompt}" if system_prompt else layer
