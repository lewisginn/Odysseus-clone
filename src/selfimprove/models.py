"""Fork-owned tables for self-improvement (FORK_NOTES.md).

These share upstream's ``Base`` and engine, but they are created by
``ensure_tables()`` rather than upstream's ``init_db()``, so no upstream file
has to know about them.
"""

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text

from core.database import Base, TimestampMixin, engine, utcnow_naive


class InstructionTrack(TimestampMixin, Base):
    """A named instruction layer the assistant may refine (default: "assistant")."""

    __tablename__ = "fork_instruction_tracks"

    name = Column(String, primary_key=True)
    live_version_id = Column(String, nullable=True)
    # Pinned: no automatic (feedback/background) promotion. Manual changes and
    # rollbacks still work.
    pinned = Column(Boolean, default=False, nullable=False)
    enabled = Column(Boolean, default=True, nullable=False)


class InstructionVersion(TimestampMixin, Base):
    """One immutable version of a track's text."""

    __tablename__ = "fork_instruction_versions"

    id = Column(String, primary_key=True)
    track = Column(String, ForeignKey("fork_instruction_tracks.name", ondelete="CASCADE"),
                   nullable=False, index=True)
    number = Column(Integer, nullable=False)
    parent_id = Column(String, nullable=True)
    text = Column(Text, nullable=False, default="")
    diff = Column(Text, nullable=False, default="")       # unified diff vs parent
    rationale = Column(Text, nullable=False, default="")
    source = Column(String, nullable=False, default="manual")  # manual|feedback|background
    # candidate -> live | rejected; live -> retired when replaced.
    status = Column(String, nullable=False, default="candidate", index=True)
    eval_json = Column(Text, nullable=True)                # last eval report (JSON)


class MessageFeedback(TimestampMixin, Base):
    """Thumbs up/down (+ optional note) on one assistant message, per user."""

    __tablename__ = "fork_message_feedback"

    id = Column(String, primary_key=True)
    message_id = Column(String, nullable=False, index=True)
    session_id = Column(String, nullable=True, index=True)
    owner = Column(String, nullable=False, default="", index=True)
    rating = Column(Integer, nullable=False)              # +1 / -1
    note = Column(Text, nullable=False, default="")
    # Set once a rewrite cycle has used this item, so it is not reused.
    consumed_by = Column(String, nullable=True, index=True)


class ActivityEvent(Base):
    """Append-only log of what the self-improvement system did and why."""

    __tablename__ = "fork_activity"

    id = Column(Integer, primary_key=True, autoincrement=True)
    created_at = Column(DateTime, default=utcnow_naive, nullable=False, index=True)
    kind = Column(String, nullable=False, index=True)     # e.g. rewrite.promoted
    ref_id = Column(String, nullable=True, index=True)
    summary = Column(Text, nullable=False, default="")
    detail_json = Column(Text, nullable=True)


FORK_TABLES = [InstructionTrack.__table__, InstructionVersion.__table__,
               MessageFeedback.__table__, ActivityEvent.__table__]


def ensure_tables(bind=None) -> None:
    Base.metadata.create_all(bind=bind or engine, tables=FORK_TABLES)
