"""Absence coverage workflow implementing the final supervisor + worker in-app call flow.

Lifecycle:
  Requested -> Leave approved -> Calling -> Accepted -> Confirmed
  Branches: Leave rejected (changes nothing) | Leave uncovered (no eligible plan left)

Rules:
- Worker submits leave request (`requested`). Nothing is called until supervisor taps Approve leave.
- Reject leave sets `rejected` and changes nothing on the roster.
- Approve leave runs the pure Python scheduler and automatically creates in-app calls (`calling`).
- On `no` or timeout, automatically calls the next eligible plan. Never asks the same worker twice.
  If no eligible plan remains, status becomes `uncovered`.
- In a swap, both workers must say `yes`.
- When all required workers say `yes`, status becomes `accepted` (waits for supervisor Final confirm).
- On Final confirm, ALL hard rules are re-checked atomically before updating the roster (`confirmed`).
"""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import as_utc_naive, utcnow_naive
from backend.app.models import (
    Absence,
    AbsenceStatus,
    Assignment,
    AuditLog,
    CancellationReason,
    CoverRequest,
    CoverRequestStatus,
    Machine,
    Settings,
    Shift,
    Worker,
    WorkerPortalLink,
)
from backend.app.scheduler import (
    AssignmentSnap,
    LimitsSnap,
    MachineSnap,
    Move,
    ScheduleResult,
    ShiftSnap,
    WorkerSnap,
    find_cover_plan,
    verify_plan_hard_rules,
)

ACTIVE_ABSENCE_STATUSES = {
    AbsenceStatus.REQUESTED.value,
    AbsenceStatus.REPORTED.value,
    AbsenceStatus.NEEDS_CLARIFICATION.value,
    AbsenceStatus.LEAVE_APPROVED.value,
    AbsenceStatus.PLANNING.value,
    AbsenceStatus.AWAITING_PLAN_APPROVAL.value,
    AbsenceStatus.CALLING.value,
    AbsenceStatus.ASKING.value,
    AbsenceStatus.ACCEPTED.value,
    AbsenceStatus.AWAITING_APPROVAL.value,
    AbsenceStatus.NEEDS_DECISION.value,
    AbsenceStatus.CONFIRMED.value,
    AbsenceStatus.UNCOVERED.value,
    AbsenceStatus.GRANTED_WITHOUT_COVER.value,
    AbsenceStatus.UNFILLED.value,
}

OPEN_COVER_STATUSES = {
    CoverRequestStatus.CALLING.value,
    CoverRequestStatus.PENDING.value,
}


class WorkflowError(Exception):
    """Domain error raised for invalid state or link operations."""


@dataclass
class ResponseOutcome:
    request: CoverRequest
    absence: Absence
    changed: bool
    cancelled_accepted_requests: list[CoverRequest]
    next_call_requests: list[CoverRequest]


@dataclass
class ApprovalOutcome:
    approved: bool
    absence: Absence
    changed: bool
    errors: list[dict[str, Any]]
    cancelled_accepted_requests: list[CoverRequest]
    next_call_requests: list[CoverRequest]


def get_settings(db: Session) -> Settings:
    settings = db.get(Settings, 1)
    if settings is None:
        settings = Settings(id=1)
        db.add(settings)
        db.flush()
    return settings


def write_audit(
    db: Session,
    actor: str,
    action: str,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> AuditLog:
    entry = AuditLog(
        created_at=as_utc_naive(now) if now else utcnow_naive(),
        actor=actor,
        action=action,
        before_json=before,
        after_json=after,
    )
    db.add(entry)
    db.flush()
    return entry


def _snapshot_db(db: Session, target_date: date, target_shift_id: str) -> tuple[
    dict[int, WorkerSnap],
    dict[str, MachineSnap],
    dict[str, ShiftSnap],
    list[AssignmentSnap],
    LimitsSnap,
    set[int],
]:
    workers_db = db.scalars(select(Worker)).all()
    machines_db = db.scalars(select(Machine)).all()
    shifts_db = db.scalars(select(Shift)).all()
    assignments_db = db.scalars(select(Assignment)).all()
    settings = get_settings(db)

    absences_on_shift = db.scalars(
        select(Absence).where(
            Absence.date == target_date,
            Absence.shift_id == target_shift_id,
            Absence.status.in_(ACTIVE_ABSENCE_STATUSES),
        )
    ).all()

    workers = {
        w.id: WorkerSnap(
            id=w.id,
            name=w.name,
            language=w.language,
            skill_ids=frozenset(w.skill_ids),
            active=w.active,
            has_smartphone=w.has_smartphone,
        )
        for w in workers_db
    }
    machines = {m.id: MachineSnap(id=m.id, staff_required=m.staff_required) for m in machines_db}
    shifts = {s.id: ShiftSnap(id=s.id, start_time=s.start_time, end_time=s.end_time) for s in shifts_db}
    assignments = [
        AssignmentSnap(date=a.date, shift_id=a.shift_id, machine_id=a.machine_id, worker_id=a.worker_id)
        for a in assignments_db
    ]
    limits = LimitsSnap(
        min_rest_hours=settings.min_rest_hours,
        max_weekly_hours=settings.max_weekly_hours,
    )
    absent_ids = {ab.worker_id for ab in absences_on_shift}
    return workers, machines, shifts, assignments, limits, absent_ids


def _excluded_worker_ids_for_absence(db: Session, absence_id: int) -> tuple[set[int], set[int]]:
    rows = db.scalars(select(CoverRequest).where(CoverRequest.absence_id == absence_id)).all()
    declined = {r.worker_asked_id for r in rows if r.status == CoverRequestStatus.DECLINED.value}
    timed_out = {r.worker_asked_id for r in rows if r.status == CoverRequestStatus.EXPIRED.value}
    return declined, timed_out


def _cancel_siblings(
    db: Session,
    absence_id: int,
    plan_key: str,
    exclude_request_id: int | None,
    reason: CancellationReason,
    actor: str,
    now: datetime,
) -> list[CoverRequest]:
    siblings = db.scalars(
        select(CoverRequest).where(
            CoverRequest.absence_id == absence_id,
            CoverRequest.plan_key == plan_key,
            CoverRequest.status.in_(
                [
                    CoverRequestStatus.PROPOSED.value,
                    CoverRequestStatus.CALLING.value,
                    CoverRequestStatus.PENDING.value,
                    CoverRequestStatus.ACCEPTED.value,
                ]
            ),
        )
    ).all()

    cancelled_accepted: list[CoverRequest] = []
    for sib in siblings:
        if exclude_request_id is not None and sib.id == exclude_request_id:
            continue
        prev_status = sib.status
        sib.status = CoverRequestStatus.CANCELLED.value
        sib.cancelled_reason = reason.value
        sib.cancellation_notified_at = None
        if prev_status == CoverRequestStatus.ACCEPTED.value:
            cancelled_accepted.append(sib)
        write_audit(
            db,
            actor=actor,
            action="cover_request_cancelled",
            before={"request_id": sib.id, "worker_id": sib.worker_asked_id, "status": prev_status},
            after={
                "request_id": sib.id,
                "worker_id": sib.worker_asked_id,
                "status": sib.status,
                "cancelled_reason": sib.cancelled_reason,
                "needs_worker_notification": prev_status == CoverRequestStatus.ACCEPTED.value,
            },
            now=now,
        )
    return cancelled_accepted


def create_portal_link(
    db: Session,
    worker_id: int,
    actor: str,
    expires_in_days: int | None = None,
    now: datetime | None = None,
) -> WorkerPortalLink:
    ref = as_utc_naive(now) if now else utcnow_naive()
    worker = db.get(Worker, worker_id)
    if worker is None:
        raise WorkflowError(f"Worker {worker_id} not found")
    settings = get_settings(db)
    days = settings.portal_link_expiry_days if expires_in_days is None else expires_in_days
    link = WorkerPortalLink(
        worker_id=worker_id,
        token=secrets.token_urlsafe(32),
        created_at=ref,
        expires_at=ref + timedelta(days=days),
    )
    db.add(link)
    db.flush()
    write_audit(
        db,
        actor=actor,
        action="portal_link_created",
        after={"link_id": link.id, "worker_id": worker_id, "expires_at": link.expires_at.isoformat()},
        now=ref,
    )
    return link


def revoke_portal_link(db: Session, link_id: int, actor: str, now: datetime | None = None) -> WorkerPortalLink:
    ref = as_utc_naive(now) if now else utcnow_naive()
    link = db.get(WorkerPortalLink, link_id)
    if link is None:
        raise WorkflowError(f"Portal link {link_id} not found")
    if link.revoked_at is None:
        link.revoked_at = ref
        write_audit(
            db,
            actor=actor,
            action="portal_link_revoked",
            before={"link_id": link.id, "worker_id": link.worker_id, "revoked_at": None},
            after={"link_id": link.id, "worker_id": link.worker_id, "revoked_at": ref.isoformat()},
            now=ref,
        )
    return link


def resolve_portal_link(db: Session, token: str, now: datetime | None = None) -> WorkerPortalLink | None:
    ref = as_utc_naive(now) if now else utcnow_naive()
    link = db.scalar(select(WorkerPortalLink).where(WorkerPortalLink.token == token))
    if link is None or not link.is_valid(ref):
        return None
    return link


def revoke_cover_link(db: Session, request_id: int, actor: str, now: datetime | None = None) -> CoverRequest:
    ref = as_utc_naive(now) if now else utcnow_naive()
    req = db.get(CoverRequest, request_id)
    if req is None:
        raise WorkflowError(f"Cover request {request_id} not found")
    if req.revoked_at is None:
        req.revoked_at = ref
        write_audit(
            db,
            actor=actor,
            action="cover_link_revoked",
            before={"request_id": req.id, "revoked_at": None},
            after={"request_id": req.id, "revoked_at": ref.isoformat()},
            now=ref,
        )
    return req


def _find_gap_machine_for_absence(db: Session, absence: Absence) -> str | None:
    row = db.scalar(
        select(Assignment).where(
            Assignment.worker_id == absence.worker_id,
            Assignment.date == absence.date,
            Assignment.shift_id == absence.shift_id,
        )
    )
    return row.machine_id if row is not None else None


def report_absence(
    db: Session,
    worker_id: int,
    absence_date: date,
    shift_id: str,
    actor: str,
    reason: str | None = None,
    transcript: str | None = None,
    transcript_lang: str | None = None,
    audio_path: str | None = None,
    audio_bytes: bytes | None = None,
    audio_mime: str | None = None,
    needs_clarification: bool = False,
    now: datetime | None = None,
) -> tuple[Absence, list[CoverRequest]]:
    """Create a leave request in `requested` state. Nothing is called until supervisor approves leave."""
    ref = as_utc_naive(now) if now else utcnow_naive()
    worker = db.get(Worker, worker_id)
    if worker is None:
        raise WorkflowError(f"Worker {worker_id} not found")
    if db.get(Shift, shift_id) is None:
        raise WorkflowError(f"Shift {shift_id!r} not found")

    existing = db.scalar(
        select(Absence).where(
            Absence.worker_id == worker_id,
            Absence.date == absence_date,
            Absence.shift_id == shift_id,
            Absence.status.in_(ACTIVE_ABSENCE_STATUSES),
        )
    )
    if existing is not None:
        return existing, list(existing.cover_requests)

    absence = Absence(
        worker_id=worker_id,
        date=absence_date,
        shift_id=shift_id,
        reason=reason,
        transcript=transcript,
        transcript_lang=transcript_lang,
        audio_path=audio_path or ("db" if audio_bytes else None),
        audio_bytes=audio_bytes,
        audio_mime=audio_mime,
        status=AbsenceStatus.NEEDS_CLARIFICATION.value if needs_clarification else AbsenceStatus.REQUESTED.value,
        created_at=ref,
        updated_at=ref,
    )
    db.add(absence)
    db.flush()

    write_audit(
        db,
        actor=actor,
        action="leave_requested",
        after={
            "absence_id": absence.id,
            "worker_id": worker_id,
            "date": absence_date.isoformat(),
            "shift_id": shift_id,
            "status": absence.status,
            "reason": reason,
        },
        now=ref,
    )
    return absence, []


def _start_next_in_app_call_plan(
    db: Session,
    absence_id: int,
    actor: str,
    now: datetime,
) -> tuple[list[CoverRequest], ScheduleResult | None]:
    """Run deterministic Python scheduler and immediately start in-app calls (`calling`) for the best plan.

    Never asks a worker who already declined or timed out for this absence.
    If no eligible plan remains, marks the absence `uncovered`.
    """
    absence = db.get(Absence, absence_id)
    if absence is None:
        raise WorkflowError(f"Absence {absence_id} not found")
    if absence.status in {
        AbsenceStatus.CONFIRMED.value,
        AbsenceStatus.REJECTED.value,
        AbsenceStatus.CANCELLED.value,
    }:
        return [], None

    prev_status = absence.status
    gap_machine_id = _find_gap_machine_for_absence(db, absence)
    if gap_machine_id is None:
        absence.status = AbsenceStatus.CONFIRMED.value
        absence.last_rejection_reasons = []
        absence.updated_at = now
        write_audit(
            db,
            actor=actor,
            action="absence_no_assignment_to_cover",
            before={"absence_id": absence.id, "status": prev_status},
            after={"absence_id": absence.id, "status": absence.status},
            now=now,
        )
        return [], None

    workers, machines, shifts, assignments, limits, absent_ids = _snapshot_db(db, absence.date, absence.shift_id)
    declined_ids, timed_out_ids = _excluded_worker_ids_for_absence(db, absence.id)

    result = find_cover_plan(
        target_date=absence.date,
        target_shift_id=absence.shift_id,
        gap_machine_id=gap_machine_id,
        absent_worker_id=absence.worker_id,
        workers=workers,
        machines=machines,
        shifts=shifts,
        assignments=assignments,
        limits=limits,
        absent_on_shift_worker_ids=absent_ids,
        excluded_declined_ids=declined_ids,
        excluded_timed_out_ids=timed_out_ids,
    )

    absence.last_rejection_reasons = [r.to_dict() for r in result.rejections]

    if result.best_plan is None:
        absence.status = AbsenceStatus.UNCOVERED.value
        absence.updated_at = now
        write_audit(
            db,
            actor=actor,
            action="leave_uncovered",
            before={"absence_id": absence.id, "status": prev_status},
            after={
                "absence_id": absence.id,
                "status": absence.status,
                "gap_machine_id": gap_machine_id,
                "rejection_count": len(result.rejections),
            },
            now=now,
        )
        return [], result

    settings = get_settings(db)
    plan_key = uuid.uuid4().hex
    moves_json = [m.to_dict() for m in result.best_plan.moves]
    expires_at = now + timedelta(minutes=settings.reply_timeout_minutes)

    created_requests: list[CoverRequest] = []
    for move in result.best_plan.moves:
        req = CoverRequest(
            absence_id=absence.id,
            plan_key=plan_key,
            proposed_moves=moves_json,
            worker_asked_id=move.worker_id,
            status=CoverRequestStatus.CALLING.value,
            plan_approved_at=now,
            expires_at=expires_at,
            token=secrets.token_urlsafe(32),
            created_at=now,
        )
        db.add(req)
        created_requests.append(req)

    absence.status = AbsenceStatus.CALLING.value
    absence.updated_at = now
    db.flush()

    write_audit(
        db,
        actor=actor,
        action="in_app_calls_started",
        before={"absence_id": absence.id, "status": prev_status},
        after={
            "absence_id": absence.id,
            "status": absence.status,
            "plan_key": plan_key,
            "kind": result.best_plan.kind,
            "moves": moves_json,
            "expires_at": expires_at.isoformat(),
        },
        now=now,
    )
    return created_requests, result


def approve_leave(
    db: Session,
    absence_id: int,
    actor: str,
    now: datetime | None = None,
) -> tuple[Absence, list[CoverRequest]]:
    """Supervisor approves leave -> scheduler picks best replacement & starts in-app call automatically."""
    ref = as_utc_naive(now) if now else utcnow_naive()
    absence = db.get(Absence, absence_id)
    if absence is None:
        raise WorkflowError(f"Absence {absence_id} not found")
    if absence.status in {
        AbsenceStatus.CALLING.value,
        AbsenceStatus.ACCEPTED.value,
        AbsenceStatus.CONFIRMED.value,
    }:
        return absence, []
    if absence.status not in {
        AbsenceStatus.REQUESTED.value,
        AbsenceStatus.REPORTED.value,
        AbsenceStatus.NEEDS_CLARIFICATION.value,
        AbsenceStatus.UNCOVERED.value,
    }:
        raise WorkflowError(f"Cannot approve leave in state {absence.status!r}")

    prev_status = absence.status
    absence.status = AbsenceStatus.LEAVE_APPROVED.value
    absence.updated_at = ref
    write_audit(
        db,
        actor=actor,
        action="leave_approved",
        before={"absence_id": absence.id, "status": prev_status},
        after={"absence_id": absence.id, "status": absence.status},
        now=ref,
    )
    reqs, _ = _start_next_in_app_call_plan(db, absence.id, actor=actor, now=ref)
    return absence, reqs


def reject_leave(
    db: Session,
    absence_id: int,
    actor: str,
    now: datetime | None = None,
) -> tuple[Absence, list[CoverRequest]]:
    """Supervisor rejects leave -> changes nothing on the roster; worker sees Leave rejected."""
    ref = as_utc_naive(now) if now else utcnow_naive()
    absence = db.get(Absence, absence_id)
    if absence is None:
        raise WorkflowError(f"Absence {absence_id} not found")
    if absence.status in {AbsenceStatus.REJECTED.value, AbsenceStatus.CONFIRMED.value}:
        return absence, []

    prev_status = absence.status
    open_plan_keys = {
        r.plan_key
        for r in db.scalars(
            select(CoverRequest).where(
                CoverRequest.absence_id == absence.id,
                CoverRequest.status.in_(
                    [
                        CoverRequestStatus.PROPOSED.value,
                        CoverRequestStatus.CALLING.value,
                        CoverRequestStatus.PENDING.value,
                        CoverRequestStatus.ACCEPTED.value,
                    ]
                ),
            )
        ).all()
    }
    cancelled_accepted: list[CoverRequest] = []
    for pk in open_plan_keys:
        cancelled_accepted.extend(
            _cancel_siblings(
                db,
                absence_id=absence.id,
                plan_key=pk,
                exclude_request_id=None,
                reason=CancellationReason.ABSENCE_CANCELLED,
                actor=actor,
                now=ref,
            )
        )
    absence.status = AbsenceStatus.REJECTED.value
    absence.updated_at = ref
    write_audit(
        db,
        actor=actor,
        action="leave_rejected",
        before={"absence_id": absence.id, "status": prev_status},
        after={"absence_id": absence.id, "status": absence.status},
        now=ref,
    )
    return absence, cancelled_accepted


def mark_leave_uncovered(
    db: Session,
    absence_id: int,
    actor: str,
    now: datetime | None = None,
) -> Absence:
    """Explicitly leave an approved absence uncovered (keeps gap visible on board)."""
    ref = as_utc_naive(now) if now else utcnow_naive()
    absence = db.get(Absence, absence_id)
    if absence is None:
        raise WorkflowError(f"Absence {absence_id} not found")
    if absence.status in {AbsenceStatus.CONFIRMED.value, AbsenceStatus.REJECTED.value}:
        return absence
    prev_status = absence.status
    absence.status = AbsenceStatus.UNCOVERED.value
    absence.updated_at = ref
    write_audit(
        db,
        actor=actor,
        action="leave_marked_uncovered",
        before={"absence_id": absence.id, "status": prev_status},
        after={"absence_id": absence.id, "status": absence.status},
        now=ref,
    )
    return absence


def expire_overdue_requests(
    db: Session,
    absence_id: int | None = None,
    now: datetime | None = None,
) -> tuple[list[CoverRequest], list[CoverRequest], list[CoverRequest]]:
    """Expire overdue CALLING/PENDING requests, cancel siblings, and auto-call next eligible plan."""
    ref = as_utc_naive(now) if now else utcnow_naive()
    stmt = select(CoverRequest).where(
        CoverRequest.status.in_(OPEN_COVER_STATUSES),
        CoverRequest.expires_at <= ref,
    )
    if absence_id is not None:
        stmt = stmt.where(CoverRequest.absence_id == absence_id)

    overdue = db.scalars(stmt.order_by(CoverRequest.id)).all()
    if not overdue:
        return [], [], []

    expired: list[CoverRequest] = []
    cancelled_accepted: list[CoverRequest] = []
    next_calls: list[CoverRequest] = []
    affected_plans: set[tuple[int, str]] = set()
    affected_absences: list[int] = []

    for req in overdue:
        prev = req.status
        req.status = CoverRequestStatus.EXPIRED.value
        req.responded_at = ref
        expired.append(req)
        write_audit(
            db,
            actor="system:timeout",
            action="cover_request_expired",
            before={"request_id": req.id, "status": prev},
            after={"request_id": req.id, "status": req.status, "worker_id": req.worker_asked_id},
            now=ref,
        )
        key = (req.absence_id, req.plan_key)
        if key not in affected_plans:
            affected_plans.add(key)
            cancelled_accepted.extend(
                _cancel_siblings(
                    db,
                    absence_id=req.absence_id,
                    plan_key=req.plan_key,
                    exclude_request_id=req.id,
                    reason=CancellationReason.PARTNER_EXPIRED,
                    actor="system:timeout",
                    now=ref,
                )
            )
        if req.absence_id not in affected_absences:
            affected_absences.append(req.absence_id)

    for abs_id in affected_absences:
        reqs, _ = _start_next_in_app_call_plan(db, abs_id, actor="system:timeout", now=ref)
        next_calls.extend(reqs)

    return expired, cancelled_accepted, next_calls


def respond_to_cover_request(
    db: Session,
    token: str,
    decision: str,  # "accept" | "decline"
    actor: str,
    on_supervisor_device: bool = False,
    via_call: bool = False,
    via_voice_screen: bool = False,
    reply_transcript: str | None = None,
    reply_audio_bytes: bytes | None = None,
    reply_audio_mime: str | None = None,
    now: datetime | None = None,
) -> ResponseOutcome:
    """Process a worker's yes/no idempotently.

    - All required workers accepting moves absence to `accepted` (waits for supervisor Final confirm).
    - Any worker declining cancels siblings (notifying accepted partners) and auto-calls next eligible plan.
    """
    if decision not in {"accept", "decline"}:
        raise WorkflowError(f"Invalid decision: {decision!r}")
    ref = as_utc_naive(now) if now else utcnow_naive()

    req = db.scalar(select(CoverRequest).where(CoverRequest.token == token))
    if req is None:
        raise WorkflowError("Cover request link not found")
    if req.revoked_at is not None:
        raise WorkflowError("Cover request link has been revoked")

    expire_overdue_requests(db, absence_id=req.absence_id, now=ref)
    db.refresh(req)
    absence = db.get(Absence, req.absence_id)
    assert absence is not None

    if req.status not in OPEN_COVER_STATUSES:
        return ResponseOutcome(req, absence, False, [], [])

    prev_status = req.status
    req.responded_at = ref
    req.confirmed_on_supervisor_device = on_supervisor_device
    if via_call:
        req.confirmed_via_call = True
    if via_voice_screen:
        req.confirmed_via_voice_screen = True
    if reply_transcript is not None:
        req.reply_transcript = reply_transcript
    if reply_audio_bytes is not None:
        req.reply_audio_bytes = reply_audio_bytes
        req.reply_audio_mime = reply_audio_mime or "audio/webm"

    if decision == "accept":
        req.status = CoverRequestStatus.ACCEPTED.value
        write_audit(
            db,
            actor=actor,
            action="cover_request_accepted",
            before={"request_id": req.id, "status": prev_status},
            after={
                "request_id": req.id,
                "status": req.status,
                "worker_id": req.worker_asked_id,
                "confirmed_on_supervisor_device": on_supervisor_device,
                "confirmed_via_call": req.confirmed_via_call,
                "confirmed_via_voice_screen": req.confirmed_via_voice_screen,
            },
            now=ref,
        )

        plan_reqs = db.scalars(
            select(CoverRequest).where(
                CoverRequest.absence_id == absence.id,
                CoverRequest.plan_key == req.plan_key,
            )
        ).all()
        if all(r.status == CoverRequestStatus.ACCEPTED.value for r in plan_reqs):
            prev_abs = absence.status
            absence.status = AbsenceStatus.ACCEPTED.value
            absence.updated_at = ref
            write_audit(
                db,
                actor=actor,
                action="cover_plan_accepted_awaiting_final_confirm",
                before={"absence_id": absence.id, "status": prev_abs},
                after={"absence_id": absence.id, "status": absence.status, "plan_key": req.plan_key},
                now=ref,
            )
        return ResponseOutcome(req, absence, True, [], [])

    # Decline path: cancel sibling requests and automatically call next eligible plan
    req.status = CoverRequestStatus.DECLINED.value
    write_audit(
        db,
        actor=actor,
        action="cover_request_declined",
        before={"request_id": req.id, "status": prev_status},
        after={
            "request_id": req.id,
            "status": req.status,
            "worker_id": req.worker_asked_id,
            "confirmed_on_supervisor_device": on_supervisor_device,
        },
        now=ref,
    )
    cancelled_accepted = _cancel_siblings(
        db,
        absence_id=absence.id,
        plan_key=req.plan_key,
        exclude_request_id=req.id,
        reason=CancellationReason.PARTNER_DECLINED,
        actor=actor,
        now=ref,
    )
    next_calls, _ = _start_next_in_app_call_plan(db, absence.id, actor=actor, now=ref)
    return ResponseOutcome(req, absence, True, cancelled_accepted, next_calls)


def final_confirm_absence(
    db: Session,
    absence_id: int,
    actor: str,
    now: datetime | None = None,
) -> ApprovalOutcome:
    """Supervisor taps Final confirm -> re-check ALL hard rules atomically and update roster."""
    ref = as_utc_naive(now) if now else utcnow_naive()
    absence = db.get(Absence, absence_id)
    if absence is None:
        raise WorkflowError(f"Absence {absence_id} not found")
    if absence.status == AbsenceStatus.CONFIRMED.value:
        return ApprovalOutcome(True, absence, False, [], [], [])
    if absence.status not in {AbsenceStatus.ACCEPTED.value, AbsenceStatus.AWAITING_APPROVAL.value}:
        return ApprovalOutcome(False, absence, False, [{"code": "invalid_state", "status": absence.status}], [], [])

    all_reqs = db.scalars(
        select(CoverRequest).where(CoverRequest.absence_id == absence.id).order_by(CoverRequest.id.desc())
    ).all()
    if not all_reqs:
        return ApprovalOutcome(False, absence, False, [{"code": "no_cover_requests"}], [], [])

    active_plan_key = all_reqs[0].plan_key
    plan_reqs = [r for r in all_reqs if r.plan_key == active_plan_key]
    if not all(r.status == CoverRequestStatus.ACCEPTED.value for r in plan_reqs):
        return ApprovalOutcome(False, absence, False, [{"code": "not_all_accepted"}], [], [])

    gap_machine_id = _find_gap_machine_for_absence(db, absence)
    if gap_machine_id is None:
        return ApprovalOutcome(False, absence, False, [{"code": "gap_no_longer_exists"}], [], [])

    moves = [Move.from_dict(m) for m in plan_reqs[0].proposed_moves]
    workers, machines, shifts, assignments, limits, absent_ids = _snapshot_db(db, absence.date, absence.shift_id)
    declined_ids, timed_out_ids = _excluded_worker_ids_for_absence(db, absence.id)

    validation = verify_plan_hard_rules(
        moves=moves,
        target_date=absence.date,
        target_shift_id=absence.shift_id,
        gap_machine_id=gap_machine_id,
        absent_worker_id=absence.worker_id,
        workers=workers,
        machines=machines,
        shifts=shifts,
        assignments=assignments,
        limits=limits,
        absent_on_shift_worker_ids=absent_ids,
        excluded_declined_ids=declined_ids,
        excluded_timed_out_ids=timed_out_ids,
    )

    if not validation.valid:
        cancelled = _cancel_siblings(
            db,
            absence_id=absence.id,
            plan_key=active_plan_key,
            exclude_request_id=None,
            reason=CancellationReason.SUPERSEDED,
            actor=actor,
            now=ref,
        )
        write_audit(
            db,
            actor=actor,
            action="final_confirm_failed_recheck",
            before={"absence_id": absence.id, "plan_key": active_plan_key},
            after={"absence_id": absence.id, "errors": validation.errors},
            now=ref,
        )
        next_calls, _ = _start_next_in_app_call_plan(db, absence.id, actor=actor, now=ref)
        return ApprovalOutcome(False, absence, True, validation.errors, cancelled, next_calls)

    before_rows = [
        {"worker_id": a.worker_id, "date": a.date.isoformat(), "shift_id": a.shift_id, "machine_id": a.machine_id}
        for a in db.scalars(
            select(Assignment).where(Assignment.date == absence.date, Assignment.shift_id == absence.shift_id)
        ).all()
    ]

    absent_assignment = db.scalar(
        select(Assignment).where(
            Assignment.worker_id == absence.worker_id,
            Assignment.date == absence.date,
            Assignment.shift_id == absence.shift_id,
            Assignment.machine_id == gap_machine_id,
        )
    )
    if absent_assignment is not None:
        db.delete(absent_assignment)
        db.flush()

    for m in moves:
        if m.from_machine_id is not None:
            src = db.scalar(
                select(Assignment).where(
                    Assignment.worker_id == m.worker_id,
                    Assignment.date == m.date,
                    Assignment.shift_id == m.shift_id,
                    Assignment.machine_id == m.from_machine_id,
                )
            )
            if src is not None:
                db.delete(src)
                db.flush()
        db.add(Assignment(date=m.date, shift_id=m.shift_id, machine_id=m.to_machine_id, worker_id=m.worker_id))

    absence.status = AbsenceStatus.CONFIRMED.value
    absence.updated_at = ref
    db.flush()

    after_rows = [
        {"worker_id": a.worker_id, "date": a.date.isoformat(), "shift_id": a.shift_id, "machine_id": a.machine_id}
        for a in db.scalars(
            select(Assignment).where(Assignment.date == absence.date, Assignment.shift_id == absence.shift_id)
        ).all()
    ]

    write_audit(
        db,
        actor=actor,
        action="absence_final_confirmed",
        before={"absence_id": absence.id, "assignments": before_rows},
        after={"absence_id": absence.id, "status": absence.status, "assignments": after_rows},
        now=ref,
    )
    return ApprovalOutcome(True, absence, True, [], [], [])


def mark_cancellation_notified(db: Session, request_id: int, actor: str, now: datetime | None = None) -> CoverRequest:
    ref = as_utc_naive(now) if now else utcnow_naive()
    req = db.get(CoverRequest, request_id)
    if req is None:
        raise WorkflowError(f"Cover request {request_id} not found")
    if req.cancellation_notified_at is None:
        req.cancellation_notified_at = ref
        write_audit(
            db,
            actor=actor,
            action="cancellation_notified",
            before={"request_id": req.id, "worker_id": req.worker_asked_id, "notified_at": None},
            after={"request_id": req.id, "worker_id": req.worker_asked_id, "notified_at": ref.isoformat()},
            now=ref,
        )
    return req


def cancel_absence(db: Session, absence_id: int, actor: str, now: datetime | None = None) -> tuple[Absence, list[CoverRequest]]:
    return reject_leave(db, absence_id, actor=actor, now=now)
