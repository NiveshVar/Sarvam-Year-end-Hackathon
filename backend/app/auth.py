"""Supervisor PIN authentication with HMAC session tokens and DB-backed rate limiting."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.config import as_utc_naive, get_config, utcnow_naive
from backend.app.db import get_db
from backend.app.models import PinAttempt

SESSION_TTL_SECONDS = 12 * 3600


def _sign(payload_b64: str, secret: str) -> str:
    mac = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode("ascii").rstrip("=")


def create_session_token(actor: str = "supervisor") -> str:
    cfg = get_config()
    payload = {"actor": actor, "exp": int(time.time()) + SESSION_TTL_SECONDS}
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = _sign(payload_b64, cfg.session_secret)
    return f"{payload_b64}.{sig}"


def verify_session_token(token: str) -> str | None:
    cfg = get_config()
    parts = token.split(".")
    if len(parts) != 2:
        return None
    payload_b64, sig = parts
    expected = _sign(payload_b64, cfg.session_secret)
    if not hmac.compare_digest(sig, expected):
        return None
    padding = "=" * (-len(payload_b64) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode((payload_b64 + padding).encode("ascii")))
    except (ValueError, json.JSONDecodeError):
        return None
    if int(payload.get("exp", 0)) <= int(time.time()):
        return None
    return str(payload.get("actor", "supervisor"))


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    if request.client and request.client.host:
        return request.client.host[:64]
    return "unknown"


def check_pin_rate_limit(db: Session, ip_address: str, now: datetime | None = None) -> int:
    """Return retry_after_seconds if IP is locked out, else 0."""
    cfg = get_config()
    ref = as_utc_naive(now) if now else utcnow_naive()
    window_start = ref - timedelta(minutes=cfg.pin_lockout_minutes)

    failed_rows = db.scalars(
        select(PinAttempt)
        .where(
            PinAttempt.ip_address == ip_address,
            PinAttempt.succeeded.is_(False),
            PinAttempt.attempted_at >= window_start,
        )
        .order_by(PinAttempt.attempted_at.asc())
    ).all()

    if len(failed_rows) >= cfg.pin_max_attempts:
        oldest_in_window = failed_rows[-cfg.pin_max_attempts].attempted_at
        unlock_at = oldest_in_window + timedelta(minutes=cfg.pin_lockout_minutes)
        remaining = int((unlock_at - ref).total_seconds())
        return max(1, remaining)
    return 0


def record_pin_attempt(db: Session, ip_address: str, succeeded: bool, now: datetime | None = None) -> None:
    ref = as_utc_naive(now) if now else utcnow_naive()
    db.add(PinAttempt(ip_address=ip_address, attempted_at=ref, succeeded=succeeded))
    db.flush()


def verify_pin_and_issue_token(db: Session, pin: str, ip_address: str, now: datetime | None = None) -> str:
    retry_after = check_pin_rate_limit(db, ip_address, now=now)
    if retry_after > 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "pin_locked_out", "retry_after_seconds": retry_after},
            headers={"Retry-After": str(retry_after)},
        )

    cfg = get_config()
    matched = hmac.compare_digest(pin.strip(), cfg.supervisor_pin.strip())
    record_pin_attempt(db, ip_address, succeeded=matched, now=now)
    db.commit()

    if not matched:
        retry_after_after = check_pin_rate_limit(db, ip_address, now=now)
        if retry_after_after > 0:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={"code": "pin_locked_out", "retry_after_seconds": retry_after_after},
                headers={"Retry-After": str(retry_after_after)},
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "invalid_pin"},
        )
    return create_session_token("supervisor")


def require_supervisor(request: Request) -> str:
    auth_header = request.headers.get("authorization", "")
    token = ""
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "auth_required"})
    actor = verify_session_token(token)
    if not actor:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "invalid_session"})
    return actor
