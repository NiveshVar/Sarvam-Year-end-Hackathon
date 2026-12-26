"""API tests for supervisor login, worker login, access control, leave approve/reject, and final confirm."""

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
    monkeypatch.setenv("DEMO_WORKER_PIN", "2468")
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


def _sup_auth(client: TestClient) -> dict[str, str]:
    r = client.post("/api/supervisor/login", json={"pin": "4321"})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _worker_auth(client: TestClient, phone: str, pin: str = "2468") -> dict[str, str]:
    r = client.post("/api/worker/login", json={"phone": phone, "pin": pin})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_locales_endpoint_and_exact_key_parity(client: TestClient) -> None:
    r = client.get("/api/locales")
    assert r.status_code == 200
    en = load_locale("en")
    for code in ("ta", "hi"):
        loc = load_locale(code)
        assert set(loc.keys()) == set(en.keys())
        for sec, val in en.items():
            if isinstance(val, dict):
                assert set(loc[sec].keys()) == set(val.keys()), f"Missing keys in {code}.{sec}"


def test_auth_rate_limiting_and_role_access_control(client: TestClient) -> None:
    assert client.get("/api/supervisor/board").status_code == 401
    assert client.get("/api/worker/me").status_code == 401

    # Supervisor rate limit
    assert client.post("/api/supervisor/login", json={"pin": "0000"}).status_code == 401
    assert client.post("/api/supervisor/login", json={"pin": "1111"}).status_code == 401
    assert client.post("/api/supervisor/login", json={"pin": "2222"}).status_code == 429
    assert client.post("/api/supervisor/login", json={"pin": "4321"}).status_code == 429

    # Worker login + strict role isolation (worker cannot access supervisor endpoints!)
    w_headers = _worker_auth(client, "+91 90000 00001")
    assert client.get("/api/worker/me", headers=w_headers).status_code == 200
    assert client.get("/api/supervisor/board", headers=w_headers).status_code == 403

    # Worker PIN rate limit
    assert client.post("/api/worker/login", json={"phone": "+91 90000 00002", "pin": "0000"}).status_code == 401
    assert client.post("/api/worker/login", json={"phone": "+91 90000 00002", "pin": "1111"}).status_code == 401
    assert client.post("/api/worker/login", json={"phone": "+91 90000 00002", "pin": "2222"}).status_code == 429


def test_supervisor_full_demo_approve_swap_final_confirm(client: TestClient) -> None:
    headers = _sup_auth(client)
    workers = client.get("/api/supervisor/workers", headers=headers).json()
    ravi = next(w for w in workers if w["name"] == "Ravi")
    kumar = next(w for w in workers if w["name"] == "Kumar")
    selvi = next(w for w in workers if w["name"] == "Selvi")
    manoj = next(w for w in workers if w["name"] == "Manoj")

    # Add worker with hashed PIN -> worker can log in!
    new_w = client.post(
        "/api/supervisor/workers",
        json={"name": "Deepa", "phone": "+91 90000 00055", "language": "ta", "skill_ids": ["loom_1"], "pin": "9876"},
        headers=headers,
    )
    assert new_w.status_code == 201
    assert client.post("/api/worker/login", json={"phone": "9000000055", "pin": "9876"}).status_code == 200

    # Ravi requests leave -> `requested`
    ab = client.post(
        "/api/supervisor/absences",
        json={"worker_id": ravi["id"], "date": "2026-12-27", "shift_id": "morning", "reason": "fever"},
        headers=headers,
    ).json()
    assert ab["status"] == "requested"

    # Supervisor approves leave -> auto-calls Kumar
    ab = client.post(f"/api/supervisor/absences/{ab['id']}/approve-leave", headers=headers).json()
    assert ab["status"] == "calling"
    kumar_req = ab["active_plan_requests"][0]
    assert kumar_req["worker_asked_id"] == kumar["id"]

    # Another worker (Ravi) gets 403 trying to respond to Kumar's incoming call!
    ravi_headers = _worker_auth(client, ravi["phone"])
    assert (
        client.post(f"/api/worker/me/calls/{kumar_req['id']}/respond", json={"decision": "accept"}, headers=ravi_headers).status_code
        == 403
    )

    # Kumar declines -> auto-calls Selvi + Manoj swap!
    kumar_headers = _worker_auth(client, kumar["phone"])
    dec = client.post(
        f"/api/worker/me/calls/{kumar_req['id']}/respond",
        json={"decision": "decline"},
        headers=kumar_headers,
    )
    assert dec.status_code == 200
    ab2 = client.get(f"/api/supervisor/absences/{ab['id']}", headers=headers).json()
    assert ab2["status"] == "calling"
    assert {r["worker_asked_id"] for r in ab2["active_plan_requests"]} == {selvi["id"], manoj["id"]}

    # Verify Hindi backup WhatsApp link for Manoj
    manoj_req = next(r for r in ab2["active_plan_requests"] if r["worker_asked_id"] == manoj["id"])
    assert "नमस्ते Manoj" in manoj_req["whatsapp_cover"]["text"]

    # Both accept -> `accepted` (waits for Final confirm)
    selvi_req = next(r for r in ab2["active_plan_requests"] if r["worker_asked_id"] == selvi["id"])
    assert client.post(f"/api/worker/me/calls/{selvi_req['id']}/respond", json={"decision": "accept"}, headers=_worker_auth(client, selvi["phone"])).status_code == 200
    assert client.post(f"/api/worker/me/calls/{manoj_req['id']}/respond", json={"decision": "accept"}, headers=_worker_auth(client, manoj["phone"])).status_code == 200
    assert client.get(f"/api/supervisor/absences/{ab['id']}", headers=headers).json()["status"] == "accepted"

    # Supervisor Final confirm -> `confirmed`
    fc = client.post(f"/api/supervisor/absences/{ab['id']}/final-confirm", headers=headers).json()
    assert fc["approved"] is True and fc["absence"]["status"] == "confirmed"

    # Reject leave test
    ab_rej = client.post(
        "/api/supervisor/absences",
        json={"worker_id": next(w["id"] for w in workers if w["name"] == "Suresh"), "date": "2026-12-27", "shift_id": "morning"},
        headers=headers,
    ).json()
    rej = client.post(f"/api/supervisor/absences/{ab_rej['id']}/reject-leave", headers=headers).json()
    assert rej["status"] == "rejected"


def test_spa_routes_served_by_fastapi(client: TestClient) -> None:
    assert client.get("/login").status_code == 200
    assert client.get("/worker").status_code == 200
    assert client.get("/api/does-not-exist").status_code == 404
