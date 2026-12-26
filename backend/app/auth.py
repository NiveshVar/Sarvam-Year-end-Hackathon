"""Supervisor & Worker PIN authentication with scrypt hashing, HMAC sessions, and rate limiting."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from datetime import datetime, timedelta

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import as_utc_naive, get_config, utcnow_naive
from backend.app.db import get_db
from backend.app.models import PinAttempt, Worker

SESSION_TTL_SECONDS = 12 * 3600


def normalize_phone_digits(phone: str) -> str:
    digits = re.sub(r"\D+", "", phone or "")
    # Match last 10 digits for Indian numbers so '+91 90000 00001' == '9000000001'
    return digits[-10:] if len(digits) >= 10 else digits


def hash_pin(pin: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(pin.strip().encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_pin_hash(pin: str, stored_hash: str | None) -> bool:
    if not stored_hash or not stored_hash.startswith("scrypt$"):
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3:
        return False
    try:
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
    except ValueError:
        return False
    dk = hashlib.scrypt(pin.strip().encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return hmac.compare_digest(dk, expected)


def _sign(payload_b64: str, secret: str) -> str:
    mac = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode("ascii").rstrip("=")


def create_session_token(actor: str = "supervisor", role: str = "supervisor", worker_id: int | None = None) -> str:
    cfg = get_config()
    payload: dict[str, object] = {
        "actor": actor,
        "role": role,
        "exp": int(time.time()) + SESSION_TTL_SECONDS,
    }
    if worker_id is not None:
        payload["worker_id"] = worker_id
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = _sign(payload_b64, cfg.session_secret)
    return f"{payload_b64}.{sig}"


def decode_session_token(token: str) -> dict[str, object] | None:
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
    return payload


def verify_session_token(token: str) -> str | None:
    payload = decode_session_token(token)
    if not payload or payload.get("role", "supervisor") != "supervisor":
        return None
    return str(payload.get("actor", "supervisor"))


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    if request.client and request.client.host:
        return request.client.host[:64]
    return "unknown"


def check_pin_rate_limit(
    db: Session,
    ip_address: str,
    scope: str = "supervisor",
    identifier: str = "supervisor",
    now: datetime | None = None,
) -> int:
    """Return retry_after_seconds if IP/identifier is locked out, else 0."""
    cfg = get_config()
    ref = as_utc_naive(now) if now else utcnow_naive()
    window_start = ref - timedelta(minutes=cfg.pin_lockout_minutes)

    failed_rows = db.scalars(
        select(PinAttempt)
        .where(
            PinAttempt.scope == scope,
            PinAttempt.identifier == identifier,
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


def record_pin_attempt(
    db: Session,
    ip_address: str,
    succeeded: bool,
    scope: str = "supervisor",
    identifier: str = "supervisor",
    now: datetime | None = None,
) -> None:
    ref = as_utc_naive(now) if now else utcnow_naive()
    db.add(
        PinAttempt(
            ip_address=ip_address,
            scope=scope,
            identifier=identifier,
            attempted_at=ref,
            succeeded=succeeded,
        )
    )
    db.flush()


def verify_pin_and_issue_token(db: Session, pin: str, ip_address: str, now: datetime | None = None) -> str:
    retry_after = check_pin_rate_limit(db, ip_address, scope="supervisor", identifier="supervisor", now=now)
    if retry_after > 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "pin_locked_out", "retry_after_seconds": retry_after},
            headers={"Retry-After": str(retry_after)},
        )

    cfg = get_config()
    matched = hmac.compare_digest(pin.strip(), cfg.supervisor_pin.strip())
    record_pin_attempt(db, ip_address, succeeded=matched, scope="supervisor", identifier="supervisor", now=now)
    db.commit()

    if not matched:
        retry_after_after = check_pin_rate_limit(db, ip_address, scope="supervisor", identifier="supervisor", now=now)
        if retry_after_after > 0:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={"code": "pin_locked_out", "retry_after_seconds": retry_after_after},
                headers={"Retry-After": str(retry_after_after)},
            )
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "invalid_pin"})
    return create_session_token(actor="supervisor", role="supervisor")


def verify_worker_and_issue_token(
    db: Session, phone: str, pin: str, ip_address: str, now: datetime | None = None
) -> tuple[str, Worker]:
    phone_key = normalize_phone_digits(phone)
    retry_after = check_pin_rate_limit(db, ip_address, scope="worker", identifier=phone_key or "empty", now=now)
    if retry_after > 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "pin_locked_out", "retry_after_seconds": retry_after},
            headers={"Retry-After": str(retry_after)},
        )

    workers = db.scalars(select(Worker).where(Worker.active.is_(True))).all()
    worker = next((w for w in workers if normalize_phone_digits(w.phone) == phone_key), None)
    matched = worker is not None and verify_pin_hash(pin, worker.pin_hash)

    record_pin_attempt(db, ip_address, succeeded=matched, scope="worker", identifier=phone_key or "empty", now=now)
    db.commit()

    if not matched or worker is None:
        retry_after_after = check_pin_rate_limit(db, ip_address, scope="worker", identifier=phone_key or "empty", now=now)
        if retry_after_after > 0:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={"code": "pin_locked_out", "retry_after_seconds": retry_after_after},
                headers={"Retry-After": str(retry_after_after)},
            )
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "invalid_credentials"})

    token = create_session_token(actor=f"worker:{worker.id}", role="worker", worker_id=worker.id)
    return token, worker


def _extract_bearer(request: Request) -> str:
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return ""


def require_supervisor(request: Request) -> str:
    token = _extract_bearer(request)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "auth_required"})
    payload = decode_session_token(token)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "invalid_session"})
    if payload.get("role") != "supervisor":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"code": "supervisor_only"})
    return str(payload.get("actor", "supervisor"))


def require_worker(request: Request) -> int:
    token = _extract_bearer(request)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "auth_required"})
    payload = decode_session_token(token)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"code": "invalid_session"})
    if payload.get("role") != "worker" or payload.get("worker_id") is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"code": "worker_only"})
    return int(payload["worker_id"])
