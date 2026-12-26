"""Worker API routes: authenticated phone+PIN login (strictly scoped) + backup capability links."""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth import get_client_ip, require_worker, verify_worker_and_issue_token
from backend.app.config import today_ist, utcnow_naive
from backend.app.db import get_db
from backend.app.models import (
    Absence,
    Assignment,
    CoverRequest,
    CoverRequestStatus,
    Shift,
    VoiceDraftClip,
    Worker,
)
from backend.app.schemas import WorkerLoginRequest
from backend.app.workflow import (
    ACTIVE_ABSENCE_STATUSES,
    OPEN_COVER_STATUSES,
    WorkflowError,
    expire_overdue_requests,
    report_absence,
    resolve_portal_link,
    respond_to_cover_request,
)

router = APIRouter(prefix="/api/worker", tags=["worker"])


class WorkerAbsenceReport(BaseModel):
    date: date
    shift_id: str = Field(min_length=1, max_length=64)
    reason: str | None = Field(default=None, max_length=500)
    audio_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    transcript: str | None = Field(default=None, max_length=2000)
    transcript_lang: str | None = Field(default=None, max_length=16)


class WorkerRespondBody(BaseModel):
    decision: str = Field(pattern=r"^(accept|decline)$")
    via_voice_screen: bool = False
    reply_transcript: str | None = Field(default=None, max_length=2000)
    reply_audio_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


class ReadyToggleBody(BaseModel):
    ready_for_calls: bool


def _serialize_cover_for_worker(req: CoverRequest, absence: Absence, shifts_map: dict[str, Shift], db: Session) -> dict[str, Any]:
    my_move = next((m for m in req.proposed_moves if int(m["worker_id"]) == req.worker_asked_id), None)
    shift = shifts_map.get(absence.shift_id)
    current_assignments = db.scalars(
        select(Assignment).where(
            Assignment.worker_id == req.worker_asked_id,
            Assignment.date == absence.date,
            Assignment.shift_id == absence.shift_id,
        )
    ).all()
    return {
        "id": req.id,
        "token": req.token,
        "status": req.status,
        "cancelled_reason": req.cancelled_reason,
        "confirmed_on_supervisor_device": req.confirmed_on_supervisor_device,
        "confirmed_via_call": req.confirmed_via_call,
        "confirmed_via_voice_screen": req.confirmed_via_voice_screen,
        "expires_at": req.expires_at.isoformat() + "Z",
        "responded_at": (req.responded_at.isoformat() + "Z") if req.responded_at else None,
        "date": absence.date.isoformat(),
        "shift_id": absence.shift_id,
        "shift_start_time": shift.start_time if shift else "",
        "shift_end_time": shift.end_time if shift else "",
        "absence_status": absence.status,
        "move": my_move,
        "current_machine_ids": [a.machine_id for a in current_assignments],
        "worker": {
            "id": req.worker_asked.id,
            "name": req.worker_asked.name,
            "language": req.worker_asked.language,
        },
    }


def _build_worker_dashboard(worker: Worker, db: Session) -> dict[str, Any]:
    today = today_ist()
    shifts_map = {s.id: s for s in db.scalars(select(Shift)).all()}

    upcoming = db.scalars(
        select(Assignment)
        .where(Assignment.worker_id == worker.id, Assignment.date >= today)
        .order_by(Assignment.date.asc(), Assignment.shift_id.asc())
    ).all()

    absences = db.scalars(
        select(Absence)
        .where(Absence.worker_id == worker.id)
        .order_by(Absence.date.desc(), Absence.id.desc())
        .limit(10)
    ).all()
    abs_by_slot = {(a.date, a.shift_id): a for a in absences if a.status in ACTIVE_ABSENCE_STATUSES}

    upcoming_out = []
    for a in upcoming:
        sh = shifts_map.get(a.shift_id)
        ab = abs_by_slot.get((a.date, a.shift_id))
        upcoming_out.append(
            {
                "assignment_id": a.id,
                "date": a.date.isoformat(),
                "shift_id": a.shift_id,
                "shift_start_time": sh.start_time if sh else "",
                "shift_end_time": sh.end_time if sh else "",
                "machine_id": a.machine_id,
                "absence_id": ab.id if ab else None,
                "absence_status": ab.status if ab else None,
            }
        )

    my_requests = db.scalars(
        select(CoverRequest)
        .where(
            CoverRequest.worker_asked_id == worker.id,
            CoverRequest.revoked_at.is_(None),
            CoverRequest.status.in_(
                [
                    CoverRequestStatus.CALLING.value,
                    CoverRequestStatus.PENDING.value,
                    CoverRequestStatus.ACCEPTED.value,
                    CoverRequestStatus.CANCELLED.value,
                ]
            ),
        )
        .order_by(CoverRequest.id.desc())
        .limit(10)
    ).all()

    incoming_calls = []
    cover_out = []
    for req in my_requests:
        ab = db.get(Absence, req.absence_id)
        if ab is None:
            continue
        ser = _serialize_cover_for_worker(req, ab, shifts_map, db)
        if req.status in OPEN_COVER_STATUSES:
            incoming_calls.append(ser)
        cover_out.append(ser)

    return {
        "worker": {
            "id": worker.id,
            "name": worker.name,
            "phone": worker.phone,
            "language": worker.language,
            "ready_for_calls": worker.ready_for_calls,
        },
        "today": today.isoformat(),
        "upcoming_shifts": upcoming_out,
        "absences": [
            {
                "id": ab.id,
                "date": ab.date.isoformat(),
                "shift_id": ab.shift_id,
                "reason": ab.reason,
                "status": ab.status,
                "transcript": ab.transcript,
            }
            for ab in absences
        ],
        "incoming_calls": incoming_calls,
        "cover_requests": cover_out,
    }


@router.post("/login")
def worker_login(body: WorkerLoginRequest, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    ip = get_client_ip(request)
    token, worker = verify_worker_and_issue_token(db, body.phone, body.pin, ip)
    return {
        "token": token,
        "worker": {
            "id": worker.id,
            "name": worker.name,
            "language": worker.language,
        },
    }


@router.get("/me")
def get_my_worker_dashboard(
    worker_id: int = Depends(require_worker),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    expire_overdue_requests(db)
    db.commit()
    worker = db.get(Worker, worker_id)
    if worker is None or not worker.active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "worker_inactive"})
    return _build_worker_dashboard(worker, db)


@router.post("/me/ready")
def toggle_ready_for_calls(
    body: ReadyToggleBody,
    worker_id: int = Depends(require_worker),
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    worker = db.get(Worker, worker_id)
    if worker is None or not worker.active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "worker_inactive"})
    worker.ready_for_calls = body.ready_for_calls
    db.commit()
    return {"ready_for_calls": worker.ready_for_calls}


@router.post("/me/requests", status_code=status.HTTP_201_CREATED)
def worker_me_create_leave_request(
    body: WorkerAbsenceReport,
    worker_id: int = Depends(require_worker),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    worker = db.get(Worker, worker_id)
    if worker is None or not worker.active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "worker_inactive"})

    audio_bytes: bytes | None = None
    audio_mime: str | None = None
    if body.audio_id:
        clip = db.get(VoiceDraftClip, body.audio_id)
        if clip is not None and clip.worker_id == worker_id:
            audio_bytes = clip.audio_bytes
            audio_mime = clip.audio_mime
            db.delete(clip)

    try:
        absence, _ = report_absence(
            db,
            worker_id=worker.id,
            absence_date=body.date,
            shift_id=body.shift_id,
            actor=f"worker:{worker.id}",
            reason=body.reason.strip() if body.reason else None,
            transcript=body.transcript.strip() if body.transcript else None,
            transcript_lang=body.transcript_lang,
            audio_bytes=audio_bytes,
            audio_mime=audio_mime,
        )
    except WorkflowError as exc:
        raise HTTPException(status_code=400, detail={"code": "workflow_error", "message": str(exc)})
    db.commit()
    return {
        "id": absence.id,
        "date": absence.date.isoformat(),
        "shift_id": absence.shift_id,
        "reason": absence.reason,
        "status": absence.status,
    }


@router.post("/me/calls/{request_id}/respond")
def worker_me_respond_call(
    request_id: int,
    body: WorkerRespondBody,
    worker_id: int = Depends(require_worker),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    req = db.get(CoverRequest, request_id)
    if req is None:
        raise HTTPException(status_code=404, detail={"code": "cover_request_not_found"})
    if req.worker_asked_id != worker_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"code": "not_your_request"})

    reply_audio_bytes: bytes | None = None
    reply_audio_mime: str | None = None
    if body.reply_audio_id:
        clip = db.get(VoiceDraftClip, body.reply_audio_id)
        if clip is not None and clip.worker_id == worker_id:
            reply_audio_bytes = clip.audio_bytes
            reply_audio_mime = clip.audio_mime
            db.delete(clip)

    try:
        outcome = respond_to_cover_request(
            db,
            token=req.token,
            decision=body.decision,
            actor=f"worker:{worker_id}",
            via_voice_screen=body.via_voice_screen,
            reply_transcript=body.reply_transcript,
            reply_audio_bytes=reply_audio_bytes,
            reply_audio_mime=reply_audio_mime,
        )
    except WorkflowError as exc:
        raise HTTPException(status_code=400, detail={"code": "workflow_error", "message": str(exc)})
    db.commit()
    shifts_map = {s.id: s for s in db.scalars(select(Shift)).all()}
    return {
        "changed": outcome.changed,
        "request": _serialize_cover_for_worker(outcome.request, outcome.absence, shifts_map, db),
    }


# --- Backup WhatsApp capability links (kept working alongside authenticated worker login) ---

@router.get("/portal/{token}")
def get_worker_portal(token: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    now = utcnow_naive()
    link = resolve_portal_link(db, token, now=now)
    if link is None:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail={"code": "link_expired_or_revoked"})
    expire_overdue_requests(db, now=now)
    db.commit()
    worker = db.get(Worker, link.worker_id)
    if worker is None or not worker.active:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail={"code": "worker_inactive"})
    data = _build_worker_dashboard(worker, db)
    data["link_expires_at"] = link.expires_at.isoformat() + "Z"
    return data


@router.post("/portal/{token}/absences", status_code=status.HTTP_201_CREATED)
def worker_report_absence(token: str, body: WorkerAbsenceReport, db: Session = Depends(get_db)) -> dict[str, Any]:
    now = utcnow_naive()
    link = resolve_portal_link(db, token, now=now)
    if link is None:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail={"code": "link_expired_or_revoked"})
    worker = db.get(Worker, link.worker_id)
    if worker is None or not worker.active:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail={"code": "worker_inactive"})
    try:
        absence, _ = report_absence(
            db,
            worker_id=worker.id,
            absence_date=body.date,
            shift_id=body.shift_id,
            actor=f"worker:{worker.id}",
            reason=body.reason.strip() if body.reason else None,
            now=now,
        )
    except WorkflowError as exc:
        raise HTTPException(status_code=400, detail={"code": "workflow_error", "message": str(exc)})
    db.commit()
    return {
        "id": absence.id,
        "date": absence.date.isoformat(),
        "shift_id": absence.shift_id,
        "reason": absence.reason,
        "status": absence.status,
    }


@router.get("/cover/{token}")
def get_cover_request(token: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    now = utcnow_naive()
    req = db.scalar(select(CoverRequest).where(CoverRequest.token == token))
    if req is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"code": "cover_link_not_found"})
    if req.revoked_at is not None:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail={"code": "cover_link_revoked"})
    expire_overdue_requests(db, absence_id=req.absence_id, now=now)
    db.commit()
    db.refresh(req)
    absence = db.get(Absence, req.absence_id)
    assert absence is not None
    shifts_map = {s.id: s for s in db.scalars(select(Shift)).all()}
    return _serialize_cover_for_worker(req, absence, shifts_map, db)


@router.post("/cover/{token}/respond")
def worker_respond_cover(token: str, body: WorkerRespondBody, db: Session = Depends(get_db)) -> dict[str, Any]:
    now = utcnow_naive()
    req = db.scalar(select(CoverRequest).where(CoverRequest.token == token))
    if req is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"code": "cover_link_not_found"})
    if req.revoked_at is not None:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail={"code": "cover_link_revoked"})
    try:
        outcome = respond_to_cover_request(
            db,
            token=token,
            decision=body.decision,
            actor=f"worker:{req.worker_asked_id}",
            on_supervisor_device=False,
            via_voice_screen=body.via_voice_screen,
            reply_transcript=body.reply_transcript,
            now=now,
        )
    except WorkflowError as exc:
        raise HTTPException(status_code=400, detail={"code": "workflow_error", "message": str(exc)})
    db.commit()
    shifts_map = {s.id: s for s in db.scalars(select(Shift)).all()}
    return {
        "changed": outcome.changed,
        "request": _serialize_cover_for_worker(outcome.request, outcome.absence, shifts_map, db),
    }
