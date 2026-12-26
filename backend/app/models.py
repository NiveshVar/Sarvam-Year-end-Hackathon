"""SQLAlchemy ORM models for Shift Fixer."""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.config import utcnow_naive
from backend.app.db import Base


class AbsenceStatus(str, Enum):
    REQUESTED = "requested"
    REPORTED = "reported"
    NEEDS_CLARIFICATION = "needs_clarification"
    LEAVE_APPROVED = "leave_approved"
    REJECTED = "rejected"
    PLANNING = "planning"
    AWAITING_PLAN_APPROVAL = "awaiting_plan_approval"
    CALLING = "calling"
    ASKING = "asking"
    ACCEPTED = "accepted"
    AWAITING_APPROVAL = "awaiting_approval"
    NEEDS_DECISION = "needs_decision"
    CONFIRMED = "confirmed"
    UNCOVERED = "uncovered"
    GRANTED_WITHOUT_COVER = "granted_without_cover"
    UNFILLED = "unfilled"
    CANCELLED = "cancelled"


class CoverRequestStatus(str, Enum):
    PROPOSED = "proposed"
    CALLING = "calling"
    PENDING = "pending"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class CancellationReason(str, Enum):
    PARTNER_DECLINED = "partner_declined"
    PARTNER_EXPIRED = "partner_expired"
    SUPERSEDED = "superseded"
    ABSENCE_CANCELLED = "absence_cancelled"


# Many-to-many join table between Worker and Machine skills
worker_skills = Table(
    "worker_skills",
    Base.metadata,
    Column("worker_id", Integer, ForeignKey("workers.id", ondelete="CASCADE"), primary_key=True),
    Column("machine_id", String(64), ForeignKey("machines.id", ondelete="CASCADE"), primary_key=True),
)


class Machine(Base):
    __tablename__ = "machines"

    # Language-neutral ID (e.g. "ring_frame_1")
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    staff_required: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class Shift(Base):
    __tablename__ = "shifts"

    # Language-neutral ID (e.g. "morning", "afternoon", "night")
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    start_time: Mapped[str] = mapped_column(String(5), nullable=False)  # HH:MM
    end_time: Mapped[str] = mapped_column(String(5), nullable=False)    # HH:MM (<= start means overnight)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class Worker(Base):
    __tablename__ = "workers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    phone: Mapped[str] = mapped_column(String(32), nullable=False)
    language: Mapped[str] = mapped_column(String(16), nullable=False, default="ta")
    has_smartphone: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    pin_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    ready_for_calls: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    skills: Mapped[list[Machine]] = relationship("Machine", secondary=worker_skills, lazy="selectin")
    portal_links: Mapped[list[WorkerPortalLink]] = relationship(
        "WorkerPortalLink", back_populates="worker", cascade="all, delete-orphan"
    )

    @property
    def skill_ids(self) -> set[str]:
        return {m.id for m in self.skills}


class WorkerPortalLink(Base):
    """Expiring, revocable capability link for a worker's 'My shift' page."""

    __tablename__ = "worker_portal_links"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    worker_id: Mapped[int] = mapped_column(Integer, ForeignKey("workers.id", ondelete="CASCADE"), nullable=False, index=True)
    token: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_naive)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    worker: Mapped[Worker] = relationship("Worker", back_populates="portal_links")

    def is_valid(self, now: datetime | None = None) -> bool:
        ref = now or utcnow_naive()
        return self.revoked_at is None and self.expires_at > ref


class Assignment(Base):
    __tablename__ = "assignments"
    __table_args__ = (
        UniqueConstraint("date", "shift_id", "machine_id", "worker_id", name="uq_assignment_slot"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    shift_id: Mapped[str] = mapped_column(String(64), ForeignKey("shifts.id", ondelete="RESTRICT"), nullable=False, index=True)
    machine_id: Mapped[str] = mapped_column(String(64), ForeignKey("machines.id", ondelete="RESTRICT"), nullable=False, index=True)
    worker_id: Mapped[int] = mapped_column(Integer, ForeignKey("workers.id", ondelete="RESTRICT"), nullable=False, index=True)

    worker: Mapped[Worker] = relationship("Worker", lazy="joined")
    shift: Mapped[Shift] = relationship("Shift", lazy="joined")
    machine: Mapped[Machine] = relationship("Machine", lazy="joined")


class Absence(Base):
    __tablename__ = "absences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    worker_id: Mapped[int] = mapped_column(Integer, ForeignKey("workers.id", ondelete="RESTRICT"), nullable=False, index=True)
    date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    shift_id: Mapped[str] = mapped_column(String(64), ForeignKey("shifts.id", ondelete="RESTRICT"), nullable=False, index=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    transcript: Mapped[str | None] = mapped_column(Text, nullable=True)
    transcript_lang: Mapped[str | None] = mapped_column(String(16), nullable=True)
    transcript_translations: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)
    audio_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    audio_bytes: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    audio_mime: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=AbsenceStatus.REPORTED.value, index=True)
    last_rejection_reasons: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_naive)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_naive, onupdate=utcnow_naive)

    worker: Mapped[Worker] = relationship("Worker", lazy="joined")
    shift: Mapped[Shift] = relationship("Shift", lazy="joined")
    cover_requests: Mapped[list[CoverRequest]] = relationship(
        "CoverRequest", back_populates="absence", cascade="all, delete-orphan", order_by="CoverRequest.id"
    )


class CoverRequest(Base):
    __tablename__ = "cover_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    absence_id: Mapped[int] = mapped_column(Integer, ForeignKey("absences.id", ondelete="CASCADE"), nullable=False, index=True)
    plan_key: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # List of move dicts for the full plan this request belongs to:
    # [{"worker_id", "date", "shift_id", "from_machine_id", "to_machine_id"}]
    proposed_moves: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    worker_asked_id: Mapped[int] = mapped_column(Integer, ForeignKey("workers.id", ondelete="RESTRICT"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=CoverRequestStatus.PENDING.value, index=True)
    cancelled_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cancellation_notified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    confirmed_on_supervisor_device: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    confirmed_via_call: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    confirmed_via_voice_screen: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reply_transcript: Mapped[str | None] = mapped_column(Text, nullable=True)
    reply_audio_bytes: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    reply_audio_mime: Mapped[str | None] = mapped_column(String(64), nullable=True)
    plan_approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    token: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_naive)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    absence: Mapped[Absence] = relationship("Absence", back_populates="cover_requests")
    worker_asked: Mapped[Worker] = relationship("Worker", lazy="joined")
    calls: Mapped[list["CoverCall"]] = relationship(
        "CoverCall", back_populates="cover_request", cascade="all, delete-orphan", order_by="CoverCall.id.desc()"
    )

    def is_link_active(self, now: datetime | None = None) -> bool:
        ref = now or utcnow_naive()
        return self.revoked_at is None and self.expires_at > ref


class VoiceDraftClip(Base):
    """Stores worker voice recordings in the database (PostgreSQL BYTEA / SQLite BLOB), never on disk."""

    __tablename__ = "voice_draft_clips"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    worker_id: Mapped[int] = mapped_column(Integer, ForeignKey("workers.id", ondelete="CASCADE"), nullable=False, index=True)
    audio_bytes: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    audio_mime: Mapped[str] = mapped_column(String(64), nullable=False, default="audio/webm")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_naive)


class CoverCall(Base):
    """Tracks an outbound Sarvam Voice Agents phone call for a CoverRequest."""

    __tablename__ = "cover_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cover_request_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cover_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    attempt_id: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    phone_number: Mapped[str] = mapped_column(String(32), nullable=False)
    language_name: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="initiated")
    answer: Mapped[str | None] = mapped_column(String(16), nullable=True)  # yes | no | unclear
    raw_webhook: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_naive)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    cover_request: Mapped[CoverRequest] = relationship("CoverRequest", back_populates="calls")


class PinAttempt(Base):
    """Tracks supervisor PIN login attempts for rate limiting."""

    __tablename__ = "pin_attempts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ip_address: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    scope: Mapped[str] = mapped_column(String(32), nullable=False, default="supervisor", index=True)
    identifier: Mapped[str] = mapped_column(String(128), nullable=False, default="supervisor", index=True)
    attempted_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_naive, index=True)
    succeeded: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_naive, index=True)
    actor: Mapped[str] = mapped_column(String(120), nullable=False)
    action: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    before_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    after_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class Settings(Base):
    """Singleton configurable demo limits (not legal advice)."""

    __tablename__ = "settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    min_rest_hours: Mapped[float] = mapped_column(Float, nullable=False, default=12.0)
    max_weekly_hours: Mapped[float] = mapped_column(Float, nullable=False, default=48.0)
    reply_timeout_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    portal_link_expiry_days: Mapped[int] = mapped_column(Integer, nullable=False, default=7)
    supervisor_language: Mapped[str] = mapped_column(String(16), nullable=False, default="en")
