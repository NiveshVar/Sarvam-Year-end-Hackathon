"""API tests for Phase 2 supervisor endpoints, approval-first outreach, auto-confirm, and PIN rate limit."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.db import Base, get_db, make_engine, make_session_factory
from backend.app.i18n import load_locale
from backend.app.main import app
from backend.app.seed import seed_demo_data


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_api.db"
    url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("SUPERVISOR_PIN", "4321")
    monkeypatch.setenv("SESSION_SECRET", "test-secret-key-for-pytest")
    monkeypatch.setenv("PIN_MAX_ATTEMPTS", "3")
    monkeypatch.setenv("PIN_LOCKOUT_MINUTES", "15")

    engine = make_engine(url)
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    with factory() as db:
        seed_demo_data(db, base_today=date(2026, 12, 26))
        db.commit()

    def _override_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _auth_header(client: TestClient) -> dict[str, str]:
    r = client.post("/api/supervisor/login", json={"pin": "4321"})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_locales_endpoint_and_exact_key_parity(client: TestClient) -> None:
    r = client.get("/api/locales")
    assert r.status_code == 200
    data = r.json()
    codes = [entry["code"] for entry in data["registry"]["languages"]]
    assert set(codes) == {"en", "ta", "hi"}
    en = load_locale("en")
    for code in ("ta", "hi"):
        loc = load_locale(code)
        assert set(loc.keys()) == set(en.keys())
        for sec, val in en.items():
            if isinstance(val, dict):
                assert set(loc[sec].keys()) == set(val.keys()), f"Missing keys in {code}.{sec}"


def test_supervisor_auth_and_pin_rate_limiting(client: TestClient) -> None:
    assert client.get("/api/supervisor/board").status_code == 401
    assert client.post("/api/supervisor/login", json={"pin": "0000"}).status_code == 401
    assert client.post("/api/supervisor/login", json={"pin": "1111"}).status_code == 401
    locked = client.post("/api/supervisor/login", json={"pin": "2222"})
    assert locked.status_code == 429 and "Retry-After" in locked.headers
    assert client.post("/api/supervisor/login", json={"pin": "4321"}).status_code == 429


def test_supervisor_full_demo_via_api_and_device_confirmation(client: TestClient) -> None:
    headers = _auth_header(client)

    board = client.get("/api/supervisor/board?date=2026-12-27", headers=headers)
    assert board.status_code == 200
    assert len(board.json()["machines"]) == 4 and len(board.json()["shifts"]) == 3

    workers = client.get("/api/supervisor/workers", headers=headers).json()
    assert len(workers) == 10
    ravi = next(w for w in workers if w["name"] == "Ravi")
    kumar = next(w for w in workers if w["name"] == "Kumar")
    selvi = next(w for w in workers if w["name"] == "Selvi")
    manoj = next(w for w in workers if w["name"] == "Manoj")

    new_link = client.post(f"/api/supervisor/workers/{ravi['id']}/portal-link", headers=headers)
    assert new_link.status_code == 200
    rev = client.post(f"/api/supervisor/portal-links/{new_link.json()['id']}/revoke", headers=headers)
    assert rev.status_code == 200 and rev.json()["revoked_at"] is not None

    # Report Ravi absent -> awaiting_plan_approval; WhatsApp links HIDDEN, device reply BLOCKED
    ab = client.post(
        "/api/supervisor/absences",
        json={"worker_id": ravi["id"], "date": "2026-12-27", "shift_id": "morning", "reason": "fever"},
        headers=headers,
    ).json()
    assert ab["status"] == "awaiting_plan_approval"
    kumar_req = ab["active_plan_requests"][0]
    assert kumar_req["worker_asked_id"] == kumar["id"]
    assert kumar_req["whatsapp_cover"] is None
    assert (
        client.post(
            f"/api/supervisor/cover-requests/{kumar_req['id']}/device-respond",
            json={"decision": "accept"},
            headers=headers,
        ).status_code
        == 400
    )

    # Approve plan -> asking, WhatsApp link now available!
    ap = client.post(f"/api/supervisor/absences/{ab['id']}/approve-plan", headers=headers)
    assert ap.status_code == 200 and ap.json()["approved"] is True
    ab = ap.json()["absence"]
    assert ab["status"] == "asking"
    assert "wa.me/" in ab["active_plan_requests"][0]["whatsapp_cover"]["url"]

    # Kumar declines -> needs_decision (NO auto-replan!)
    dec = client.post(
        f"/api/supervisor/cover-requests/{kumar_req['id']}/device-respond",
        json={"decision": "decline"},
        headers=headers,
    )
    assert dec.status_code == 200 and dec.json()["confirmed_on_supervisor_device"] is True
    assert dec.json()["absence"]["status"] == "needs_decision"

    # Supervisor clicks "Find another worker" -> proposes Selvi + Manoj swap
    replan = client.post(f"/api/supervisor/absences/{ab['id']}/replan", headers=headers).json()
    assert replan["status"] == "awaiting_plan_approval"
    swap_reqs = replan["active_plan_requests"]
    assert {r["worker_asked_id"] for r in swap_reqs} == {selvi["id"], manoj["id"]}

    # Approve swap plan -> Hindi WhatsApp link available for Manoj!
    replan_ap = client.post(f"/api/supervisor/absences/{ab['id']}/approve-plan", headers=headers).json()["absence"]
    manoj_req = next(r for r in replan_ap["active_plan_requests"] if r["worker_asked_id"] == manoj["id"])
    assert "नमस्ते Manoj" in manoj_req["whatsapp_cover"]["text"]

    # Both accept -> AUTO-CONFIRMED (no second approval!)
    for sr in replan_ap["active_plan_requests"]:
        resp = client.post(
            f"/api/supervisor/cover-requests/{sr['id']}/device-respond",
            json={"decision": "accept"},
            headers=headers,
        )
        assert resp.status_code == 200

    final_ab = client.get(f"/api/supervisor/absences/{ab['id']}", headers=headers).json()
    assert final_ab["status"] == "confirmed"

    upd = client.put("/api/supervisor/settings", json={"supervisor_language": "ta"}, headers=headers)
    assert upd.status_code == 200 and upd.json()["supervisor_language"] == "ta"

    logs = client.get("/api/supervisor/audit-logs", headers=headers)
    assert logs.status_code == 200 and len(logs.json()) >= 6

    warn = client.post(
        "/api/supervisor/roster",
        json={
            "date": "2026-12-27",
            "shift_id": "morning",
            "machine_id": "ring_frame_1",
            "worker_id": next(w["id"] for w in workers if w["name"] == "Sunita"),
        },
        headers=headers,
    )
    assert warn.status_code == 201
    assert any(w["code"] == "insufficient_rest_before" for w in warn.json()["warnings"])

    rst = client.post("/api/supervisor/reset-demo", headers=headers)
    assert rst.status_code == 200 and rst.json()["reset"] is True


def test_spa_routes_served_by_fastapi(client: TestClient) -> None:
    r = client.get("/login")
    assert r.status_code == 200 and "Shift Fixer" in r.text
    assert client.get("/api/does-not-exist").status_code == 404
