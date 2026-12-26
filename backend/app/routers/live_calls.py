"""Server-side signed-URL proxy and live call session helpers for Sarvam Voice Agents Web SDK.

Security:
- `SARVAM_VA_API_KEY` NEVER leaves the server.
- Proxy endpoint requires an authenticated worker Bearer token (`require_worker`).
- Proxy strictly allowlists ONLY the configured org_id, workspace_id, and the two
  configured app IDs (`SARVAM_VA_APP_ID` and `SARVAM_VA_LEAVE_APP_ID`).
- All extracted outcomes are strictly validated with Pydantic; silence/unclear is never 'yes'.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth import require_worker
from backend.app.config import AppConfig, get_config, supported_language_codes, today_ist
from backend.app.db import get_db
from backend.app.i18n import translate
from backend.app.models import Absence, Assignment, CoverRequest, Shift, Worker
from backend.app.routers.voice import _classify_yes_no_strict
from backend.app.sarvam import SarvamError, extract_absence_intent
from backend.app.voice_agent import language_name_for_code
from backend.app.workflow import OPEN_COVER_STATUSES

router = APIRouter(tags=["live-calls"])

SARVAM_APP_RUNTIME_BASE = "https://apps.sarvam.ai/api/app-runtime"


class TranscriptLine(BaseModel):
    role: str = Field(pattern=r"^(user|bot)$")
    content: str = Field(min_length=1, max_length=2000)


class LiveExtractBody(BaseModel):
    messages: list[TranscriptLine] = Field(default_factory=list, max_length=100)


def fetch_signed_ws_url(
    *,
    org_id: str,
    workspace_id: str,
    app_id: str,
    interaction_type: str,
    version: int | None,
    cfg: AppConfig | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Fetch a single-use signed WebSocket URL from Sarvam App Runtime server-side."""
    c = cfg or get_config()
    api_key = c.sarvam_va_api_key.strip()
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "sarvam_va_key_missing", "message": "SARVAM_VA_API_KEY is not configured."},
        )

    url = (
        f"{SARVAM_APP_RUNTIME_BASE}/orgs/{quote(org_id, safe='')}"
        f"/workspaces/{quote(workspace_id, safe='')}"
        f"/apps/{quote(app_id, safe='')}/url"
    )
    params: dict[str, str] = {"interaction_type": interaction_type}
    if version is not None and version > 0:
        params["version"] = str(version)

    try:
        with httpx.Client(timeout=20.0, transport=transport) as client:
            resp = client.get(url, params=params, headers={"X-API-Key": api_key})
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "sarvam_va_network_error", "message": f"Failed to reach Sarvam Voice Agents: {exc}"},
        ) from exc

    if resp.status_code >= 400:
        # Never echo API keys or raw internal auth details
        msg = f"Sarvam Voice Agents returned HTTP {resp.status_code}"
        try:
            body = resp.json()
            if isinstance(body, dict) and body.get("detail"):
                msg = f"{msg}: {str(body['detail'])[:200]}"
        except Exception:
            pass
        raise HTTPException(
            status_code=resp.status_code if resp.status_code in {401, 403, 404, 429} else 502,
            detail={"code": "sarvam_va_upstream_error", "message": msg},
        )

    try:
        data = resp.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "sarvam_va_bad_response", "message": "Invalid JSON from Sarvam Voice Agents."},
        ) from exc

    if not isinstance(data, dict) or not data.get("url") or not data.get("reference_id"):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "sarvam_va_missing_ws_url", "message": "Signed URL response missing url or reference_id."},
        )

    return {"url": str(data["url"]), "reference_id": str(data["reference_id"])}


@router.get("/api/sarvam/orgs/{org_id}/workspaces/{workspace_id}/apps/{app_id}/url")
def proxy_sarvam_signed_url(
    org_id: str,
    workspace_id: str,
    app_id: str,
    interaction_type: str = Query(default="call"),
    version: int | None = Query(default=None),
    _worker_id: int = Depends(require_worker),
) -> dict[str, Any]:
    """Authenticated proxy called by @sarvam/voice-agents-sdk with baseUrl='/api/sarvam/'."""
    cfg = get_config()
    allowed_org = cfg.sarvam_va_org_id.strip()
    allowed_ws = cfg.sarvam_va_workspace_id.strip()
    allowed_apps = {
        a for a in (cfg.sarvam_va_app_id.strip(), cfg.sarvam_va_leave_app_id.strip()) if a
    }

    if (
        not allowed_org
        or not allowed_ws
        or org_id != allowed_org
        or workspace_id != allowed_ws
        or app_id not in allowed_apps
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "proxy_target_not_allowed", "message": "Requested agent is not permitted."},
        )

    if interaction_type != "call":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "invalid_interaction_type", "message": "Only call sessions are supported."},
        )

    return fetch_signed_ws_url(
        org_id=org_id,
        workspace_id=workspace_id,
        app_id=app_id,
        interaction_type=interaction_type,
        version=version,
        cfg=cfg,
    )


@router.get("/api/worker/me/live-leave-config")
def get_live_leave_config(
    lang: str | None = Query(default=None),
    worker_id: int = Depends(require_worker),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Return non-secret session config for a live two-way Leave Fixer call."""
    cfg = get_config()
    if not cfg.live_leave_agent_configured:
        return {"configured": False}

    worker = db.get(Worker, worker_id)
    if worker is None or not worker.active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "worker_inactive"})

    chosen_lang = lang if (lang and lang in supported_language_codes()) else worker.language
    lang_name = language_name_for_code(chosen_lang)
    today = today_ist()
    shifts_map = {s.id: s for s in db.scalars(select(Shift)).all()}
    upcoming = db.scalars(
        select(Assignment)
        .where(Assignment.worker_id == worker.id, Assignment.date >= today)
        .order_by(Assignment.date.asc(), Assignment.shift_id.asc())
        .limit(14)
    ).all()
    if upcoming:
        upcoming_text = "; ".join(
            f"{a.date.isoformat()} {translate(chosen_lang, f'shifts.{a.shift_id}')} "
            f"({shifts_map[a.shift_id].start_time if a.shift_id in shifts_map else ''}-"
            f"{shifts_map[a.shift_id].end_time if a.shift_id in shifts_map else ''}) "
            f"on {translate(chosen_lang, f'machines.{a.machine_id}')}"
            for a in upcoming
        )
    else:
        upcoming_text = "None scheduled"
    return {
        "configured": True,
        "org_id": cfg.sarvam_va_org_id.strip(),
        "workspace_id": cfg.sarvam_va_workspace_id.strip(),
        "app_id": cfg.sarvam_va_leave_app_id.strip(),
        "version": cfg.sarvam_va_leave_app_version,
        "user_identifier": f"worker-{worker.id}",
        "initial_language_name": lang_name,
        "agent_variables": {
            "worker_name": worker.name,
            "language": lang_name,
            "today": today.isoformat(),
            "upcoming_shifts": upcoming_text,
        },
    }


@router.get("/api/worker/me/calls/{request_id}/live-config")
def get_live_cover_config(
    request_id: int,
    lang: str | None = Query(default=None),
    worker_id: int = Depends(require_worker),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Return non-secret session config for a live two-way Shift Fixer cover call."""
    req = db.get(CoverRequest, request_id)
    if req is None:
        raise HTTPException(status_code=404, detail={"code": "cover_request_not_found"})
    if req.worker_asked_id != worker_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"code": "not_your_request"})
    if req.status not in OPEN_COVER_STATUSES:
        raise HTTPException(status_code=400, detail={"code": "cover_request_not_pending"})

    cfg = get_config()
    if not cfg.live_cover_agent_configured:
        return {"configured": False}

    worker = db.get(Worker, worker_id)
    if worker is None or not worker.active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "worker_inactive"})

    absence = db.get(Absence, req.absence_id)
    assert absence is not None
    shift = db.get(Shift, absence.shift_id)
    my_move = next((m for m in req.proposed_moves if int(m["worker_id"]) == worker_id), None)
    if my_move is None:
        raise HTTPException(status_code=400, detail={"code": "move_not_found"})

    chosen_lang = lang if (lang and lang in supported_language_codes()) else worker.language
    lang_name = language_name_for_code(chosen_lang)
    return {
        "configured": True,
        "org_id": cfg.sarvam_va_org_id.strip(),
        "workspace_id": cfg.sarvam_va_workspace_id.strip(),
        "app_id": cfg.sarvam_va_app_id.strip(),
        "version": cfg.sarvam_va_app_version,
        "user_identifier": f"worker-{worker.id}-cover-{req.id}",
        "initial_language_name": lang_name,
        "agent_variables": {
            "language": lang_name,
            "worker_name": worker.name,
            "date": absence.date.isoformat(),
            "shift_name": translate(chosen_lang, f"shifts.{absence.shift_id}"),
            "start_time": shift.start_time if shift else "",
            "end_time": shift.end_time if shift else "",
            "machine": translate(chosen_lang, f"machines.{my_move['to_machine_id']}"),
        },
    }


@router.post("/api/worker/me/live-leave-extract")
def extract_live_leave_transcript(
    body: LiveExtractBody,
    worker_id: int = Depends(require_worker),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Validate and extract {date_iso, shift_id, reason} from a completed live Leave Fixer call."""
    worker = db.get(Worker, worker_id)
    if worker is None or not worker.active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "worker_inactive"})

    user_text = " ".join(m.content.strip() for m in body.messages if m.role == "user").strip()
    full_transcript = "\n".join(
        f"{'Worker' if m.role == 'user' else 'Agent'}: {m.content.strip()}" for m in body.messages if m.content.strip()
    )
    if not user_text:
        return {
            "transcript": full_transcript,
            "extraction": {"intent": "unclear", "date_iso": None, "shift_id": None, "reason": None},
            "ready_to_confirm": False,
        }

    valid_shift_ids = [s.id for s in db.scalars(select(Shift).order_by(Shift.sort_order, Shift.id)).all()]
    try:
        ext = extract_absence_intent(
            transcript=user_text,
            reference_today=today_ist(),
            valid_shift_ids=valid_shift_ids,
        )
    except SarvamError:
        return {
            "transcript": full_transcript,
            "extraction": {"intent": "unclear", "date_iso": None, "shift_id": None, "reason": None},
            "ready_to_confirm": False,
        }

    ready = ext.intent == "report_absence" and bool(ext.date_iso) and bool(ext.shift_id)
    return {
        "transcript": full_transcript,
        "extraction": {
            "intent": ext.intent,
            "date_iso": ext.date_iso,
            "shift_id": ext.shift_id,
            "reason": ext.reason,
        },
        "ready_to_confirm": ready,
    }


@router.post("/api/worker/me/calls/{request_id}/live-extract")
def extract_live_cover_transcript(
    request_id: int,
    body: LiveExtractBody,
    worker_id: int = Depends(require_worker),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Validate yes/no/unclear from a completed live Shift Fixer call. Never treats unclear as yes."""
    req = db.get(CoverRequest, request_id)
    if req is None:
        raise HTTPException(status_code=404, detail={"code": "cover_request_not_found"})
    if req.worker_asked_id != worker_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"code": "not_your_request"})

    user_text = " ".join(m.content.strip() for m in body.messages if m.role == "user").strip()
    full_transcript = "\n".join(
        f"{'Worker' if m.role == 'user' else 'Agent'}: {m.content.strip()}" for m in body.messages if m.content.strip()
    )
    if not user_text:
        return {"transcript": full_transcript, "answer": "unclear"}

    try:
        answer = _classify_yes_no_strict(user_text)
    except SarvamError:
        answer = "unclear"

    return {"transcript": full_transcript, "answer": answer}
