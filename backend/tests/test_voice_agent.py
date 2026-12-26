"""Tests for optional Sarvam Voice Agents TEST_CALL_NUMBER guard and log redaction."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.config import get_config, today_ist
from backend.app.db import Base, get_db, make_engine, make_session_factory
from backend.app.main import app
from backend.app.seed import demo_date_for, seed_demo_data
from backend.app.voice_agent import (
    SecretRedactionFilter,
    VoiceAgentError,
    initiate_cover_call,
    parse_webhook_answer,
)


def test_secret_redaction_filter_scrubs_logs() -> None:
    flt = SecretRedactionFilter()
    rec = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg="POST /api/voice-agent/webhook?secret=%s HTTP/1.1",
        args=("my-super-secret-value-123",),
        exc_info=None,
    )
    assert flt.filter(rec) is True
    assert "my-super-secret-value-123" not in rec.getMessage()
    assert "[REDACTED]" in rec.getMessage()


def test_parse_webhook_answer_strict_safety() -> None:
    assert parse_webhook_answer({"final_agent_variables": {"answer": "yes"}}) == ("completed", "yes")
    assert parse_webhook_answer({"output_agent_variables": {"answer": "NO"}}) == ("completed", "no")
    assert parse_webhook_answer({"final_agent_variables": {"answer": "maybe"}}) == ("completed", "unclear")
    assert parse_webhook_answer({}) == ("completed", "unclear")
    assert parse_webhook_answer({"status": "no_answer", "final_agent_variables": {"answer": "yes"}}) == (
        "no_answer",
        "unclear",
    )


def test_call_always_uses_test_call_number_and_blocks_if_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://shift-fixer.onrender.com")
    monkeypatch.setenv("SARVAM_VA_API_KEY", "va-test-key")
    monkeypatch.setenv("SARVAM_VA_ORG_ID", "org_123")
    monkeypatch.setenv("SARVAM_VA_WORKSPACE_ID", "ws_456")
    monkeypatch.setenv("SARVAM_VA_APP_ID", "app_789")
    monkeypatch.setenv("SARVAM_VA_CONNECTION_ID", "conn_1")
    monkeypatch.setenv("SARVAM_VA_AGENT_PHONE", "+918000000001")
    monkeypatch.setenv("SARVAM_VA_WEBHOOK_SECRET", "super-secret-webhook-key-12345")
    monkeypatch.delenv("TEST_CALL_NUMBER", raising=False)

    assert get_config().voice_agent_configured is False
    with pytest.raises(VoiceAgentError, match="TEST_CALL_NUMBER"):
        initiate_cover_call("hi", {"worker_name": "Manoj"}, 42, cfg=get_config())

    monkeypatch.setenv("TEST_CALL_NUMBER", "+91 98765 43210")
    captured: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, json={"attempt_id": "att_abc123"})

    res = initiate_cover_call("hi", {"worker_name": "Manoj"}, 42, cfg=get_config(), transport=httpx.MockTransport(handler))
    assert res["phone_number"] == "+919876543210"
    assert captured["body"]["user_config"]["user_phone_number"] == "+919876543210"


def test_voice_agent_webhook_auto_advances_and_requires_final_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "va.db"
    monkeypatch.setenv("SUPERVISOR_PIN", "4321")
    monkeypatch.setenv("SESSION_SECRET", "va-test-session-secret-12345")
    monkeypatch.setenv("TEST_CALL_NUMBER", "+919876543210")
    secret = "webhook-secret-test-987654321"
    monkeypatch.setenv("SARVAM_VA_WEBHOOK_SECRET", secret)

    engine = make_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    with factory() as db:
        seed_demo_data(db, base_today=today_ist())
        db.commit()

    def _override_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    client = TestClient(app)
    try:
        headers = {"Authorization": f"Bearer {client.post('/api/supervisor/login', json={'pin': '4321'}).json()['token']}"}
        workers = client.get("/api/supervisor/workers", headers=headers).json()
        ravi = next(w for w in workers if w["name"] == "Ravi")
        demo_day = demo_date_for(today_ist()).isoformat()

        ab = client.post(
            "/api/supervisor/absences",
            json={"worker_id": ravi["id"], "date": demo_day, "shift_id": "morning"},
            headers=headers,
        ).json()
        ap = client.post(f"/api/supervisor/absences/{ab['id']}/approve-leave", headers=headers).json()
        kumar_req_id = ap["active_plan_requests"][0]["id"]

        counter = {"n": 0}

        def fake_call(**_kw):
            counter["n"] += 1
            return {"attempt_id": f"att_{counter['n']}", "language_name": "Tamil", "phone_number": "+919876543210"}

        monkeypatch.setattr("backend.app.routers.voice_agent.initiate_cover_call", fake_call)

        assert client.post(f"/api/supervisor/cover-requests/{kumar_req_id}/call", headers=headers).status_code == 200
        assert client.post("/api/voice-agent/webhook", headers={"X-Webhook-Secret": "bad"}, json={"attempt_id": "att_1"}).status_code == 401

        # 'no' automatically calls Selvi + Manoj swap!
        w_no = client.post(
            "/api/voice-agent/webhook",
            headers={"X-Webhook-Secret": secret},
            json={"attempt_id": "att_1", "status": "completed", "final_agent_variables": {"answer": "no"}},
        )
        assert w_no.status_code == 200 and w_no.json()["changed"] is True
        ab2 = client.get(f"/api/supervisor/absences/{ab['id']}", headers=headers).json()
        assert len(ab2["active_plan_requests"]) == 2
        assert ab2["status"] == "calling"

        # Both accept -> `accepted` (supervisor must still Final confirm!)
        r1, r2 = ab2["active_plan_requests"]
        client.post(f"/api/supervisor/cover-requests/{r1['id']}/call", headers=headers)
        client.post(
            "/api/voice-agent/webhook",
            headers={"X-Webhook-Secret": secret},
            json={"attempt_id": "att_2", "status": "completed", "final_agent_variables": {"answer": "yes"}},
        )
        client.post(f"/api/supervisor/cover-requests/{r2['id']}/call", headers=headers)
        client.post(
            "/api/voice-agent/webhook",
            headers={"X-Webhook-Secret": secret},
            json={"attempt_id": "att_3", "status": "completed", "final_agent_variables": {"answer": "yes"}},
        )
        assert client.get(f"/api/supervisor/absences/{ab['id']}", headers=headers).json()["status"] == "accepted"
        assert client.post(f"/api/supervisor/absences/{ab['id']}/final-confirm", headers=headers).json()["approved"] is True
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
