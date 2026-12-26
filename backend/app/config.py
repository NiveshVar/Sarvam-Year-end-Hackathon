"""Environment configuration, timezone helpers, and language registry."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCALES_DIR = REPO_ROOT / "locales"

load_dotenv(REPO_ROOT / ".env")

IST = ZoneInfo("Asia/Kolkata")


def utcnow_naive() -> datetime:
    """Return current UTC time as a naive datetime for consistent SQLite storage."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def as_utc_naive(dt: datetime) -> datetime:
    """Normalize any datetime to naive UTC."""
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def today_ist(now: datetime | None = None) -> date:
    """Return today's calendar date in Asia/Kolkata."""
    if now is None:
        return datetime.now(IST).date()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(IST).date()


def parse_hhmm(value: str) -> time:
    """Parse 'HH:MM' into a datetime.time object."""
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid HH:MM time: {value!r}")
    return time(hour=int(parts[0]), minute=int(parts[1]))


def shift_interval_ist(shift_date: date, start_hhmm: str, end_hhmm: str) -> tuple[datetime, datetime]:
    """Return (start_dt, end_dt) timezone-aware datetimes in Asia/Kolkata.

    If end <= start, the shift crosses midnight and ends on shift_date + 1 day.
    """
    from datetime import timedelta

    start_t = parse_hhmm(start_hhmm)
    end_t = parse_hhmm(end_hhmm)
    start_dt = datetime.combine(shift_date, start_t, tzinfo=IST)
    end_date = shift_date + timedelta(days=1) if end_t <= start_t else shift_date
    end_dt = datetime.combine(end_date, end_t, tzinfo=IST)
    return start_dt, end_dt


def load_languages_config() -> dict[str, Any]:
    """Load the language registry from locales/languages.json."""
    with (LOCALES_DIR / "languages.json").open("r", encoding="utf-8") as fh:
        return json.load(fh)


def supported_language_codes() -> set[str]:
    cfg = load_languages_config()
    return {entry["code"] for entry in cfg["languages"]}


@dataclass(frozen=True)
class AppConfig:
    app_env: str
    database_url: str
    supervisor_pin: str
    demo_worker_pin: str
    session_secret: str
    public_base_url: str
    pin_max_attempts: int
    pin_lockout_minutes: int
    sarvam_api_key: str
    audio_upload_dir: Path
    sarvam_va_api_key: str
    sarvam_va_org_id: str
    sarvam_va_workspace_id: str
    sarvam_va_app_id: str
    sarvam_va_app_version: int
    sarvam_va_leave_app_id: str
    sarvam_va_leave_app_version: int
    sarvam_va_connection_id: str
    sarvam_va_agent_phone: str
    sarvam_va_webhook_secret: str
    test_call_number: str

    @property
    def live_cover_agent_configured(self) -> bool:
        return all(
            [
                self.sarvam_va_api_key.strip(),
                self.sarvam_va_org_id.strip(),
                self.sarvam_va_workspace_id.strip(),
                self.sarvam_va_app_id.strip(),
            ]
        )

    @property
    def live_leave_agent_configured(self) -> bool:
        return all(
            [
                self.sarvam_va_api_key.strip(),
                self.sarvam_va_org_id.strip(),
                self.sarvam_va_workspace_id.strip(),
                self.sarvam_va_leave_app_id.strip(),
            ]
        )

    @property
    def voice_agent_configured(self) -> bool:
        return all(
            [
                self.sarvam_va_api_key.strip(),
                self.sarvam_va_org_id.strip(),
                self.sarvam_va_workspace_id.strip(),
                self.sarvam_va_app_id.strip(),
                self.sarvam_va_connection_id.strip(),
                self.sarvam_va_agent_phone.strip(),
                self.test_call_number.strip(),
                len(self.sarvam_va_webhook_secret.strip()) >= 16,
            ]
        )


_DEFAULT_PINS = {"", "1234", "0000", "changeme", "change-me"}
_DEFAULT_SECRETS = {"", "dev-only-change-in-env", "change-me-to-a-long-random-string"}


def get_config() -> AppConfig:
    app_env = os.getenv("APP_ENV", "development").strip().lower()
    raw_base = os.getenv("PUBLIC_BASE_URL", "").strip() or os.getenv("RENDER_EXTERNAL_URL", "").strip()
    if not raw_base:
        raw_base = "http://localhost:8000"
    return AppConfig(
        app_env=app_env,
        database_url=os.getenv("DATABASE_URL", f"sqlite:///{(REPO_ROOT / 'data' / 'shift_fixer.db').as_posix()}"),
        supervisor_pin=os.getenv("SUPERVISOR_PIN", "1234"),
        demo_worker_pin=os.getenv("DEMO_WORKER_PIN", "2468"),
        session_secret=os.getenv("SESSION_SECRET", "dev-only-change-in-env"),
        public_base_url=raw_base.rstrip("/"),
        pin_max_attempts=int(os.getenv("PIN_MAX_ATTEMPTS", "5")),
        pin_lockout_minutes=int(os.getenv("PIN_LOCKOUT_MINUTES", "15")),
        sarvam_api_key=os.getenv("SARVAM_API_KEY", ""),
        audio_upload_dir=Path(os.getenv("AUDIO_UPLOAD_DIR", str(REPO_ROOT / "data" / "uploads"))),
        sarvam_va_api_key=os.getenv("SARVAM_VA_API_KEY", ""),
        sarvam_va_org_id=os.getenv("SARVAM_VA_ORG_ID", ""),
        sarvam_va_workspace_id=os.getenv("SARVAM_VA_WORKSPACE_ID", ""),
        sarvam_va_app_id=os.getenv("SARVAM_VA_APP_ID", ""),
        sarvam_va_app_version=int(os.getenv("SARVAM_VA_APP_VERSION", "1") or "1"),
        sarvam_va_leave_app_id=os.getenv("SARVAM_VA_LEAVE_APP_ID", ""),
        sarvam_va_leave_app_version=int(os.getenv("SARVAM_VA_LEAVE_APP_VERSION", "2") or "2"),
        sarvam_va_connection_id=os.getenv("SARVAM_VA_CONNECTION_ID", ""),
        sarvam_va_agent_phone=os.getenv("SARVAM_VA_AGENT_PHONE", ""),
        sarvam_va_webhook_secret=os.getenv("SARVAM_VA_WEBHOOK_SECRET", ""),
        test_call_number=os.getenv("TEST_CALL_NUMBER", ""),
    )


def validate_production_config(cfg: AppConfig | None = None) -> None:
    """Fail fast in production if required secrets or public HTTPS URL are missing or default.

    SARVAM_API_KEY remains optional until Phase 4.
    """
    c = cfg or get_config()
    if c.app_env != "production":
        return

    errors: list[str] = []
    pin = c.supervisor_pin.strip()
    if pin.lower() in _DEFAULT_PINS or len(pin) < 4:
        errors.append("SUPERVISOR_PIN must be set to a non-default PIN (at least 4 characters).")

    secret = c.session_secret.strip()
    if secret.lower() in _DEFAULT_SECRETS or "change-me" in secret.lower() or len(secret) < 16:
        errors.append("SESSION_SECRET must be set to a non-default secret (at least 16 characters).")

    base = c.public_base_url.lower()
    if not base.startswith("https://") or "localhost" in base or "127.0.0.1" in base:
        errors.append(
            "PUBLIC_BASE_URL (or RENDER_EXTERNAL_URL) must be a public https:// URL, not localhost."
        )

    if errors:
        raise RuntimeError("Invalid production configuration: " + " ".join(errors))
