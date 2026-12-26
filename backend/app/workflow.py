"""Absence coverage workflow, state machine, link lifecycle, and audit logging."""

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

# Statuses that represent an active absence (worker cannot be scheduled on that shift)
ACTIVE_ABSENCE_STATUSES = {
    AbsenceStatus.REPORTED.value,
    AbsenceStatus.NEEDS_CLARIFICATION.value,
    AbsenceStatus.PLANNING.value,
    AbsenceStatus.ASKING.value,
    AbsenceStatus.AWAITING_APPROVAL.value,
    AbsenceStatus.CONFIRMED.value,
    AbsenceStatus.UNFILLED.value,
}


class WorkflowError(Exception):
    """Domain error raised for invalid state or link operations."""


@dataclass
class ResponseOutcome:
    request: CoverRequest
    absence: Absence
    changed: bool
    cancelled_accepted_requests: list[CoverRequest]
    replanned_requests: list[CoverRequest]


@dataclass
class ApprovalOutcome:
    approved: bool
    absence: Absence
    changed: bool
    errors: list[dict[str, Any]]
    cancelled_accepted_requests: list[CoverRequest]
    replanned_requests: list[CoverRequest]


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
    """Cancel all PENDING and ACCEPTED requests in the given plan.

    Returns the list of previously ACCEPTED requests so callers can notify those workers.
    """
    siblings = db.scalars(
        select(CoverRequest).where(
            CoverRequest.absence_id == absence_id,
            CoverRequest.plan_key == plan_key,
            CoverRequest.status.in_([CoverRequestStatus.PENDING.value, CoverRequestStatus.ACCEPTED.value]),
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
        before=None,
        after={"link_id": link.id, "worker_id": worker_id, "expires_at": link.expires_at.isoformat()},
        now=ref,
    )
    return link


def revoke_portal_link(
    db: Session,
    link_id: int,
    actor: str,
    now: datetime | None = None,
) -> WorkerPortalLink:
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


def revoke_cover_link(
    db: Session,
    request_id: int,
    actor: str,
    now: datetime | None = None,
) -> CoverRequest:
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
    needs_clarification: bool = False,
    auto_plan: bool = True,
    now: datetime | None = None,
) -> tuple[Absence, list[CoverRequest]]:
    ref = as_utc_naive(now) if now else utcnow_naive()
    worker = db.get(Worker, worker_id)
    if worker is None:
        raise WorkflowError(f"Worker {worker_id} not found")
    if db.get(Shift, shift_id) is None:
        raise WorkflowError(f"Shift {shift_id!r} not found")

    # Deduplicate: if an active absence already exists for (worker, date, shift), return it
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
        audio_path=audio_path,
        status=AbsenceStatus.NEEDS_CLARIFICATION.value if needs_clarification else AbsenceStatus.REPORTED.value,
        created_at=ref,
        updated_at=ref,
    )
    db.add(absence)
    db.flush()

    write_audit(
        db,
        actor=actor,
        action="absence_reported",
        before=None,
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

    if needs_clarification or not auto_plan:
        return absence, []

    reqs, _result = plan_next_for_absence(db, absence.id, actor=actor, now=ref)
    return absence, reqs


def _find_gap_machine_for_absence(db: Session, absence: Absence) -> str | None:
    row = db.scalar(
        select(Assignment).where(
            Assignment.worker_id == absence.worker_id,
            Assignment.date == absence.date,
            Assignment.shift_id == absence.shift_id,
        )
    )
    return row.machine_id if row is not None else None


def plan_next_for_absence(
    db: Session,
    absence_id: int,
    actor: str,
    now: datetime | None = None,
) -> tuple[list[CoverRequest], ScheduleResult | None]:
    ref = as_utc_naive(now) if now else utcnow_naive()
    absence = db.get(Absence, absence_id)
    if absence is None:
        raise WorkflowError(f"Absence {absence_id} not found")
    if absence.status in {AbsenceStatus.CONFIRMED.value, AbsenceStatus.CANCELLED.value}:
        return [], None

    prev_status = absence.status
    absence.status = AbsenceStatus.PLANNING.value
    absence.updated_at = ref

    gap_machine_id = _find_gap_machine_for_absence(db, absence)
    if gap_machine_id is None:
        # Worker is not assigned to any machine on that shift — nothing to cover
        absence.status = AbsenceStatus.CONFIRMED.value
        absence.last_rejection_reasons = []
        absence.updated_at = ref
        write_audit(
            db,
            actor=actor,
            action="absence_no_assignment_to_cover",
            before={"absence_id": absence.id, "status": prev_status},
            after={"absence_id": absence.id, "status": absence.status},
            now=ref,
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
        absence.status = AbsenceStatus.UNFILLED.value
        absence.updated_at = ref
        write_audit(
            db,
            actor=actor,
            action="absence_unfilled",
            before={"absence_id": absence.id, "status": prev_status},
            after={
                "absence_id": absence.id,
                "status": absence.status,
                "gap_machine_id": gap_machine_id,
                "rejection_count": len(result.rejections),
            },
            now=ref,
        )
        return [], result

    settings = get_settings(db)
    plan_key = uuid.uuid4().hex
    moves_json = [m.to_dict() for m in result.best_plan.moves]
    expires_at = ref + timedelta(minutes=settings.reply_timeout_minutes)

    created_requests: list[CoverRequest] = []
    for move in result.best_plan.moves:
        req = CoverRequest(
            absence_id=absence.id,
            plan_key=plan_key,
            proposed_moves=moves_json,
            worker_asked_id=move.worker_id,
            status=CoverRequestStatus.PENDING.value,
            expires_at=expires_at,
            token=secrets.token_urlsafe(32),
            created_at=ref,
        )
        db.add(req)
        created_requests.append(req)

    absence.status = AbsenceStatus.ASKING.value
    absence.updated_at = ref
    db.flush()

    write_audit(
        db,
        actor=actor,
        action="cover_plan_proposed",
        before={"absence_id": absence.id, "status": prev_status},
        after={
            "absence_id": absence.id,
            "status": absence.status,
            "plan_key": plan_key,
            "kind": result.best_plan.kind,
            "moves": moves_json,
            "expires_at": expires_at.isoformat(),
        },
        now=ref,
    )
    return created_requests, result


def expire_overdue_requests(
    db: Session,
    absence_id: int | None = None,
    now: datetime | None = None,
) -> tuple[list[CoverRequest], list[CoverRequest], list[CoverRequest]]:
    """Expire overdue PENDING requests, cancel siblings (notifying accepted partners), and replan.

    Returns (expired_requests, cancelled_accepted_requests, replanned_requests).
    """
    ref = as_utc_naive(now) if now else utcnow_naive()
    stmt = select(CoverRequest).where(
        CoverRequest.status == CoverRequestStatus.PENDING.value,
        CoverRequest.expires_at <= ref,
    )
    if absence_id is not None:
        stmt = stmt.where(CoverRequest.absence_id == absence_id)

    overdue = db.scalars(stmt.order_by(CoverRequest.id)).all()
    if not overdue:
        return [], [], []

    expired: list[CoverRequest] = []
    cancelled_accepted: list[CoverRequest] = []
    replanned: list[CoverRequest] = []
    affected_plans: set[tuple[int, str]] = set()
    affected_absences: list[int] = []

    for req in overdue:
        req.status = CoverRequestStatus.EXPIRED.value
        req.responded_at = ref
        expired.append(req)
        write_audit(
            db,
            actor="system:timeout",
            action="cover_request_expired",
            before={"request_id": req.id, "status": CoverRequestStatus.PENDING.value},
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
        new_reqs, _ = plan_next_for_absence(db, abs_id, actor="system:timeout", now=ref)
        replanned.extend(new_reqs)

    return expired, cancelled_accepted, replanned


def respond_to_cover_request(
    db: Session,
    token: str,
    decision: str,  # "accept" | "decline"
    actor: str,
    on_supervisor_device: bool = False,
    now: datetime | None = None,
) -> ResponseOutcome:
    """Process a worker's Accept/Decline idempotently.

    Duplicate taps return changed=False and make zero modifications.
    """
    if decision not in {"accept", "decline"}:
        raise WorkflowError(f"Invalid decision: {decision!r}")
    ref = as_utc_naive(now) if now else utcnow_naive()

    req = db.scalar(select(CoverRequest).where(CoverRequest.token == token))
    if req is None:
        raise WorkflowError("Cover request link not found")
    if req.revoked_at is not None:
        raise WorkflowError("Cover request link has been revoked")

    # Enforce timeout before processing any reply (silence is never a yes)
    expire_overdue_requests(db, absence_id=req.absence_id, now=ref)
    db.refresh(req)
    absence = db.get(Absence, req.absence_id)
    assert absence is not None

    # Idempotent / terminal guards
    if req.status != CoverRequestStatus.PENDING.value:
        return ResponseOutcome(
            request=req,
            absence=absence,
            changed=False,
            cancelled_accepted_requests=[],
            replanned_requests=[],
        )

    prev_status = req.status
    req.responded_at = ref
    req.confirmed_on_supervisor_device = on_supervisor_device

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
            },
            now=ref,
        )

        # Check if every participant in the plan has accepted
        plan_reqs = db.scalars(
            select(CoverRequest).where(
                CoverRequest.absence_id == absence.id,
                CoverRequest.plan_key == req.plan_key,
            )
        ).all()
        if all(r.status == CoverRequestStatus.ACCEPTED.value for r in plan_reqs):
            prev_abs_status = absence.status
            absence.status = AbsenceStatus.AWAITING_APPROVAL.value
            absence.updated_at = ref
            write_audit(
                db,
                actor=actor,
                action="absence_awaiting_approval",
                before={"absence_id": absence.id, "status": prev_abs_status},
                after={"absence_id": absence.id, "status": absence.status, "plan_key": req.plan_key},
                now=ref,
            )
        return ResponseOutcome(
            request=req,
            absence=absence,
            changed=True,
            cancelled_accepted_requests=[],
            replanned_requests=[],
        )

    # Decline path: cancel all sibling PENDING and ACCEPTED requests and replan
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
    new_reqs, _ = plan_next_for_absence(db, absence.id, actor=actor, now=ref)
    return ResponseOutcome(
        request=req,
        absence=absence,
        changed=True,
        cancelled_accepted_requests=cancelled_accepted,
        replanned_requests=new_reqs,
    )


def mark_cancellation_notified(
    db: Session,
    request_id: int,
    actor: str,
    now: datetime | None = None,
) -> CoverRequest:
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


def approve_absence_plan(
    db: Session,
    absence_id: int,
    actor: str,
    now: datetime | None = None,
) -> ApprovalOutcome:
    """Re-check all hard rules and atomically apply the accepted plan.

    Idempotent: approving an already-confirmed absence returns changed=False.
    """
    ref = as_utc_naive(now) if now else utcnow_naive()
    absence = db.get(Absence, absence_id)
    if absence is None:
        raise WorkflowError(f"Absence {absence_id} not found")

    if absence.status == AbsenceStatus.CONFIRMED.value:
        return ApprovalOutcome(True, absence, False, [], [], [])

    if absence.status != AbsenceStatus.AWAITING_APPROVAL.value:
        return ApprovalOutcome(
            False,
            absence,
            False,
            [{"code": "invalid_state", "status": absence.status}],
            [],
            [],
        )

    # Identify active accepted plan (most recent plan_key with all accepted requests)
    all_reqs = db.scalars(
        select(CoverRequest)
        .where(CoverRequest.absence_id == absence.id)
        .order_by(CoverRequest.id.desc())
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
            action="approval_failed_recheck",
            before={"absence_id": absence.id, "plan_key": active_plan_key},
            after={"absence_id": absence.id, "errors": validation.errors},
            now=ref,
        )
        new_reqs, _ = plan_next_for_absence(db, absence.id, actor=actor, now=ref)
        return ApprovalOutcome(False, absence, True, validation.errors, cancelled, new_reqs)

    # Apply moves atomically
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
        db.add(
            Assignment(
                date=m.date,
                shift_id=m.shift_id,
                machine_id=m.to_machine_id,
                worker_id=m.worker_id,
            )
        )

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
        action="absence_plan_approved",
        before={"absence_id": absence.id, "assignments": before_rows},
        after={"absence_id": absence.id, "status": absence.status, "assignments": after_rows},
        now=ref,
    )
    return ApprovalOutcome(True, absence, True, [], [], [])


def cancel_absence(
    db: Session,
    absence_id: int,
    actor: str,
    now: datetime | None = None,
) -> tuple[Absence, list[CoverRequest]]:
    ref = as_utc_naive(now) if now else utcnow_naive()
    absence = db.get(Absence, absence_id)
    if absence is None:
        raise WorkflowError(f"Absence {absence_id} not found")
    if absence.status in {AbsenceStatus.CANCELLED.value, AbsenceStatus.CONFIRMED.value}:
        return absence, []

    prev_status = absence.status
    open_plan_keys = {
        r.plan_key
        for r in db.scalars(
            select(CoverRequest).where(
                CoverRequest.absence_id == absence.id,
                CoverRequest.status.in_([CoverRequestStatus.PENDING.value, CoverRequestStatus.ACCEPTED.value]),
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
    absence.status = AbsenceStatus.CANCELLED.value
    absence.updated_at = ref
    write_audit(
        db,
        actor=actor,
        action="absence_cancelled",
        before={"absence_id": absence.id, "status": prev_status},
        after={"absence_id": absence.id, "status": absence.status},
        now=ref,
    )
    return absence, cancelled_accepted
