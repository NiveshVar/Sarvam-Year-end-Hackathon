"""Voice routes (Sarvam STT, LLM extraction, Translate, and TTS) with safe fallbacks."""

from __future__ import annotations

import base64
import uuid
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth import require_supervisor, require_worker
from backend.app.config import get_config, today_ist, utcnow_naive
from backend.app.db import get_db
from backend.app.i18n import translate
from backend.app.models import Absence, CoverRequest, Shift, VoiceDraftClip, Worker
from backend.app.sarvam import (
    SarvamError,
    bcp47_to_short,
    extract_absence_intent,
    short_to_bcp47,
    synthesize_speech,
    transcribe_audio,
    translate_text,
)
from backend.app.workflow import OPEN_COVER_STATUSES, WorkflowError, report_absence, resolve_portal_link

router = APIRouter(tags=["voice"])

MAX_AUDIO_BYTES = 10 * 1024 * 1024  # 10 MB safety cap for 30s recording


class VoiceConfirmBody(BaseModel):
    audio_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}(\.[a-z0-9]{2,5})?$")
    date: date
    shift_id: str = Field(min_length=1, max_length=64)
    reason: str | None = Field(default=None, max_length=500)
    transcript: str | None = Field(default=None, max_length=2000)
    transcript_lang: str | None = Field(default=None, max_length=16)


def _mime_for_ext(ext: str) -> str:
    return {
        "wav": "audio/wav",
        "ogg": "audio/ogg",
        "m4a": "audio/mp4",
        "mp4": "audio/mp4",
        "mp3": "audio/mpeg",
    }.get(ext, "audio/webm")


def _save_audio_db(db: Session, worker_id: int, audio_bytes: bytes, ext: str) -> str:
    audio_id = uuid.uuid4().hex
    db.add(
        VoiceDraftClip(
            id=audio_id,
            worker_id=worker_id,
            audio_bytes=audio_bytes,
            audio_mime=_mime_for_ext(ext),
        )
    )
    db.commit()
    return audio_id


def _audio_ext_for_content_type(content_type: str, filename: str) -> str:
    ct = (content_type or "").lower()
    if "wav" in ct or filename.lower().endswith(".wav"):
        return "wav"
    if "ogg" in ct or filename.lower().endswith(".ogg"):
        return "ogg"
    if "mp4" in ct or "m4a" in ct or filename.lower().endswith((".m4a", ".mp4")):
        return "m4a"
    if "mpeg" in ct or "mp3" in ct or filename.lower().endswith(".mp3"):
        return "mp3"
    return "webm"


def _build_readback_text(lang: str, date_iso: str | None, shift_id: str | None, reason: str | None) -> str:
    if not date_iso or not shift_id:
        return translate(lang, "voice.readback_unclear")
    shift_label = translate(lang, f"shifts.{shift_id}")
    if reason:
        return translate(lang, "voice.readback_with_reason", date=date_iso, shift=shift_label, reason=reason)
    return translate(lang, "voice.readback_no_reason", date=date_iso, shift=shift_label)


@router.post("/api/worker/portal/{token}/voice-draft")
async def worker_voice_draft(
    token: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Transcribe up to 30s audio, extract intent/date/shift/reason, and synthesize read-back."""
    link = resolve_portal_link(db, token, now=utcnow_naive())
    if link is None:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail={"code": "link_expired_or_revoked"})

    worker = db.get(Worker, link.worker_id)
    if worker is None or not worker.active:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail={"code": "worker_inactive"})

    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail={"code": "empty_audio", "fallback": "typed"})
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail={"code": "audio_too_large", "fallback": "typed"})

    ext = _audio_ext_for_content_type(file.content_type or "", file.filename or "")
    audio_id = _save_audio_db(db, worker.id, audio_bytes, ext)

    try:
        stt = transcribe_audio(
            audio_bytes=audio_bytes,
            filename=f"recording.{ext}",
            content_type=file.content_type or f"audio/{ext}",
        )
    except SarvamError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc), "fallback": "typed"},
        )

    valid_shift_ids = [s.id for s in db.scalars(select(Shift).order_by(Shift.sort_order, Shift.id)).all()]
    try:
        extraction = extract_absence_intent(
            transcript=stt.transcript,
            reference_today=today_ist(),
            valid_shift_ids=valid_shift_ids,
        )
    except SarvamError as exc:
        # Return transcript even if LLM fails so worker can confirm via typed/button fallback
        return {
            "audio_id": audio_id,
            "transcript": stt.transcript,
            "transcript_lang": bcp47_to_short(stt.language_code),
            "transcript_bcp47": stt.language_code,
            "extraction": {
                "intent": "unclear",
                "date_iso": None,
                "shift_id": None,
                "reason": None,
                "unclear_fields": ["date", "shift"],
            },
            "needs_clarification": True,
            "readback_text": translate(worker.language, "voice.readback_unclear"),
            "readback_audio_b64": None,
            "fallback": "typed",
            "warning_code": exc.code,
        }

    readback_text = _build_readback_text(
        worker.language, extraction.date_iso, extraction.shift_id, extraction.reason
    )
    readback_audio_b64: str | None = None
    try:
        mp3_bytes = synthesize_speech(readback_text, worker.language)
        readback_audio_b64 = base64.b64encode(mp3_bytes).decode("ascii")
    except SarvamError:
        readback_audio_b64 = None

    return {
        "audio_id": audio_id,
        "transcript": stt.transcript,
        "transcript_lang": bcp47_to_short(stt.language_code),
        "transcript_bcp47": stt.language_code,
        "extraction": {
            "intent": extraction.intent,
            "date_iso": extraction.date_iso,
            "shift_id": extraction.shift_id,
            "reason": extraction.reason,
            "unclear_fields": extraction.unclear_fields,
        },
        "needs_clarification": extraction.intent != "report_absence",
        "readback_text": readback_text,
        "readback_audio_b64": readback_audio_b64,
        "fallback": None,
    }


@router.post("/api/worker/portal/{token}/voice-confirm", status_code=status.HTTP_201_CREATED)
def worker_voice_confirm(
    token: str,
    body: VoiceConfirmBody,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Save the absence only after the worker confirms what was understood."""
    now = utcnow_naive()
    link = resolve_portal_link(db, token, now=now)
    if link is None:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail={"code": "link_expired_or_revoked"})

    worker = db.get(Worker, link.worker_id)
    if worker is None or not worker.active:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail={"code": "worker_inactive"})

    audio_bytes: bytes | None = None
    audio_mime: str | None = None
    if body.audio_id:
        clip_id = body.audio_id.split(".", 1)[0]
        clip = db.get(VoiceDraftClip, clip_id)
        if clip is not None and clip.worker_id == worker.id:
            audio_bytes = clip.audio_bytes
            audio_mime = clip.audio_mime
            db.delete(clip)

    try:
        absence, _reqs = report_absence(
            db,
            worker_id=worker.id,
            absence_date=body.date,
            shift_id=body.shift_id,
            actor=f"worker:{worker.id}",
            reason=body.reason.strip() if body.reason else None,
            transcript=body.transcript.strip() if body.transcript else None,
            transcript_lang=body.transcript_lang,
            audio_path="db" if audio_bytes else None,
            now=now,
        )
    except WorkflowError as exc:
        raise HTTPException(status_code=400, detail={"code": "workflow_error", "message": str(exc)})
    if audio_bytes is not None:
        absence.audio_bytes = audio_bytes
        absence.audio_mime = audio_mime
    db.commit()

    return {
        "id": absence.id,
        "date": absence.date.isoformat(),
        "shift_id": absence.shift_id,
        "reason": absence.reason,
        "status": absence.status,
    }


@router.post("/api/worker/me/call-agent-turn")
async def worker_me_call_agent_turn(
    file: UploadFile = File(...),
    worker_id: int = Depends(require_worker),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Authenticated worker 'Call agent' turn: knows who they are from login, stores audio in DB."""
    worker = db.get(Worker, worker_id)
    if worker is None or not worker.active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "worker_inactive"})
    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail={"code": "empty_audio", "fallback": "typed"})
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail={"code": "audio_too_large", "fallback": "typed"})

    ext = _audio_ext_for_content_type(file.content_type or "", file.filename or "")
    audio_id = _save_audio_db(db, worker.id, audio_bytes, ext)

    try:
        stt = transcribe_audio(
            audio_bytes=audio_bytes,
            filename=f"recording.{ext}",
            content_type=file.content_type or f"audio/{ext}",
        )
    except SarvamError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc), "fallback": "typed"},
        )

    valid_shift_ids = [s.id for s in db.scalars(select(Shift).order_by(Shift.sort_order, Shift.id)).all()]
    try:
        extraction = extract_absence_intent(
            transcript=stt.transcript,
            reference_today=today_ist(),
            valid_shift_ids=valid_shift_ids,
        )
    except SarvamError:
        return {
            "audio_id": audio_id,
            "transcript": stt.transcript,
            "transcript_lang": bcp47_to_short(stt.language_code),
            "extraction": {"intent": "unclear", "date_iso": None, "shift_id": None, "reason": None, "unclear_fields": ["date", "shift"]},
            "ready_to_confirm": False,
            "readback_text": translate(worker.language, "voice.readback_unclear"),
            "readback_audio_b64": None,
        }

    readback_text = _build_readback_text(worker.language, extraction.date_iso, extraction.shift_id, extraction.reason)
    readback_audio_b64: str | None = None
    try:
        mp3_bytes = synthesize_speech(readback_text, worker.language)
        readback_audio_b64 = base64.b64encode(mp3_bytes).decode("ascii")
    except SarvamError:
        readback_audio_b64 = None

    return {
        "audio_id": audio_id,
        "transcript": stt.transcript,
        "transcript_lang": bcp47_to_short(stt.language_code),
        "extraction": {
            "intent": extraction.intent,
            "date_iso": extraction.date_iso,
            "shift_id": extraction.shift_id,
            "reason": extraction.reason,
            "unclear_fields": extraction.unclear_fields,
        },
        "ready_to_confirm": extraction.intent == "report_absence" and bool(extraction.date_iso) and bool(extraction.shift_id),
        "readback_text": readback_text,
        "readback_audio_b64": readback_audio_b64,
    }


@router.get("/api/worker/me/calls/{request_id}/tts")
def worker_me_call_tts(
    request_id: int,
    worker_id: int = Depends(require_worker),
    db: Session = Depends(get_db),
) -> Response:
    req = db.get(CoverRequest, request_id)
    if req is None:
        raise HTTPException(status_code=404, detail={"code": "cover_request_not_found"})
    if req.worker_asked_id != worker_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"code": "not_your_request"})
    return worker_cover_tts(req.token, db)


@router.post("/api/worker/me/calls/{request_id}/voice-answer")
async def worker_me_call_voice_answer(
    request_id: int,
    file: UploadFile = File(...),
    worker_id: int = Depends(require_worker),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    req = db.get(CoverRequest, request_id)
    if req is None:
        raise HTTPException(status_code=404, detail={"code": "cover_request_not_found"})
    if req.worker_asked_id != worker_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"code": "not_your_request"})
    if req.status not in OPEN_COVER_STATUSES:
        raise HTTPException(status_code=400, detail={"code": "cover_request_not_open"})

    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail={"code": "empty_audio"})
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail={"code": "audio_too_large"})

    ext = _audio_ext_for_content_type(file.content_type or "", file.filename or "")
    audio_id = _save_audio_db(db, worker_id, audio_bytes, ext)

    try:
        stt = transcribe_audio(
            audio_bytes=audio_bytes,
            filename=f"answer.{ext}",
            content_type=file.content_type or f"audio/{ext}",
        )
    except SarvamError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": str(exc)})

    answer = _classify_yes_no_strict(stt.transcript)
    lang = req.worker_asked.language
    repeat_key = (
        "voice.repeat_yes"
        if answer == "yes"
        else "voice.repeat_no"
        if answer == "no"
        else "voice.repeat_unclear"
    )
    repeat_text = translate(lang, repeat_key)
    repeat_audio_b64: str | None = None
    try:
        mp3_bytes = synthesize_speech(repeat_text, lang)
        repeat_audio_b64 = base64.b64encode(mp3_bytes).decode("ascii")
    except SarvamError:
        repeat_audio_b64 = None

    return {
        "audio_id": audio_id,
        "transcript": stt.transcript,
        "answer": answer,
        "repeat_back_text": repeat_text,
        "repeat_back_audio_b64": repeat_audio_b64,
    }


@router.post("/api/worker/cover/{token}/voice-answer")
async def worker_cover_voice_answer(
    token: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """In-app voice yes/no screen: transcribe answer and classify strictly into yes | no | unclear.

    Repeats back what was heard and asks the worker to confirm (never treats unclear/silence as yes).
    """
    req = db.scalar(select(CoverRequest).where(CoverRequest.token == token))
    if req is None:
        raise HTTPException(status_code=404, detail={"code": "cover_link_not_found"})
    if req.revoked_at is not None:
        raise HTTPException(status_code=410, detail={"code": "cover_link_revoked"})
    if req.status not in OPEN_COVER_STATUSES:
        raise HTTPException(status_code=400, detail={"code": "cover_request_not_pending"})

    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail={"code": "empty_audio"})
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail={"code": "audio_too_large"})

    ext = _audio_ext_for_content_type(file.content_type or "", file.filename or "")
    try:
        stt = transcribe_audio(
            audio_bytes=audio_bytes,
            filename=f"answer.{ext}",
            content_type=file.content_type or f"audio/{ext}",
        )
    except SarvamError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": str(exc)})

    answer = _classify_yes_no_strict(stt.transcript)
    lang = req.worker_asked.language
    repeat_key = (
        "voice.repeat_yes"
        if answer == "yes"
        else "voice.repeat_no"
        if answer == "no"
        else "voice.repeat_unclear"
    )
    repeat_text = translate(lang, repeat_key)
    repeat_audio_b64: str | None = None
    try:
        mp3_bytes = synthesize_speech(repeat_text, lang)
        repeat_audio_b64 = base64.b64encode(mp3_bytes).decode("ascii")
    except SarvamError:
        repeat_audio_b64 = None

    return {
        "transcript": stt.transcript,
        "answer": answer,
        "repeat_back_text": repeat_text,
        "repeat_back_audio_b64": repeat_audio_b64,
    }


def _classify_yes_no_strict(transcript: str) -> str:
    """Strictly classify short spoken yes/no replies in Tamil, Hindi, or English via sarvam-105b."""
    import json
    import httpx
    from backend.app.sarvam import LLM_MODEL, SARVAM_BASE_URL, _require_key, _strip_code_fences

    key = _require_key()
    prompt = (
        "Classify a mill worker's spoken answer to 'Can you cover this shift?' "
        "in Tamil, Hindi, English, Tanglish, or Hinglish. "
        'Return ONLY JSON: {"answer": "yes" | "no" | "unclear"}. '
        "If ambiguous, hedged, silent, or unrelated, return unclear."
    )
    try:
        with httpx.Client(timeout=20.0) as client:
            resp = client.post(
                f"{SARVAM_BASE_URL}/v2/chat/completions",
                headers={"api-subscription-key": key, "Content-Type": "application/json"},
                json={
                    "model": LLM_MODEL,
                    "messages": [
                        {"role": "system", "content": prompt},
                        {"role": "user", "content": transcript},
                    ],
                    "response_format": {"type": "json_object"},
                    "temperature": 0,
                    "max_tokens": 60,
                },
            )
        if resp.status_code != 200:
            return "unclear"
        parsed = json.loads(_strip_code_fences(resp.json()["choices"][0]["message"]["content"]))
        ans = str(parsed.get("answer", "")).strip().lower()
        return ans if ans in {"yes", "no", "unclear"} else "unclear"
    except Exception:
        return "unclear"


@router.get("/api/worker/cover/{token}/tts")
def worker_cover_tts(token: str, db: Session = Depends(get_db)) -> Response:
    """Speak the cover request in the worker's preferred language using bulbul:v4-flash."""
    req = db.scalar(select(CoverRequest).where(CoverRequest.token == token))
    if req is None:
        raise HTTPException(status_code=404, detail={"code": "cover_link_not_found"})
    if req.revoked_at is not None:
        raise HTTPException(status_code=410, detail={"code": "cover_link_revoked"})

    absence = db.get(Absence, req.absence_id)
    assert absence is not None
    lang = req.worker_asked.language
    my_move = next((m for m in req.proposed_moves if int(m["worker_id"]) == req.worker_asked_id), None)

    if req.status == "cancelled":
        text = translate(lang, f"cancellation_reasons.{req.cancelled_reason or 'superseded'}")
    elif my_move and my_move.get("from_machine_id"):
        shift_row = db.get(Shift, absence.shift_id)
        text = translate(
            lang,
            "worker.swap_prompt_with_time",
            date=absence.date.isoformat(),
            shift=translate(lang, f"shifts.{absence.shift_id}"),
            start=shift_row.start_time if shift_row else "",
            end=shift_row.end_time if shift_row else "",
            **{
                "from": translate(lang, f"machines.{my_move['from_machine_id']}"),
                "to": translate(lang, f"machines.{my_move['to_machine_id']}"),
            },
        )
    elif my_move:
        shift_row = db.get(Shift, absence.shift_id)
        text = translate(
            lang,
            "worker.direct_prompt_with_time",
            date=absence.date.isoformat(),
            shift=translate(lang, f"shifts.{absence.shift_id}"),
            start=shift_row.start_time if shift_row else "",
            end=shift_row.end_time if shift_row else "",
            machine=translate(lang, f"machines.{my_move['to_machine_id']}"),
        )
    else:
        raise HTTPException(status_code=400, detail={"code": "no_move_details"})

    try:
        mp3_bytes = synthesize_speech(text, lang)
    except SarvamError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": str(exc)})

    return Response(content=mp3_bytes, media_type="audio/mpeg")


@router.get("/api/supervisor/absences/{absence_id}/translate")
def supervisor_translate_transcript(
    absence_id: int,
    lang: str = Query(min_length=2, max_length=10),
    _actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Translate the original absence transcript using sarvam-translate:v1 and cache it."""
    ab = db.get(Absence, absence_id)
    if ab is None:
        raise HTTPException(status_code=404, detail={"code": "absence_not_found"})
    if not ab.transcript:
        return {"absence_id": ab.id, "lang": lang, "translated_transcript": None, "cached": False}

    cache = dict(ab.transcript_translations or {})
    if lang in cache:
        return {"absence_id": ab.id, "lang": lang, "translated_transcript": cache[lang], "cached": True}

    src_short = ab.transcript_lang or ab.worker.language
    src_bcp = short_to_bcp47(src_short)
    tgt_bcp = short_to_bcp47(lang)

    try:
        translated = translate_text(ab.transcript, src_bcp, tgt_bcp)
    except SarvamError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": str(exc)})

    cache[lang] = translated
    ab.transcript_translations = cache
    db.commit()
    return {"absence_id": ab.id, "lang": lang, "translated_transcript": translated, "cached": False}


@router.get("/api/voice/audio/{absence_id}")
def get_absence_audio(
    absence_id: int,
    _actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> Response:
    """Serve recorded absence audio from the database strictly to authenticated supervisors."""
    ab = db.get(Absence, absence_id)
    if ab is None or not ab.audio_bytes:
        raise HTTPException(status_code=404, detail={"code": "audio_not_found"})
    return Response(content=ab.audio_bytes, media_type=ab.audio_mime or "audio/webm")


@router.get("/api/voice/cover-audio/{request_id}")
def get_cover_reply_audio(
    request_id: int,
    _actor: str = Depends(require_supervisor),
    db: Session = Depends(get_db),
) -> Response:
    """Serve replacement worker's voice reply audio from the database strictly to supervisors."""
    req = db.get(CoverRequest, request_id)
    if req is None or not req.reply_audio_bytes:
        raise HTTPException(status_code=404, detail={"code": "audio_not_found"})
    return Response(content=req.reply_audio_bytes, media_type=req.reply_audio_mime or "audio/webm")
