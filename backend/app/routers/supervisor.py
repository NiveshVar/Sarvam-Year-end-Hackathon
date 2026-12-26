"""Supervisor API routes (PIN-protected except login)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.auth import get_client_ip, hash_pin, require_supervisor, verify_pin_and_issue_token
from backend.app.config import today_ist, utcnow_naive
from backend.app.db import get_db
from backend.app.i18n import translate
from backend.app.messaging import (
    build_cancellation_whatsapp_link,
    build_cover_whatsapp_link,
    build_portal_whatsapp_link,
    portal_url,
)
from backend.app.models import (
    Absence,
    AbsenceStatus,
    Assignment,
    AuditLog,
    CoverRequest,
    CoverRequestStatus,
    Machine,
    Shift,
    Worker,
    WorkerPortalLink,
)
from backend.app.scheduler import (
    _check_worker_for_slot,
    max_rolling_7day_hours,
)
from backend.app.schemas import (
    AssignmentCreate,
    DeviceRespondRequest,
    LoginRequest,
    MachineCreate,
    MachineUpdate,
    SettingsUpdate,
    ShiftCreate,
    ShiftUpdate,
    SupervisorAbsenceCreate,
    WorkerCreate,
    WorkerUpdate,
)
from backend.app.seed import demo_date_for, reset_demo
from backend.app.workflow import (
    ACTIVE_ABSENCE_STATUSES,
    OPEN_COVER_STATUSES,
    WorkflowError,
    _snapshot_db,
    approve_leave,
    cancel_absence,
    create_portal_link,
    expire_overdue_requests,
    final_confirm_absence,
    get_settings,
    mark_cancellation_notified,
    mark_leave_uncovered,
    reject_leave,
    report_absence,
    respond_to_cover_request,
    revoke_cover_link,
    revoke_portal_link,
    write_audit,
)

router = APIRouter(prefix="/api/supervisor", tags=["supervisor"])


def _serialize_worker(w: Worker, now=None) -> dict[str, Any]:
    ref = now or utcnow_naive()
    active_links = sorted(
        [lnk for lnk in w.portal_links if lnk.is_valid(ref)],
        key=lambda l: l.id,
        reverse=True,
    )
    latest_link = active_links[0] if active_links else None
    portal_data = None
    if latest_link is not None:
        wa = build_portal_whatsapp_link(w.phone, w.name, w.language, latest_link.token)
        portal_data = {
            "id": latest_link.id,
            "token": latest_link.token,
            "url": portal_url(latest_link.token),
            "expires_at": latest_link.expires_at.isoformat() + "Z",
            "whatsapp_url": wa["url"],
        }
    return {
        "id": w.id,
        "name": w.name,
        "phone": w.phone,
        "language": w.language,
        "skill_ids": sorted(w.skill_ids),
        "has_smartphone": w.has_smartphone,
        "active": w.active,
        "portal_link": portal_data,
    }


def _localize_reason(lang: str, reason: dict[str, Any]) -> str:
    code = reason.get("code", "")
    params = dict(reason.get("params") or {})
    if "machine" in params:
        params["machine"] = translate(lang, f"machines.{params['machine']}")
    if "shift" in params:
        params["shift"] = translate(lang, f"shifts.{params['shift']}")
    return translate(lang, f"rejection_reasons.{code}", **params)


def _serialize_cover_request(req: CoverRequest, absence: Absence, sup_lang: str, workers_map: dict[int, Worker]) -> dict[str, Any]:
    worker = workers_map.get(req.worker_asked_id) or req.worker_asked
    my_move = next((m for m in req.proposed_moves if int(m["worker_id"]) == req.worker_asked_id), None)
    wa_cover = None
    wa_cancel = None
    if my_move and req.revoked_at is None:
        if req.status in OPEN_COVER_STATUSES:
            wa_cover = build_cover_whatsapp_link(
                phone=worker.phone,
                worker_name=worker.name,
                lang=worker.language,
                shift_date=my_move["date"],
                shift_id=my_move["shift_id"],
                to_machine_id=my_move["to_machine_id"],
                from_machine_id=my_move.get("from_machine_id"),
                token=req.token,
            )
        elif req.status == CoverRequestStatus.CANCELLED.value and req.cancelled_reason in {"partner_declined", "partner_expired", "superseded", "absence_cancelled"}:
            wa_cancel = build_cancellation_whatsapp_link(
                phone=worker.phone,
                worker_name=worker.name,
                lang=worker.language,
                shift_date=my_move["date"],
                shift_id=my_move["shift_id"],
                cancelled_reason=req.cancelled_reason,
                token=req.token,
            )
    return {
        "id": req.id,
        "absence_id": req.absence_id,
        "plan_key": req.plan_key,
        "worker_asked_id": req.worker_asked_id,
        "worker_name": worker.name,
        "worker_language": worker.language,
        "worker_has_smartphone": worker.has_smartphone,
        "move": my_move,
        "proposed_moves": req.proposed_moves,
        "status": req.status,
        "cancelled_reason": req.cancelled_reason,
        "cancellation_notified_at": (req.cancellation_notified_at.isoformat() + "Z") if req.cancellation_notified_at else None,
        "needs_cancellation_notice": (
            req.status == CoverRequestStatus.CANCELLED.value
            and req.cancelled_reason is not None
            and req.cancellation_notified_at is None
        ),
        "confirmed_on_supervisor_device": req.confirmed_on_supervisor_device,
        "confirmed_via_call": req.confirmed_via_call,
        "confirmed_via_voice_screen": req.confirmed_via_voice_screen,
        "reply_transcript": req.reply_transcript,
        "reply_audio_url": f"/api/voice/cover-audio/{req.id}" if req.reply_audio_bytes else None,
        "plan_approved_at": (req.plan_approved_at.isoformat() + "Z") if req.plan_approved_at else None,
        "latest_call": (
            {
                "id": req.calls[0].id,
                "attempt_id": req.calls[0].attempt_id,
                "status": req.calls[0].status,
                "answer": req.calls[0].answer,
                "language_name": req.calls[0].language_name,
                "created_at": req.calls[0].created_at.isoformat() + "Z",
                "completed_at": (req.calls[0].completed_at.isoformat() + "Z") if req.calls[0].completed_at else None,
            }
            if req.calls
            else None
        ),
        "expires_at": req.expires_at.isoformat() + "Z",
        "revoked_at": (req.revoked_at.isoformat() + "Z") if req.revoked_at else None,
        "responded_at": (req.responded_at.isoformat() + "Z") if req.responded_at else None,
        "whatsapp_cover": wa_cover,
        "whatsapp_cancellation": wa_cancel,
        "cover_link": wa_cover["link"] if wa_cover else (wa_cancel["link"] if wa_cancel else None),
    }


def _serialize_absence_summary(ab: Absence, workers_map: dict[int, Worker], assignments: list[Assignment]) -> dict[str, Any]:
    gap_row = next(
        (a for a in assignments if a.worker_id == ab.worker_id and a.date == ab.date and a.shift_id == ab.shift_id),
        None,
    )
    w = workers_map.get(ab.worker_id) or ab.worker
    return {
        "id": ab.id,
        "worker_id": ab.worker_id,
        "worker_name": w.name,
        "worker_language": w.language,
        "date": ab.date.isoformat(),
        "shift_id": ab.shift_id,
        "machine_id": gap_row.machine_id if gap_row else None,
        "reason": ab.reason,
        "status": ab.status,
        "created_at": ab.created_at.isoformat() + "Z",
        "updated_at": ab.updated_at.isoformat() + "Z",
        "has_audio": bool(ab.audio_bytes or ab.audio_path),
        "transcript": ab.transcript,
        "transcript_lang": ab.transcript_lang,
        "pending_request_count": sum(1 for r in ab.cover_requests if r.status in OPEN_COVER_STATUSES),
        "pending_notice_count": sum(
            1
            for r in ab.cover_requests
            if r.status == CoverRequestStatus.CANCELLED.value
            and r.cancelled_reason is not None
            and r.cancellation_notified_at is None
        ),
    }


@router.post("/login")
def supervisor_login(body: LoginRequest, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    ip = get_client_ip(request)
    token = verify_pin_and_issue_token(db, body.pin, ip)
    settings = get_settings(db)
    return {"token": token, "supervisor_language": settings.supervisor_language}


@router.get("/me")
def supervisor_me(_actor: str = Depends(require_supervisor), db: Session = Depends(get_db)) -> dict[str, Any]:
    settings = get_settings(db)
    today = today_ist()
    return {
        "authenticated": True,
        "supervisor_language": settings.supervisor_language,
        "today": today.isoformat(),
        "demo_date": demo_date_for(today).isoformat(),
    }


@router.get("/board")
def get_board(
    board_date: date | None = Query(default=None, alias="date"),
    _actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    # Enforce lazy timeout checks on every board load
    expire_overdue_requests(db)
    db.commit()

    today = today_ist()
    d_date = demo_date_for(today)
    target = board_date or d_date

    machines = db.scalars(select(Machine).order_by(Machine.sort_order, Machine.id)).all()
    shifts = db.scalars(select(Shift).order_by(Shift.sort_order, Shift.id)).all()
    workers_list = db.scalars(select(Worker)).all()
    workers_map = {w.id: w for w in workers_list}
    day_assignments = db.scalars(select(Assignment).where(Assignment.date == target)).all()
    all_assignments = db.scalars(select(Assignment)).all()

    day_absences = db.scalars(
        select(Absence).where(Absence.date == target, Absence.status.in_(ACTIVE_ABSENCE_STATUSES))
    ).all()
    absent_by_shift: dict[str, dict[int, Absence]] = {}
    for ab in day_absences:
        absent_by_shift.setdefault(ab.shift_id, {})[ab.worker_id] = ab

    grid: list[dict[str, Any]] = []
    for sh in shifts:
        shift_abs = absent_by_shift.get(sh.id, {})
        cells: list[dict[str, Any]] = []
        for m in machines:
            assigned_rows = [a for a in day_assignments if a.shift_id == sh.id and a.machine_id == m.id]
            assigned_workers = []
            present_count = 0
            for a in assigned_rows:
                w = workers_map[a.worker_id]
                ab = shift_abs.get(w.id)
                is_absent = ab is not None and ab.status != AbsenceStatus.CONFIRMED.value
                if w.active and not is_absent:
                    present_count += 1
                assigned_workers.append(
                    {
                        "assignment_id": a.id,
                        "worker_id": w.id,
                        "name": w.name,
                        "language": w.language,
                        "has_smartphone": w.has_smartphone,
                        "is_absent": is_absent,
                        "absence_id": ab.id if ab else None,
                        "absence_status": ab.status if ab else None,
                    }
                )
            gap = max(0, m.staff_required - present_count)
            cells.append(
                {
                    "machine_id": m.id,
                    "staff_required": m.staff_required,
                    "present_count": present_count,
                    "gap": gap,
                    "workers": assigned_workers,
                }
            )
        grid.append(
            {
                "shift_id": sh.id,
                "start_time": sh.start_time,
                "end_time": sh.end_time,
                "cells": cells,
            }
        )

    open_absences = db.scalars(
        select(Absence)
        .where(
            Absence.status.notin_(
                [
                    AbsenceStatus.CONFIRMED.value,
                    AbsenceStatus.REJECTED.value,
                    AbsenceStatus.CANCELLED.value,
                ]
            )
        )
        .order_by(Absence.date, Absence.id.desc())
    ).all()

    settings = get_settings(db)
    pending_notices = []
    for ab in db.scalars(select(Absence).order_by(Absence.id.desc())).all():
        for req in ab.cover_requests:
            if (
                req.status == CoverRequestStatus.CANCELLED.value
                and req.cancelled_reason in {"partner_declined", "partner_expired", "superseded"}
                and req.cancellation_notified_at is None
            ):
                pending_notices.append(_serialize_cover_request(req, ab, settings.supervisor_language, workers_map))

    return {
        "date": target.isoformat(),
        "today": today.isoformat(),
        "demo_date": d_date.isoformat(),
        "machines": [{"id": m.id, "name": m.name, "staff_required": m.staff_required} for m in machines],
        "shifts": [
            {"id": s.id, "name": s.name, "start_time": s.start_time, "end_time": s.end_time} for s in shifts
        ],
        "grid": grid,
        "open_absences": [_serialize_absence_summary(ab, workers_map, all_assignments) for ab in open_absences],
        "pending_cancellation_notices": pending_notices,
    }


@router.get("/workers")
def list_workers(_actor: str = Depends(require_supervisor), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    workers = db.scalars(select(Worker).order_by(Worker.name)).all()
    now = utcnow_naive()
    return [_serialize_worker(w, now) for w in workers]


@router.post("/workers", status_code=status.HTTP_201_CREATED)
def create_worker(
    body: WorkerCreate,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    machines = db.scalars(select(Machine).where(Machine.id.in_(body.skill_ids))).all() if body.skill_ids else []
    w = Worker(
        name=body.name.strip(),
        phone=body.phone.strip(),
        language=body.language,
        has_smartphone=body.has_smartphone,
        active=True,
        pin_hash=hash_pin(body.pin),
        skills=list(machines),
    )
    db.add(w)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail={"code": "worker_name_exists"})
    create_portal_link(db, w.id, actor=actor)
    write_audit(db, actor=actor, action="worker_created", after={"worker_id": w.id, "name": w.name})
    db.commit()
    db.refresh(w)
    return _serialize_worker(w)


@router.patch("/workers/{worker_id}")
def update_worker(
    worker_id: int,
    body: WorkerUpdate,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    w = db.get(Worker, worker_id)
    if w is None:
        raise HTTPException(status_code=404, detail={"code": "worker_not_found"})
    before = {"name": w.name, "phone": w.phone, "language": w.language, "active": w.active, "skills": sorted(w.skill_ids)}
    if body.name is not None:
        w.name = body.name.strip()
    if body.phone is not None:
        w.phone = body.phone.strip()
    if body.language is not None:
        w.language = body.language
    if body.has_smartphone is not None:
        w.has_smartphone = body.has_smartphone
    if body.active is not None:
        w.active = body.active
    if body.pin is not None:
        w.pin_hash = hash_pin(body.pin)
    if body.skill_ids is not None:
        w.skills = list(db.scalars(select(Machine).where(Machine.id.in_(body.skill_ids))).all()) if body.skill_ids else []
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail={"code": "worker_name_exists"})
    after = {"name": w.name, "phone": w.phone, "language": w.language, "active": w.active, "skills": sorted(w.skill_ids)}
    write_audit(db, actor=actor, action="worker_updated", before=before, after=after)
    db.commit()
    db.refresh(w)
    return _serialize_worker(w)


@router.post("/workers/{worker_id}/portal-link")
def issue_worker_portal_link(
    worker_id: int,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    w = db.get(Worker, worker_id)
    if w is None:
        raise HTTPException(status_code=404, detail={"code": "worker_not_found"})
    link = create_portal_link(db, worker_id, actor=actor)
    db.commit()
    wa = build_portal_whatsapp_link(w.phone, w.name, w.language, link.token)
    return {
        "id": link.id,
        "token": link.token,
        "url": portal_url(link.token),
        "expires_at": link.expires_at.isoformat() + "Z",
        "whatsapp_url": wa["url"],
    }


@router.post("/portal-links/{link_id}/revoke")
def revoke_worker_portal_link(
    link_id: int,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        link = revoke_portal_link(db, link_id, actor=actor)
    except WorkflowError as exc:
        raise HTTPException(status_code=404, detail={"code": "portal_link_not_found", "message": str(exc)})
    db.commit()
    return {"id": link.id, "revoked_at": link.revoked_at.isoformat() + "Z" if link.revoked_at else None}


@router.get("/setup")
def get_setup(_actor: str = Depends(require_supervisor), db: Session = Depends(get_db)) -> dict[str, Any]:
    settings = get_settings(db)
    machines = db.scalars(select(Machine).order_by(Machine.sort_order, Machine.id)).all()
    shifts = db.scalars(select(Shift).order_by(Shift.sort_order, Shift.id)).all()
    return {
        "settings": {
            "min_rest_hours": settings.min_rest_hours,
            "max_weekly_hours": settings.max_weekly_hours,
            "reply_timeout_minutes": settings.reply_timeout_minutes,
            "portal_link_expiry_days": settings.portal_link_expiry_days,
            "supervisor_language": settings.supervisor_language,
        },
        "machines": [
            {"id": m.id, "name": m.name, "staff_required": m.staff_required, "sort_order": m.sort_order}
            for m in machines
        ],
        "shifts": [
            {
                "id": s.id,
                "name": s.name,
                "start_time": s.start_time,
                "end_time": s.end_time,
                "sort_order": s.sort_order,
            }
            for s in shifts
        ],
    }


@router.put("/settings")
def update_settings(
    body: SettingsUpdate,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    s = get_settings(db)
    before = {
        "min_rest_hours": s.min_rest_hours,
        "max_weekly_hours": s.max_weekly_hours,
        "reply_timeout_minutes": s.reply_timeout_minutes,
        "portal_link_expiry_days": s.portal_link_expiry_days,
        "supervisor_language": s.supervisor_language,
    }
    for field in ("min_rest_hours", "max_weekly_hours", "reply_timeout_minutes", "portal_link_expiry_days", "supervisor_language"):
        val = getattr(body, field)
        if val is not None:
            setattr(s, field, val)
    after = {
        "min_rest_hours": s.min_rest_hours,
        "max_weekly_hours": s.max_weekly_hours,
        "reply_timeout_minutes": s.reply_timeout_minutes,
        "portal_link_expiry_days": s.portal_link_expiry_days,
        "supervisor_language": s.supervisor_language,
    }
    write_audit(db, actor=actor, action="settings_updated", before=before, after=after)
    db.commit()
    return after


@router.post("/machines", status_code=status.HTTP_201_CREATED)
def create_machine(body: MachineCreate, actor: str = Depends(require_supervisor), db: Session = Depends(get_db)) -> dict[str, Any]:
    if db.get(Machine, body.id) is not None:
        raise HTTPException(status_code=409, detail={"code": "machine_id_exists"})
    m = Machine(id=body.id, name=body.name.strip(), staff_required=body.staff_required, sort_order=body.sort_order)
    db.add(m)
    write_audit(db, actor=actor, action="machine_created", after={"id": m.id, "staff_required": m.staff_required})
    db.commit()
    return {"id": m.id, "name": m.name, "staff_required": m.staff_required, "sort_order": m.sort_order}


@router.patch("/machines/{machine_id}")
def update_machine(
    machine_id: str,
    body: MachineUpdate,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    m = db.get(Machine, machine_id)
    if m is None:
        raise HTTPException(status_code=404, detail={"code": "machine_not_found"})
    before = {"name": m.name, "staff_required": m.staff_required, "sort_order": m.sort_order}
    if body.name is not None:
        m.name = body.name.strip()
    if body.staff_required is not None:
        m.staff_required = body.staff_required
    if body.sort_order is not None:
        m.sort_order = body.sort_order
    after = {"name": m.name, "staff_required": m.staff_required, "sort_order": m.sort_order}
    write_audit(db, actor=actor, action="machine_updated", before=before, after=after)
    db.commit()
    return {"id": m.id, "name": m.name, "staff_required": m.staff_required, "sort_order": m.sort_order}


@router.post("/shifts", status_code=status.HTTP_201_CREATED)
def create_shift(body: ShiftCreate, actor: str = Depends(require_supervisor), db: Session = Depends(get_db)) -> dict[str, Any]:
    if db.get(Shift, body.id) is not None:
        raise HTTPException(status_code=409, detail={"code": "shift_id_exists"})
    s = Shift(id=body.id, name=body.name.strip(), start_time=body.start_time, end_time=body.end_time, sort_order=body.sort_order)
    db.add(s)
    write_audit(db, actor=actor, action="shift_created", after={"id": s.id, "start": s.start_time, "end": s.end_time})
    db.commit()
    return {"id": s.id, "name": s.name, "start_time": s.start_time, "end_time": s.end_time, "sort_order": s.sort_order}


@router.patch("/shifts/{shift_id}")
def update_shift(
    shift_id: str,
    body: ShiftUpdate,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    s = db.get(Shift, shift_id)
    if s is None:
        raise HTTPException(status_code=404, detail={"code": "shift_not_found"})
    before = {"name": s.name, "start_time": s.start_time, "end_time": s.end_time, "sort_order": s.sort_order}
    if body.name is not None:
        s.name = body.name.strip()
    if body.start_time is not None:
        s.start_time = body.start_time
    if body.end_time is not None:
        s.end_time = body.end_time
    if body.sort_order is not None:
        s.sort_order = body.sort_order
    after = {"name": s.name, "start_time": s.start_time, "end_time": s.end_time, "sort_order": s.sort_order}
    write_audit(db, actor=actor, action="shift_updated", before=before, after=after)
    db.commit()
    return {"id": s.id, "name": s.name, "start_time": s.start_time, "end_time": s.end_time, "sort_order": s.sort_order}


@router.get("/roster")
def get_roster(
    roster_date: date | None = Query(default=None, alias="date"),
    _actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    target = roster_date or demo_date_for(today_ist())
    assignments = db.scalars(select(Assignment).where(Assignment.date == target)).all()
    all_assignments = db.scalars(select(Assignment)).all()
    shifts = db.scalars(select(Shift).order_by(Shift.sort_order, Shift.id)).all()
    machines = db.scalars(select(Machine).order_by(Machine.sort_order, Machine.id)).all()
    workers = db.scalars(select(Worker).order_by(Worker.name)).all()
    workers_snaps, _machines_snaps, shifts_snaps, snaps, limits, _ = _snapshot_db(db, target, shifts[0].id if shifts else "morning")

    worker_hours = {
        w.id: round(max_rolling_7day_hours(w.id, target, snaps, shifts_snaps), 1)
        for w in workers
    }
    return {
        "date": target.isoformat(),
        "shifts": [{"id": s.id, "name": s.name, "start_time": s.start_time, "end_time": s.end_time} for s in shifts],
        "machines": [{"id": m.id, "name": m.name, "staff_required": m.staff_required} for m in machines],
        "workers": [
            {
                "id": w.id,
                "name": w.name,
                "language": w.language,
                "active": w.active,
                "skill_ids": sorted(w.skill_ids),
                "rolling_7d_hours": worker_hours[w.id],
                "max_weekly_hours": limits.max_weekly_hours,
            }
            for w in workers
        ],
        "assignments": [
            {
                "id": a.id,
                "date": a.date.isoformat(),
                "shift_id": a.shift_id,
                "machine_id": a.machine_id,
                "worker_id": a.worker_id,
                "worker_name": workers_snaps[a.worker_id].name,
            }
            for a in assignments
        ],
    }


@router.post("/roster", status_code=status.HTTP_201_CREATED)
def add_roster_assignment(
    body: AssignmentCreate,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if db.get(Worker, body.worker_id) is None or db.get(Shift, body.shift_id) is None or db.get(Machine, body.machine_id) is None:
        raise HTTPException(status_code=404, detail={"code": "invalid_reference"})

    settings = get_settings(db)
    workers, _machines, shifts, snaps, limits, absent_ids = _snapshot_db(db, body.date, body.shift_id)
    reasons = _check_worker_for_slot(
        worker=workers[body.worker_id],
        target_date=body.date,
        target_shift=shifts[body.shift_id],
        target_machine_id=body.machine_id,
        assignments=snaps,
        shifts=shifts,
        limits=limits,
        absent_worker_id=-1,
        absent_on_shift_worker_ids=absent_ids,
        excluded_declined_ids=set(),
        excluded_timed_out_ids=set(),
    )
    row = Assignment(date=body.date, shift_id=body.shift_id, machine_id=body.machine_id, worker_id=body.worker_id)
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail={"code": "assignment_exists"})

    warnings = [
        {"code": r.code, "params": r.params, "message": _localize_reason(settings.supervisor_language, r.to_dict())}
        for r in reasons
    ]
    write_audit(
        db,
        actor=actor,
        action="roster_assigned",
        after={
            "assignment_id": row.id,
            "date": body.date.isoformat(),
            "shift_id": body.shift_id,
            "machine_id": body.machine_id,
            "worker_id": body.worker_id,
            "warnings": [r.code for r in reasons],
        },
    )
    db.commit()
    return {
        "id": row.id,
        "date": row.date.isoformat(),
        "shift_id": row.shift_id,
        "machine_id": row.machine_id,
        "worker_id": row.worker_id,
        "warnings": warnings,
    }


@router.delete("/roster/{assignment_id}")
def delete_roster_assignment(
    assignment_id: int,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    row = db.get(Assignment, assignment_id)
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "assignment_not_found"})
    before = {
        "id": row.id,
        "date": row.date.isoformat(),
        "shift_id": row.shift_id,
        "machine_id": row.machine_id,
        "worker_id": row.worker_id,
    }
    db.delete(row)
    write_audit(db, actor=actor, action="roster_removed", before=before)
    db.commit()
    return {"deleted": True, "id": assignment_id}


@router.get("/absences")
def list_absences(_actor: str = Depends(require_supervisor), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    expire_overdue_requests(db)
    db.commit()
    workers_map = {w.id: w for w in db.scalars(select(Worker)).all()}
    all_assignments = db.scalars(select(Assignment)).all()
    absences = db.scalars(select(Absence).order_by(Absence.id.desc())).all()
    return [_serialize_absence_summary(ab, workers_map, all_assignments) for ab in absences]


@router.post("/absences", status_code=status.HTTP_201_CREATED)
def supervisor_create_absence(
    body: SupervisorAbsenceCreate,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        absence, _reqs = report_absence(
            db,
            worker_id=body.worker_id,
            absence_date=body.date,
            shift_id=body.shift_id,
            actor=actor,
            reason=body.reason,
        )
    except WorkflowError as exc:
        raise HTTPException(status_code=400, detail={"code": "workflow_error", "message": str(exc)})
    db.commit()
    return get_absence_detail(absence.id, actor, db)


@router.get("/absences/{absence_id}")
def get_absence_detail(
    absence_id: int,
    _actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    expire_overdue_requests(db, absence_id=absence_id)
    db.commit()

    ab = db.get(Absence, absence_id)
    if ab is None:
        raise HTTPException(status_code=404, detail={"code": "absence_not_found"})

    settings = get_settings(db)
    sup_lang = settings.supervisor_language
    workers_map = {w.id: w for w in db.scalars(select(Worker)).all()}
    all_assignments = db.scalars(select(Assignment)).all()
    summary = _serialize_absence_summary(ab, workers_map, all_assignments)

    requests_out = [
        _serialize_cover_request(r, ab, sup_lang, workers_map)
        for r in sorted(ab.cover_requests, key=lambda x: x.id, reverse=True)
    ]

    # Group most recent plan requests together for clarity
    latest_plan_key = requests_out[0]["plan_key"] if requests_out else None
    active_plan_requests = [r for r in requests_out if r["plan_key"] == latest_plan_key] if latest_plan_key else []

    rejections_out = []
    for item in ab.last_rejection_reasons or []:
        rejections_out.append(
            {
                "worker_id": item["worker_id"],
                "worker_name": item["worker_name"],
                "reasons": [
                    {
                        "code": r["code"],
                        "params": r.get("params") or {},
                        "message": _localize_reason(sup_lang, r),
                    }
                    for r in item.get("reasons", [])
                ],
            }
        )

    return {
        **summary,
        "translated_transcript": (ab.transcript_translations or {}).get(sup_lang),
        "audio_url": f"/api/voice/audio/{ab.id}" if (ab.audio_bytes or ab.audio_path) else None,
        "active_plan_key": latest_plan_key,
        "active_plan_requests": active_plan_requests,
        "all_requests": requests_out,
        "rejections": rejections_out,
    }


@router.post("/absences/{absence_id}/approve-leave")
def approve_leave_route(
    absence_id: int,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        approve_leave(db, absence_id, actor=actor)
    except WorkflowError as exc:
        raise HTTPException(status_code=400, detail={"code": "workflow_error", "message": str(exc)})
    db.commit()
    return get_absence_detail(absence_id, actor, db)


@router.post("/absences/{absence_id}/reject-leave")
def reject_leave_route(
    absence_id: int,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        reject_leave(db, absence_id, actor=actor)
    except WorkflowError as exc:
        raise HTTPException(status_code=404, detail={"code": "absence_not_found", "message": str(exc)})
    db.commit()
    return get_absence_detail(absence_id, actor, db)


@router.post("/absences/{absence_id}/final-confirm")
def final_confirm_route(
    absence_id: int,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        outcome = final_confirm_absence(db, absence_id, actor=actor)
    except WorkflowError as exc:
        raise HTTPException(status_code=404, detail={"code": "absence_not_found", "message": str(exc)})
    db.commit()
    detail = get_absence_detail(absence_id, actor, db)
    return {"approved": outcome.approved, "changed": outcome.changed, "errors": outcome.errors, "absence": detail}


@router.post("/absences/{absence_id}/mark-uncovered")
def mark_uncovered_route(
    absence_id: int,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        mark_leave_uncovered(db, absence_id, actor=actor)
    except WorkflowError as exc:
        raise HTTPException(status_code=404, detail={"code": "absence_not_found", "message": str(exc)})
    db.commit()
    return get_absence_detail(absence_id, actor, db)


@router.post("/absences/{absence_id}/cancel")
def cancel_absence_route(
    absence_id: int,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        cancel_absence(db, absence_id, actor=actor)
    except WorkflowError as exc:
        raise HTTPException(status_code=404, detail={"code": "absence_not_found", "message": str(exc)})
    db.commit()
    return get_absence_detail(absence_id, actor, db)


@router.post("/cover-requests/{request_id}/device-respond")
def supervisor_device_respond(
    request_id: int,
    body: DeviceRespondRequest,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    req = db.get(CoverRequest, request_id)
    if req is None:
        raise HTTPException(status_code=404, detail={"code": "cover_request_not_found"})
    if req.status not in OPEN_COVER_STATUSES:
        raise HTTPException(status_code=400, detail={"code": "cover_request_not_open"})
    try:
        outcome = respond_to_cover_request(
            db,
            token=req.token,
            decision=body.decision,
            actor=f"{actor}:device",
            on_supervisor_device=True,
        )
    except WorkflowError as exc:
        raise HTTPException(status_code=400, detail={"code": "workflow_error", "message": str(exc)})
    db.commit()
    return {
        "changed": outcome.changed,
        "status": outcome.request.status,
        "confirmed_on_supervisor_device": outcome.request.confirmed_on_supervisor_device,
        "absence": get_absence_detail(outcome.absence.id, actor, db),
    }


@router.post("/cover-requests/{request_id}/revoke")
def revoke_cover_request_link(
    request_id: int,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        req = revoke_cover_link(db, request_id, actor=actor)
    except WorkflowError as exc:
        raise HTTPException(status_code=404, detail={"code": "cover_request_not_found", "message": str(exc)})
    db.commit()
    return {"id": req.id, "revoked_at": req.revoked_at.isoformat() + "Z" if req.revoked_at else None}


@router.post("/cover-requests/{request_id}/mark-notified")
def mark_notice_sent(
    request_id: int,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        req = mark_cancellation_notified(db, request_id, actor=actor)
    except WorkflowError as exc:
        raise HTTPException(status_code=404, detail={"code": "cover_request_not_found", "message": str(exc)})
    db.commit()
    return {
        "id": req.id,
        "cancellation_notified_at": req.cancellation_notified_at.isoformat() + "Z" if req.cancellation_notified_at else None,
    }


@router.get("/audit-logs")
def list_audit_logs(
    limit: int = Query(default=200, ge=1, le=500),
    _actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)).all()
    return [
        {
            "id": r.id,
            "created_at": r.created_at.isoformat() + "Z",
            "actor": r.actor,
            "action": r.action,
            "before": r.before_json,
            "after": r.after_json,
        }
        for r in rows
    ]


@router.post("/reset-demo")
def reset_demo_route(
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    demo_day = reset_demo(db, actor=actor)
    db.commit()
    return {"reset": True, "demo_date": demo_day.isoformat()}
