"""API tests for Phase 2 supervisor endpoints, PIN rate limiting, links, and locales."""

from __future__ import annotations

import os
from datetime import date, timedelta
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
    # Unauthenticated access rejected
    assert client.get("/api/supervisor/board").status_code == 401

    # 2 wrong attempts -> 401, 3rd wrong attempt -> 429 lockout
    assert client.post("/api/supervisor/login", json={"pin": "0000"}).status_code == 401
    assert client.post("/api/supervisor/login", json={"pin": "1111"}).status_code == 401
    locked = client.post("/api/supervisor/login", json={"pin": "2222"})
    assert locked.status_code == 429
    assert "Retry-After" in locked.headers

    # Even the correct PIN is blocked while locked out!
    assert client.post("/api/supervisor/login", json={"pin": "4321"}).status_code == 429


def test_supervisor_full_demo_via_api_and_device_confirmation(client: TestClient) -> None:
    headers = _auth_header(client)

    # Board shows tomorrow's morning shift with 4 staffed machines
    board = client.get("/api/supervisor/board?date=2026-12-27", headers=headers)
    assert board.status_code == 200
    bdata = board.json()
    assert len(bdata["machines"]) == 4
    assert len(bdata["shifts"]) == 3

    # Workers CRUD + portal link issue/revoke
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

    # Report Ravi absent -> Kumar direct cover
    ab_res = client.post(
        "/api/supervisor/absences",
        json={"worker_id": ravi["id"], "date": "2026-12-27", "shift_id": "morning", "reason": "fever"},
        headers=headers,
    )
    assert ab_res.status_code == 201
    ab = ab_res.json()
    assert ab["status"] == "asking"
    assert len(ab["active_plan_requests"]) == 1
    assert ab["active_plan_requests"][0]["worker_asked_id"] == kumar["id"]
    assert "wa.me/" in ab["active_plan_requests"][0]["whatsapp_cover"]["url"]

    # Kumar declines on supervisor device -> Selvi (ta) + Manoj (hi) swap proposed!
    kumar_req_id = ab["active_plan_requests"][0]["id"]
    dec = client.post(
        f"/api/supervisor/cover-requests/{kumar_req_id}/device-respond",
        json={"decision": "decline"},
        headers=headers,
    )
    assert dec.status_code == 200
    assert dec.json()["confirmed_on_supervisor_device"] is True
    swap_reqs = dec.json()["absence"]["active_plan_requests"]
    assert {r["worker_asked_id"] for r in swap_reqs} == {selvi["id"], manoj["id"]}

    # Verify Manoj's WhatsApp message is in Hindi (contains Devanagari)
    manoj_req = next(r for r in swap_reqs if r["worker_asked_id"] == manoj["id"])
    assert "नमस्ते Manoj" in manoj_req["whatsapp_cover"]["text"]

    # Both accept
    for sr in swap_reqs:
        resp = client.post(
            f"/api/supervisor/cover-requests/{sr['id']}/device-respond",
            json={"decision": "accept"},
            headers=headers,
        )
        assert resp.status_code == 200

    # Approve plan
    app_res = client.post(f"/api/supervisor/absences/{ab['id']}/approve", headers=headers)
    assert app_res.status_code == 200
    assert app_res.json()["approved"] is True
    assert app_res.json()["absence"]["status"] == "confirmed"

    # Setup + Audit + Reset demo
    upd = client.put("/api/supervisor/settings", json={"supervisor_language": "ta"}, headers=headers)
    assert upd.status_code == 200 and upd.json()["supervisor_language"] == "ta"

    logs = client.get("/api/supervisor/audit-logs", headers=headers)
    assert logs.status_code == 200 and len(logs.json()) >= 5

    # Roster warning when assigning worker with insufficient rest
    warn = client.post(
        "/api/supervisor/roster",
        json={"date": "2026-12-27", "shift_id": "morning", "machine_id": "ring_frame_1", "worker_id": next(w["id"] for w in workers if w["name"] == "Sunita")},
        headers=headers,
    )
    assert warn.status_code == 201
    assert any(w["code"] == "insufficient_rest_before" for w in warn.json()["warnings"])

    rst = client.post("/api/supervisor/reset-demo", headers=headers)
    assert rst.status_code == 200 and rst.json()["reset"] is True


def test_spa_routes_served_by_fastapi(client: TestClient) -> None:
    r = client.get("/login")
    assert r.status_code == 200
    assert "Shift Fixer" in r.text
    r_api_404 = client.get("/api/does-not-exist")
    assert r_api_404.status_code == 404
