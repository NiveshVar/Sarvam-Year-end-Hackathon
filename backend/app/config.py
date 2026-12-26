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
    database_url: str
    supervisor_pin: str
    session_secret: str
    public_base_url: str
    pin_max_attempts: int
    pin_lockout_minutes: int
    sarvam_api_key: str
    audio_upload_dir: Path


def get_config() -> AppConfig:
    return AppConfig(
        database_url=os.getenv("DATABASE_URL", f"sqlite:///{(REPO_ROOT / 'data' / 'shift_fixer.db').as_posix()}"),
        supervisor_pin=os.getenv("SUPERVISOR_PIN", "1234"),
        session_secret=os.getenv("SESSION_SECRET", "dev-only-change-in-env"),
        public_base_url=os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/"),
        pin_max_attempts=int(os.getenv("PIN_MAX_ATTEMPTS", "5")),
        pin_lockout_minutes=int(os.getenv("PIN_LOCKOUT_MINUTES", "15")),
        sarvam_api_key=os.getenv("SARVAM_API_KEY", ""),
        audio_upload_dir=Path(os.getenv("AUDIO_UPLOAD_DIR", str(REPO_ROOT / "data" / "uploads"))),
    )
