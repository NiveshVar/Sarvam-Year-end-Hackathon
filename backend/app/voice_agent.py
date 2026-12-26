"""Sarvam Voice Agents outbound call client verified against OpenAPI spec.

SAFETY: Every outbound call MUST dial TEST_CALL_NUMBER from env, never a worker's stored phone.
Endpoint: POST https://apps.sarvam.ai/api/outbounds/v1/orgs/{org_id}/workspaces/{workspace_id}/outbounds
Auth header: X-API-Key
"""

from __future__ import annotations

import logging
import re
from typing import Any, Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel

from backend.app.config import AppConfig, get_config

OUTBOUNDS_BASE_URL = "https://apps.sarvam.ai/api/outbounds"

LANGUAGE_CODE_TO_VA_NAME: dict[str, str] = {
    "en": "English",
    "ta": "Tamil",
    "hi": "Hindi",
}

_SECRET_QUERY_RE = re.compile(r"(secret=)[^&\s\"']+", re.IGNORECASE)


class SecretRedactionFilter(logging.Filter):
    """Redacts webhook secrets from log messages and formatted access log args."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        scrubbed = _SECRET_QUERY_RE.sub(r"\1[REDACTED]", rendered)
        if scrubbed != rendered:
            record.msg = scrubbed
            record.args = ()
        return True


def install_secret_log_filter() -> None:
    flt = SecretRedactionFilter()
    for name in ("", "uvicorn", "uvicorn.access", "uvicorn.error", "httpx", "httpcore"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, SecretRedactionFilter) for f in logger.filters):
            logger.addFilter(flt)


class VoiceAgentError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 503):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class CallAnswerPayload(BaseModel):
    answer: Literal["yes", "no", "unclear"]


def normalize_e164(phone: str) -> str:
    digits = re.sub(r"\D+", "", phone)
    if phone.strip().startswith("+"):
        return f"+{digits}"
    if len(digits) == 10:
        return f"+91{digits}"
    return f"+{digits}"


def language_name_for_code(lang_code: str) -> str:
    return LANGUAGE_CODE_TO_VA_NAME.get(lang_code, "English")


def parse_webhook_answer(payload: dict[str, Any]) -> tuple[str, Literal["yes", "no", "unclear"]]:
    """Extract (call_status, validated_answer) from a Sarvam Voice Agents webhook payload.

    Any missing, invalid, silent, no_answer, busy, or failed outcome becomes 'unclear'.
    Never treats silence or invalid values as 'yes'.
    """
    raw_status = str(payload.get("status") or payload.get("call_status") or "completed").lower()
    if raw_status in {"no_answer", "busy", "failed", "unanswered", "voicemail", "canceled", "cancelled"}:
        return raw_status, "unclear"

    candidates = [
        payload.get("final_agent_variables"),
        payload.get("output_agent_variables"),
        payload.get("output_variables"),
        payload,
    ]
    raw_answer: Any = None
    for src in candidates:
        if isinstance(src, dict) and "answer" in src and src["answer"] is not None:
            raw_answer = str(src["answer"]).strip().lower()
            break

    try:
        validated = CallAnswerPayload(answer=raw_answer)  # type: ignore[arg-type]
        return raw_status, validated.answer
    except Exception:
        return raw_status, "unclear"


def initiate_cover_call(
    lang_code: str,
    agent_variables: dict[str, str],
    cover_request_id: int,
    cfg: AppConfig | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, str]:
    """Place one instant outbound call via Sarvam Voice Agents API.

    ALWAYS dials cfg.test_call_number — never accepts a worker's stored phone number.
    """
    c = cfg or get_config()
    if not c.test_call_number.strip():
        raise VoiceAgentError(
            "test_call_number_missing",
            "TEST_CALL_NUMBER is required for outbound calls and is not configured.",
            status_code=503,
        )
    if not c.voice_agent_configured:
        raise VoiceAgentError(
            "voice_agent_not_configured",
            "Sarvam Voice Agents environment variables are not fully configured.",
            status_code=503,
        )

    va_lang = language_name_for_code(lang_code)
    e164_phone = normalize_e164(c.test_call_number)
    webhook_url = f"{c.public_base_url}/api/voice-agent/webhook?secret={quote(c.sarvam_va_webhook_secret, safe='')}"

    url = f"{OUTBOUNDS_BASE_URL}/v1/orgs/{c.sarvam_va_org_id}/workspaces/{c.sarvam_va_workspace_id}/outbounds"
    body = {
        "app_config": {
            "app_id": c.sarvam_va_app_id,
            "app_version": c.sarvam_va_app_version,
            "connection_config": {
                "connection_id": c.sarvam_va_connection_id,
                "agent_phone_number": c.sarvam_va_agent_phone,
            },
            "agent_variables": {
                **agent_variables,
                "language": va_lang,
            },
            "app_type": "agent",
            "app_overrides": {
                "initial_language_name": va_lang,
            },
        },
        "user_config": {
            "user_phone_number": e164_phone,
        },
        "webhook_config": {
            "url": webhook_url,
            "metadata": {
                "cover_request_id": cover_request_id,
            },
        },
    }

    try:
        with httpx.Client(timeout=20.0, transport=transport) as client:
            resp = client.post(
                url,
                headers={"X-API-Key": c.sarvam_va_api_key, "Content-Type": "application/json"},
                json=body,
            )
    except httpx.HTTPError as exc:
        raise VoiceAgentError("va_network_error", "Outbound call request failed.", status_code=503) from exc

    if resp.status_code not in {200, 201, 202}:
        raise VoiceAgentError("va_api_error", f"Outbound call failed with HTTP {resp.status_code}", status_code=503)

    try:
        data = resp.json()
        attempt_id = str(data["attempt_id"]).strip()
        if not attempt_id:
            raise ValueError("Empty attempt_id")
    except (ValueError, KeyError, TypeError) as exc:
        raise VoiceAgentError("va_invalid_response", "Outbound call returned invalid response.", status_code=502) from exc

    return {"attempt_id": attempt_id, "language_name": va_lang, "phone_number": e164_phone}
