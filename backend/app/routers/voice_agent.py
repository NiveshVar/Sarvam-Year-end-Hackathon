"""Routes for Sarvam Voice Agents outbound cover calls and webhook callbacks.

Rules enforced:
- Every outbound call dials TEST_CALL_NUMBER from env, never a worker's stored phone.
- Calls allowed ONLY after supervisor approves the plan (`pending` status).
- Webhook secret checked via X-Webhook-Secret header (preferred) or redacted query param.
- `yes` -> accepts & auto-confirms when all workers accept; `no` -> declines & sets needs_decision;
  `unclear` -> NEVER treated as yes, leaves pending.
"""

from __future__ import annotations

import hashlib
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
from backend.app.workflow import OPEN_COVER_STATUSES, WorkflowError, respond_to_cover_request, write_audit

router = APIRouter(tags=["voice-agent"])


@router.get("/api/supervisor/voice-agent/status")
def voice_agent_status(_actor: str = Depends(require_supervisor)) -> dict[str, bool]:
    cfg = get_config()
    return {
        "configured": cfg.voice_agent_configured,
        "test_call_number_set": bool(cfg.test_call_number.strip()),
    }


@router.post("/api/supervisor/cover-requests/{request_id}/call")
def call_worker_for_cover(
    request_id: int,
    actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    req = db.get(CoverRequest, request_id)
    if req is None:
        raise HTTPException(status_code=404, detail={"code": "cover_request_not_found"})
    if req.status not in OPEN_COVER_STATUSES:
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
            "used_test_number": True,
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

    Accepts X-Webhook-Secret header (preferred) or ?secret= query param (redacted from logs).
    """
    expected_secret = get_config().sarvam_va_webhook_secret.strip()
    if not expected_secret:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "invalid_webhook_secret"})

    raw_body = await request.body()
    sarvam_sig = (request.headers.get("sarvam-signature") or "").strip()
    sarvam_ts = (request.headers.get("sarvam-timestamp") or "").strip()
    supplied_secret = (request.headers.get("x-webhook-secret") or secret or "").strip()

    authorized = False
    if sarvam_sig and sarvam_ts:
        signed_payload = f"{sarvam_ts}.".encode("utf-8") + raw_body
        expected_hex = hmac.new(expected_secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
        candidate_hex = sarvam_sig.removeprefix("sha256=").strip()
        authorized = hmac.compare_digest(candidate_hex.lower(), expected_hex.lower())
    elif supplied_secret:
        authorized = hmac.compare_digest(supplied_secret, expected_secret)

    if not authorized:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "invalid_webhook_secret"})

    try:
        import json

        payload = json.loads(raw_body.decode("utf-8"))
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

    if call_row.completed_at is not None:
        return {"ok": True, "changed": False, "answer": call_row.answer}

    raw_status, answer = parse_webhook_answer(payload)
    now = utcnow_naive()
    call_row.status = raw_status
    call_row.answer = answer
    # Scrub any accidental secret field before persisting raw payload
    sanitized = {k: v for k, v in payload.items() if "secret" not in k.lower()}
    call_row.raw_webhook = sanitized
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
                via_call=True,
                now=now,
            )
            changed = outcome.changed
        except WorkflowError:
            changed = False

    db.commit()
    return {"ok": True, "changed": changed, "status": raw_status, "answer": answer}
