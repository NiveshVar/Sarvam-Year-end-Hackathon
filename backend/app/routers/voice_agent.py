"""Routes for Sarvam Voice Agents outbound cover calls and webhook callbacks."""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth import require_supervisor
from backend.app.config import get_config, utcnow_naive
from backend.app.db import get_db
from backend.app.i18n import translate
from backend.app.models import Absence, CoverCall, CoverRequest, CoverRequestStatus, Shift
from backend.app.routers.supervisor import get_absence_detail
from backend.app.voice_agent import (
    VoiceAgentError,
    initiate_cover_call,
    parse_webhook_answer,
)
from backend.app.workflow import WorkflowError, respond_to_cover_request, write_audit

router = APIRouter(tags=["voice-agent"])


@router.get("/api/supervisor/voice-agent/status")
def voice_agent_status(_actor: str = Depends(require_supervisor)) -> dict[str, bool]:
    return {"configured": get_config().voice_agent_configured}


@router.post("/api/supervisor/cover-requests/{request_id}/call")
def call_worker_for_cover(
    request_id: int,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    req = db.get(CoverRequest, request_id)
    if req is None:
        raise HTTPException(status_code=404, detail={"code": "cover_request_not_found"})
    if req.status != CoverRequestStatus.PENDING.value:
        raise HTTPException(status_code=400, detail={"code": "cover_request_not_pending"})

    absence = db.get(Absence, req.absence_id)
    assert absence is not None
    shift = db.get(Shift, absence.shift_id)
    worker = req.worker_asked
    my_move = next((m for m in req.proposed_moves if int(m["worker_id"]) == req.worker_asked_id), None)
    if my_move is None:
        raise HTTPException(status_code=400, detail={"code": "move_not_found"})

    lang = worker.language
    variables = {
        "worker_name": worker.name,
        "date": absence.date.isoformat(),
        "shift_name": translate(lang, f"shifts.{absence.shift_id}"),
        "start_time": shift.start_time if shift else "",
        "end_time": shift.end_time if shift else "",
        "machine": translate(lang, f"machines.{my_move['to_machine_id']}"),
    }

    try:
        placed = initiate_cover_call(
            phone_number=worker.phone,
            lang_code=lang,
            agent_variables=variables,
            cover_request_id=req.id,
        )
    except VoiceAgentError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": str(exc)})

    call_row = CoverCall(
        cover_request_id=req.id,
        attempt_id=placed["attempt_id"],
        phone_number=placed["phone_number"],
        language_name=placed["language_name"],
        status="initiated",
    )
    db.add(call_row)
    db.flush()

    write_audit(
        db,
        actor=actor,
        action="cover_call_initiated",
        after={
            "call_id": call_row.id,
            "attempt_id": call_row.attempt_id,
            "cover_request_id": req.id,
            "worker_id": worker.id,
            "language_name": call_row.language_name,
        },
    )
    db.commit()

    return {
        "call_id": call_row.id,
        "attempt_id": call_row.attempt_id,
        "status": call_row.status,
        "absence": get_absence_detail(absence.id, actor, db),
    }


@router.post("/api/voice-agent/webhook")
async def voice_agent_webhook(
    request: Request,
    secret: str = Query(default=""),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Receive outbound call outcome from Sarvam Voice Agents.

    Strictly validates `answer` in {"yes", "no", "unclear"}.
    Never treats silence, missing values, or failures as "yes".
    """
    expected_secret = get_config().sarvam_va_webhook_secret.strip()
    if not expected_secret or not secret or not hmac.compare_digest(secret, expected_secret):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "invalid_webhook_secret"})

    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail={"code": "invalid_json"})

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail={"code": "invalid_payload"})

    attempt_id = str(payload.get("attempt_id") or "").strip()
    if not attempt_id:
        raise HTTPException(status_code=400, detail={"code": "missing_attempt_id"})

    call_row = db.scalar(select(CoverCall).where(CoverCall.attempt_id == attempt_id))
    if call_row is None:
        raise HTTPException(status_code=404, detail={"code": "call_attempt_not_found"})

    # Idempotent: ignore duplicate completion callbacks for the same call attempt
    if call_row.completed_at is not None:
        return {"ok": True, "changed": False, "answer": call_row.answer}

    raw_status, answer = parse_webhook_answer(payload)
    now = utcnow_naive()
    call_row.status = raw_status
    call_row.answer = answer
    call_row.raw_webhook = payload
    call_row.completed_at = now

    req = db.get(CoverRequest, call_row.cover_request_id)
    assert req is not None

    write_audit(
        db,
        actor=f"voice_agent:{attempt_id}",
        action="cover_call_outcome",
        after={
            "call_id": call_row.id,
            "attempt_id": attempt_id,
            "cover_request_id": req.id,
            "status": raw_status,
            "answer": answer,
        },
        now=now,
    )

    changed = False
    if answer in {"yes", "no"}:
        decision = "accept" if answer == "yes" else "decline"
        try:
            outcome = respond_to_cover_request(
                db,
                token=req.token,
                decision=decision,
                actor=f"voice_agent:{attempt_id}",
                on_supervisor_device=False,
                now=now,
            )
            changed = outcome.changed
            if changed and decision == "accept":
                outcome.request.confirmed_via_call = True
        except WorkflowError:
            changed = False

    db.commit()
    return {"ok": True, "changed": changed, "status": raw_status, "answer": answer}
