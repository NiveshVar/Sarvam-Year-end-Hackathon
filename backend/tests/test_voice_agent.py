"""Mocked tests for Sarvam Voice Agents outbound cover calls and webhook handling."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.config import get_config, today_ist
from backend.app.db import Base, get_db, make_engine, make_session_factory
from backend.app.main import app
from backend.app.seed import demo_date_for, seed_demo_data
from backend.app.voice_agent import initiate_cover_call, parse_webhook_answer


def test_parse_webhook_answer_strict_safety() -> None:
    assert parse_webhook_answer({"final_agent_variables": {"answer": "yes"}}) == ("completed", "yes")
    assert parse_webhook_answer({"output_agent_variables": {"answer": "NO"}}) == ("completed", "no")
    assert parse_webhook_answer({"final_agent_variables": {"answer": "unclear"}}) == ("completed", "unclear")
    # Invalid / missing / silence / failure -> NEVER treated as yes
    assert parse_webhook_answer({"final_agent_variables": {"answer": "maybe"}}) == ("completed", "unclear")
    assert parse_webhook_answer({}) == ("completed", "unclear")
    assert parse_webhook_answer({"status": "no_answer", "final_agent_variables": {"answer": "yes"}}) == (
        "no_answer",
        "unclear",
    )
    assert parse_webhook_answer({"status": "failed", "answer": "yes"}) == ("failed", "unclear")


def test_initiate_cover_call_matches_sarvam_openapi_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://shift-fixer.onrender.com")
    monkeypatch.setenv("SARVAM_VA_API_KEY", "va-test-key")
    monkeypatch.setenv("SARVAM_VA_ORG_ID", "org_123")
    monkeypatch.setenv("SARVAM_VA_WORKSPACE_ID", "ws_456")
    monkeypatch.setenv("SARVAM_VA_APP_ID", "app_789")
    monkeypatch.setenv("SARVAM_VA_APP_VERSION", "2")
    monkeypatch.setenv("SARVAM_VA_CONNECTION_ID", "conn_1")
    monkeypatch.setenv("SARVAM_VA_AGENT_PHONE", "+918000000001")
    monkeypatch.setenv("SARVAM_VA_WEBHOOK_SECRET", "super-secret-webhook-key-12345")

    captured: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["url"] = str(req.url)
        captured["api_key"] = req.headers.get("X-API-Key")
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, json={"attempt_id": "att_abc123"})

    res = initiate_cover_call(
        phone_number="+91 90000 00006",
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

    assert res["attempt_id"] == "att_abc123"
    assert res["language_name"] == "Hindi"
    assert res["phone_number"] == "+919000000006"
    assert captured["url"] == "https://apps.sarvam.ai/api/outbounds/v1/orgs/org_123/workspaces/ws_456/outbounds"
    assert captured["api_key"] == "va-test-key"
    assert captured["body"]["app_config"]["app_version"] == 2
    assert captured["body"]["app_config"]["app_overrides"]["initial_language_name"] == "Hindi"
    assert captured["body"]["app_config"]["agent_variables"]["language"] == "Hindi"
    assert "secret=super-secret-webhook-key-12345" in captured["body"]["webhook_config"]["url"]


def test_voice_agent_endpoints_webhook_outcomes_and_unconfigured_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "va.db"
    url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("SUPERVISOR_PIN", "4321")
    monkeypatch.setenv("SESSION_SECRET", "va-test-session-secret-12345")
    for k in (
        "SARVAM_VA_API_KEY",
        "SARVAM_VA_ORG_ID",
        "SARVAM_VA_WORKSPACE_ID",
        "SARVAM_VA_APP_ID",
        "SARVAM_VA_CONNECTION_ID",
        "SARVAM_VA_AGENT_PHONE",
        "SARVAM_VA_WEBHOOK_SECRET",
    ):
        monkeypatch.delenv(k, raising=False)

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
        assert client.get("/api/supervisor/voice-agent/status", headers=headers).json() == {"configured": False}

        workers = client.get("/api/supervisor/workers", headers=headers).json()
        ravi = next(w for w in workers if w["name"] == "Ravi")
        demo_day = demo_date_for(today_ist()).isoformat()
        ab = client.post(
            "/api/supervisor/absences",
            json={"worker_id": ravi["id"], "date": demo_day, "shift_id": "morning"},
            headers=headers,
        ).json()
        kumar_req_id = ab["active_plan_requests"][0]["id"]

        # Unconfigured -> 503
        assert client.post(f"/api/supervisor/cover-requests/{kumar_req_id}/call", headers=headers).status_code == 503

        # Configure webhook secret & mock outbound call
        secret = "webhook-secret-test-987654321"
        monkeypatch.setenv("SARVAM_VA_WEBHOOK_SECRET", secret)
        attempt_counter = {"n": 0}

        def fake_call(**_kw):
            attempt_counter["n"] += 1
            return {
                "attempt_id": f"att_{attempt_counter['n']}",
                "language_name": "Tamil",
                "phone_number": "+919000000005",
            }

        monkeypatch.setattr("backend.app.routers.voice_agent.initiate_cover_call", fake_call)

        # Call Kumar -> webhook with bad secret fails 401
        c1 = client.post(f"/api/supervisor/cover-requests/{kumar_req_id}/call", headers=headers)
        assert c1.status_code == 200
        assert (
            client.post("/api/voice-agent/webhook?secret=wrong", json={"attempt_id": "att_1"}).status_code == 401
        )

        # Unclear call leaves request PENDING (never treated as yes!)
        w_unclear = client.post(
            f"/api/voice-agent/webhook?secret={secret}",
            json={"attempt_id": "att_1", "status": "completed", "final_agent_variables": {"answer": "unclear"}},
        )
        assert w_unclear.status_code == 200
        assert w_unclear.json()["answer"] == "unclear"
        assert w_unclear.json()["changed"] is False

        # Duplicate callback for att_1 is idempotent
        assert (
            client.post(f"/api/voice-agent/webhook?secret={secret}", json={"attempt_id": "att_1"}).json()["changed"]
            is False
        )

        # Second call to Kumar -> 'no' declines & triggers Selvi + Manoj swap!
        c2 = client.post(f"/api/supervisor/cover-requests/{kumar_req_id}/call", headers=headers)
        assert c2.status_code == 200
        w_no = client.post(
            f"/api/voice-agent/webhook?secret={secret}",
            json={"attempt_id": "att_2", "status": "completed", "final_agent_variables": {"answer": "no"}},
        )
        assert w_no.status_code == 200 and w_no.json()["answer"] == "no" and w_no.json()["changed"] is True

        ab_after = client.get(f"/api/supervisor/absences/{ab['id']}", headers=headers).json()
        assert len(ab_after["active_plan_requests"]) == 2

        # Call Selvi -> 'yes' accepts with confirmed_via_call=True (still awaits supervisor approval!)
        selvi_req_id = ab_after["active_plan_requests"][0]["id"]
        c3 = client.post(f"/api/supervisor/cover-requests/{selvi_req_id}/call", headers=headers)
        assert c3.status_code == 200
        w_yes = client.post(
            f"/api/voice-agent/webhook?secret={secret}",
            json={"attempt_id": "att_3", "status": "completed", "final_agent_variables": {"answer": "yes"}},
        )
        assert w_yes.status_code == 200 and w_yes.json()["answer"] == "yes" and w_yes.json()["changed"] is True

        ab_final = client.get(f"/api/supervisor/absences/{ab['id']}", headers=headers).json()
        accepted = next(r for r in ab_final["active_plan_requests"] if r["id"] == selvi_req_id)
        assert accepted["status"] == "accepted"
        assert accepted["confirmed_via_call"] is True
        assert ab_final["status"] == "asking"  # Still waiting for Manoj
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
