"""Tests for TEST_CALL_NUMBER guard, plan-approval gate, auto-confirm, no auto-replan, and log redaction."""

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
        msg='POST /api/voice-agent/webhook?secret=%s HTTP/1.1',
        args=("my-super-secret-value-123",),
        exc_info=None,
    )
    assert flt.filter(rec) is True
    assert "my-super-secret-value-123" not in rec.getMessage()
    assert "[REDACTED]" in rec.getMessage()

    rec2 = logging.LogRecord(
        name="httpx",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg="Calling https://example.com/hook?secret=topsecret999&foo=1",
        args=(),
        exc_info=None,
    )
    assert flt.filter(rec2) is True
    assert "topsecret999" not in rec2.getMessage()
    assert "secret=[REDACTED]" in rec2.getMessage()


def test_parse_webhook_answer_strict_safety() -> None:
    assert parse_webhook_answer({"final_agent_variables": {"answer": "yes"}}) == ("completed", "yes")
    assert parse_webhook_answer({"output_agent_variables": {"answer": "NO"}}) == ("completed", "no")
    assert parse_webhook_answer({"final_agent_variables": {"answer": "unclear"}}) == ("completed", "unclear")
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
    monkeypatch.setenv("SARVAM_VA_APP_VERSION", "2")
    monkeypatch.setenv("SARVAM_VA_CONNECTION_ID", "conn_1")
    monkeypatch.setenv("SARVAM_VA_AGENT_PHONE", "+918000000001")
    monkeypatch.setenv("SARVAM_VA_WEBHOOK_SECRET", "super-secret-webhook-key-12345")
    monkeypatch.delenv("TEST_CALL_NUMBER", raising=False)

    # Missing TEST_CALL_NUMBER disables calling completely!
    assert get_config().voice_agent_configured is False
    with pytest.raises(VoiceAgentError, match="TEST_CALL_NUMBER"):
        initiate_cover_call("hi", {"worker_name": "Manoj"}, 42, cfg=get_config())

    # When set, EVERY outbound call dials TEST_CALL_NUMBER!
    monkeypatch.setenv("TEST_CALL_NUMBER", "+91 98765 43210")
    assert get_config().voice_agent_configured is True
    captured: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["url"] = str(req.url)
        captured["api_key"] = req.headers.get("X-API-Key")
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, json={"attempt_id": "att_abc123"})

    res = initiate_cover_call(
        lang_code="hi",
        agent_variables={
            "worker_name": "Manoj",
            "date": "2026-12-27",
            "shift_name": "सुबह",
            "start_time": "06:00",
            "end_time": "14:00",
            "machine": "वाइंडिंग 1",
        },
        cover_request_id=42,
        cfg=get_config(),
        transport=httpx.MockTransport(handler),
    )

    assert res["phone_number"] == "+919876543210"
    assert captured["body"]["user_config"]["user_phone_number"] == "+919876543210"
    assert captured["api_key"] == "va-test-key"


def test_voice_agent_endpoints_plan_gate_auto_confirm_and_no_auto_replan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "va.db"
    url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("SUPERVISOR_PIN", "4321")
    monkeypatch.setenv("SESSION_SECRET", "va-test-session-secret-12345")
    monkeypatch.setenv("TEST_CALL_NUMBER", "+919876543210")
    secret = "webhook-secret-test-987654321"
    monkeypatch.setenv("SARVAM_VA_WEBHOOK_SECRET", secret)

    engine = make_engine(url)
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
        assert ab["status"] == "awaiting_plan_approval"
        kumar_req_id = ab["active_plan_requests"][0]["id"]

        # Calling BEFORE supervisor approves plan is BLOCKED (400 plan_not_approved)!
        blocked_call = client.post(f"/api/supervisor/cover-requests/{kumar_req_id}/call", headers=headers)
        assert blocked_call.status_code == 400 and blocked_call.json()["detail"]["code"] == "plan_not_approved"

        # Approve plan
        ap = client.post(f"/api/supervisor/absences/{ab['id']}/approve-plan", headers=headers)
        assert ap.status_code == 200 and ap.json()["absence"]["status"] == "asking"

        attempt_counter = {"n": 0}

        def fake_call(**_kw):
            attempt_counter["n"] += 1
            return {
                "attempt_id": f"att_{attempt_counter['n']}",
                "language_name": "Tamil",
                "phone_number": "+919876543210",
            }

        monkeypatch.setattr("backend.app.routers.voice_agent.initiate_cover_call", fake_call)

        # Call Kumar -> webhook with X-Webhook-Secret header works; bad secret 401
        assert client.post(f"/api/supervisor/cover-requests/{kumar_req_id}/call", headers=headers).status_code == 200
        assert client.post("/api/voice-agent/webhook", headers={"X-Webhook-Secret": "wrong"}, json={"attempt_id": "att_1"}).status_code == 401

        w_unclear = client.post(
            "/api/voice-agent/webhook",
            headers={"X-Webhook-Secret": secret},
            json={"attempt_id": "att_1", "status": "completed", "final_agent_variables": {"answer": "unclear"}},
        )
        assert w_unclear.status_code == 200 and w_unclear.json()["answer"] == "unclear" and w_unclear.json()["changed"] is False

        # Second call -> 'no' sets needs_decision (NO auto-replan!)
        assert client.post(f"/api/supervisor/cover-requests/{kumar_req_id}/call", headers=headers).status_code == 200
        w_no = client.post(
            "/api/voice-agent/webhook",
            headers={"X-Webhook-Secret": secret},
            json={"attempt_id": "att_2", "status": "completed", "final_agent_variables": {"answer": "no"}},
        )
        assert w_no.status_code == 200 and w_no.json()["changed"] is True
        ab_nd = client.get(f"/api/supervisor/absences/{ab['id']}", headers=headers).json()
        assert ab_nd["status"] == "needs_decision"

        # Supervisor manually clicks "Find another worker" -> approves swap -> both say yes -> AUTO-CONFIRMED!
        replan = client.post(f"/api/supervisor/absences/{ab['id']}/replan", headers=headers).json()
        ap2 = client.post(f"/api/supervisor/absences/{ab['id']}/approve-plan", headers=headers).json()["absence"]
        req1, req2 = ap2["active_plan_requests"]

        assert client.post(f"/api/supervisor/cover-requests/{req1['id']}/call", headers=headers).status_code == 200
        y1 = client.post(
            "/api/voice-agent/webhook",
            headers={"X-Webhook-Secret": secret},
            json={"attempt_id": "att_3", "status": "completed", "final_agent_variables": {"answer": "yes"}},
        ).json()
        assert y1["auto_confirmed"] is False

        assert client.post(f"/api/supervisor/cover-requests/{req2['id']}/call", headers=headers).status_code == 200
        y2 = client.post(
            "/api/voice-agent/webhook",
            headers={"X-Webhook-Secret": secret},
            json={"attempt_id": "att_4", "status": "completed", "final_agent_variables": {"answer": "yes"}},
        ).json()
        assert y2["auto_confirmed"] is True

        ab_final = client.get(f"/api/supervisor/absences/{ab['id']}", headers=headers).json()
        assert ab_final["status"] == "confirmed"
        assert all(r["confirmed_via_call"] is True for r in ab_final["active_plan_requests"])
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
