"""Tests for Sarvam Voice Agents live-call signed-URL proxy, session config, extraction, and HMAC webhooks."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.config import get_config, today_ist
from backend.app.db import Base, get_db, make_engine, make_session_factory
from backend.app.main import app
from backend.app.models import Absence, Assignment, CoverRequest, Worker
from backend.app.routers import live_calls
from backend.app.schemas import VoiceExtraction
from backend.app.seed import seed_demo_data
from backend.app.workflow import approve_leave, report_absence


def _make_client(tmp_path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "live_calls.db"
    engine = make_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(engine)
    sf = make_session_factory(engine)
    with sf() as db:
        seed_demo_data(db, base_today=today_ist())
        db.commit()

    def _override_db():
        with sf() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db
    monkeypatch.setenv("SARVAM_VA_API_KEY", "test-va-secret-key-do-not-leak")
    monkeypatch.setenv("SARVAM_VA_ORG_ID", "org-test-1")
    monkeypatch.setenv("SARVAM_VA_WORKSPACE_ID", "ws-test-1")
    monkeypatch.setenv("SARVAM_VA_APP_ID", "cover-app-1")
    monkeypatch.setenv("SARVAM_VA_APP_VERSION", "1")
    monkeypatch.setenv("SARVAM_VA_LEAVE_APP_ID", "leave-app-1")
    monkeypatch.setenv("SARVAM_VA_LEAVE_APP_VERSION", "2")
    monkeypatch.setenv("SARVAM_VA_WEBHOOK_SECRET", "whsec_test_secret_123456")
    return TestClient(app), sf, engine


def _login_worker(client: TestClient, phone: str) -> str:
    res = client.post("/api/worker/login", json={"phone": phone, "pin": get_config().demo_worker_pin})
    assert res.status_code == 200
    return res.json()["token"]


def test_proxy_requires_auth_allowlists_apps_and_never_leaks_key(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _sf, engine = _make_client(tmp_path, monkeypatch)
    try:
        # Unauthenticated request rejected
        unauth = client.get("/api/sarvam/orgs/org-test-1/workspaces/ws-test-1/apps/leave-app-1/url?interaction_type=call")
        assert unauth.status_code == 401

        token = _login_worker(client, "+91 90000 00001")
        headers = {"Authorization": f"Bearer {token}"}

        # Wrong org/workspace/app rejected with 403
        for path in (
            "/api/sarvam/orgs/other-org/workspaces/ws-test-1/apps/leave-app-1/url",
            "/api/sarvam/orgs/org-test-1/workspaces/other-ws/apps/leave-app-1/url",
            "/api/sarvam/orgs/org-test-1/workspaces/ws-test-1/apps/other-app/url",
        ):
            r = client.get(path, headers=headers)
            assert r.status_code == 403

        # Allowed app proxies with server-side X-API-Key and returns ONLY signed url + reference_id
        seen: dict[str, Any] = {}

        def _handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            seen["api_key"] = request.headers.get("X-API-Key")
            return httpx.Response(200, json={"url": "wss://apps.sarvam.ai/signed-demo", "reference_id": "ref-123"})

        orig_fetch = live_calls.fetch_signed_ws_url

        def _patched_fetch(**kwargs):
            kwargs["transport"] = httpx.MockTransport(_handler)
            return orig_fetch(**kwargs)

        monkeypatch.setattr(live_calls, "fetch_signed_ws_url", _patched_fetch)
        ok = client.get(
            "/api/sarvam/orgs/org-test-1/workspaces/ws-test-1/apps/leave-app-1/url?interaction_type=call&version=2",
            headers=headers,
        )
        assert ok.status_code == 200
        assert ok.json() == {"url": "wss://apps.sarvam.ai/signed-demo", "reference_id": "ref-123"}
        assert seen["api_key"] == "test-va-secret-key-do-not-leak"
        assert "test-va-secret-key-do-not-leak" not in ok.text
        assert "version=2" in seen["url"]
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_live_configs_and_extractors_validate_strictly(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, sf, engine = _make_client(tmp_path, monkeypatch)
    try:
        ravi_token = _login_worker(client, "+91 90000 00001")
        ravi_headers = {"Authorization": f"Bearer {ravi_token}"}

        leave_cfg = client.get("/api/worker/me/live-leave-config", headers=ravi_headers)
        assert leave_cfg.status_code == 200
        data = leave_cfg.json()
        assert data["configured"] is True
        assert data["app_id"] == "leave-app-1"
        assert data["version"] == 2
        assert data["agent_variables"]["worker_name"] == "Ravi"
        assert (today_ist() + timedelta(days=1)).isoformat() in data["agent_variables"]["upcoming_shifts"]
        assert "test-va-secret-key-do-not-leak" not in leave_cfg.text

        # Create tomorrow morning absence for Ravi and approve leave -> Kumar gets incoming cover call
        demo_day = today_ist() + timedelta(days=1)
        with sf() as db:
            ravi = db.scalar(select(Worker).where(Worker.name == "Ravi"))
            kumar = db.scalar(select(Worker).where(Worker.name == "Kumar"))
            assert ravi and kumar
            ab, _ = report_absence(db, worker_id=ravi.id, absence_date=demo_day, shift_id="morning", actor="worker:1")
            approve_leave(db, ab.id, actor="supervisor")
            req = db.scalar(select(CoverRequest).where(CoverRequest.worker_asked_id == kumar.id))
            assert req is not None
            req_id = req.id
            db.commit()

        # Ravi cannot access Kumar's cover call config
        assert client.get(f"/api/worker/me/calls/{req_id}/live-config", headers=ravi_headers).status_code == 403

        kumar_token = _login_worker(client, "+91 90000 00005")
        kumar_headers = {"Authorization": f"Bearer {kumar_token}"}
        cov_cfg = client.get(f"/api/worker/me/calls/{req_id}/live-config", headers=kumar_headers)
        assert cov_cfg.status_code == 200
        cdata = cov_cfg.json()
        assert cdata["configured"] is True
        assert cdata["app_id"] == "cover-app-1"
        assert cdata["agent_variables"]["worker_name"] == "Kumar"
        assert "test-va-secret-key-do-not-leak" not in cov_cfg.text

        # Extractor mocked: leave extraction + empty transcript never invents values
        empty_ext = client.post("/api/worker/me/live-leave-extract", json={"messages": []}, headers=ravi_headers)
        assert empty_ext.status_code == 200
        assert empty_ext.json()["ready_to_confirm"] is False

        monkeypatch.setattr(
            live_calls,
            "extract_absence_intent",
            lambda **_: VoiceExtraction(
                intent="report_absence",
                date_iso=demo_day.isoformat(),
                shift_id="morning",
                reason="fever",
            ),
        )
        good_ext = client.post(
            "/api/worker/me/live-leave-extract",
            json={"messages": [{"role": "user", "content": "Tomorrow morning fever"}]},
            headers=ravi_headers,
        )
        assert good_ext.status_code == 200
        assert good_ext.json()["ready_to_confirm"] is True
        assert good_ext.json()["extraction"]["reason"] == "fever"

        # Cover extractor: empty -> unclear (never yes)
        assert (
            client.post(f"/api/worker/me/calls/{req_id}/live-extract", json={"messages": []}, headers=kumar_headers)
            .json()["answer"]
            == "unclear"
        )
        monkeypatch.setattr(live_calls, "_classify_yes_no_strict", lambda _t: "yes")
        ans = client.post(
            f"/api/worker/me/calls/{req_id}/live-extract",
            json={"messages": [{"role": "user", "content": "Yes I can come"}]},
            headers=kumar_headers,
        )
        assert ans.status_code == 200
        assert ans.json()["answer"] == "yes"
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_webhook_accepts_sarvam_hmac_signature(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _sf, engine = _make_client(tmp_path, monkeypatch)
    try:
        body = json.dumps({"attempt_id": "nonexistent"}).encode("utf-8")
        ts = "1700000000"
        sig = hmac.new(b"whsec_test_secret_123456", f"{ts}.".encode() + body, hashlib.sha256).hexdigest()

        # Bad signature -> 401
        bad = client.post(
            "/api/voice-agent/webhook",
            content=body,
            headers={"Content-Type": "application/json", "Sarvam-Timestamp": ts, "Sarvam-Signature": "sha256=bad"},
        )
        assert bad.status_code == 401

        # Valid signature passes auth (returns 404 for unknown attempt_id)
        good = client.post(
            "/api/voice-agent/webhook",
            content=body,
            headers={"Content-Type": "application/json", "Sarvam-Timestamp": ts, "Sarvam-Signature": f"sha256={sig}"},
        )
        assert good.status_code == 404
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
