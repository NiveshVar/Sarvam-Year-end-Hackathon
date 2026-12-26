"""Pydantic schemas for API requests and responses."""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel, Field, field_validator

from backend.app.config import supported_language_codes


class LoginRequest(BaseModel):
    pin: str = Field(min_length=1, max_length=32)


class WorkerLoginRequest(BaseModel):
    phone: str = Field(min_length=5, max_length=32)
    pin: str = Field(min_length=1, max_length=32)


class WorkerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    phone: str = Field(min_length=5, max_length=32)
    language: str = Field(default="ta")
    skill_ids: list[str] = Field(default_factory=list)
    has_smartphone: bool = True
    pin: str = Field(min_length=4, max_length=32)

    @field_validator("language")
    @classmethod
    def validate_lang(cls, v: str) -> str:
        if v not in supported_language_codes():
            raise ValueError(f"Unsupported language code: {v!r}")
        return v


class WorkerUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    phone: str | None = Field(default=None, min_length=5, max_length=32)
    language: str | None = None
    skill_ids: list[str] | None = None
    has_smartphone: bool | None = None
    active: bool | None = None
    pin: str | None = Field(default=None, min_length=4, max_length=32)

    @field_validator("language")
    @classmethod
    def validate_lang(cls, v: str | None) -> str | None:
        if v is not None and v not in supported_language_codes():
            raise ValueError(f"Unsupported language code: {v!r}")
        return v


class MachineCreate(BaseModel):
    id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")
    name: str = Field(min_length=1, max_length=120)
    staff_required: int = Field(ge=1, le=50, default=1)
    sort_order: int = 0


class MachineUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    staff_required: int | None = Field(default=None, ge=1, le=50)
    sort_order: int | None = None


class ShiftCreate(BaseModel):
    id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")
    name: str = Field(min_length=1, max_length=120)
    start_time: str = Field(pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(pattern=r"^\d{2}:\d{2}$")
    sort_order: int = 0


class ShiftUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    start_time: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    end_time: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    sort_order: int | None = None


class SettingsUpdate(BaseModel):
    min_rest_hours: float | None = Field(default=None, ge=0, le=48)
    max_weekly_hours: float | None = Field(default=None, ge=8, le=168)
    reply_timeout_minutes: int | None = Field(default=None, ge=1, le=1440)
    portal_link_expiry_days: int | None = Field(default=None, ge=1, le=90)
    supervisor_language: str | None = None

    @field_validator("supervisor_language")
    @classmethod
    def validate_lang(cls, v: str | None) -> str | None:
        if v is not None and v not in supported_language_codes():
            raise ValueError(f"Unsupported language code: {v!r}")
        return v


class AssignmentCreate(BaseModel):
    date: date
    shift_id: str
    machine_id: str
    worker_id: int


class SupervisorAbsenceCreate(BaseModel):
    worker_id: int
    date: date
    shift_id: str
    reason: str | None = Field(default=None, max_length=500)


class DeviceRespondRequest(BaseModel):
    decision: str = Field(pattern=r"^(accept|decline)$")


class VoiceExtraction(BaseModel):
    """Strict schema for Sarvam LLM voice extraction (used in Phase 4)."""

    intent: str = Field(pattern=r"^(report_absence|unclear)$")
    date_iso: str | None = None
    shift_id: str | None = None
    reason: str | None = None
    unclear_fields: list[str] = Field(default_factory=list)
    raw_payload: dict[str, Any] = Field(default_factory=dict)
