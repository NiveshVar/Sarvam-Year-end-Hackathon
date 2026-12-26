"""Worker portal and cover-link API tests enforcing plan-approval gate and auto-confirm."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.config import today_ist
from backend.app.db import Base, get_db, make_engine, make_session_factory
from backend.app.main import app
from backend.app.seed import demo_date_for, seed_demo_data


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_worker.db"
    url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("SUPERVISOR_PIN", "4321")
    monkeypatch.setenv("SESSION_SECRET", "test-secret-worker-suite")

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
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _sup_headers(client: TestClient) -> dict[str, str]:
    r = client.post("/api/supervisor/login", json={"pin": "4321"})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_worker_portal_and_full_mobile_cover_flow(client: TestClient) -> None:
    headers = _sup_headers(client)
    workers = client.get("/api/supervisor/workers", headers=headers).json()
    ravi = next(w for w in workers if w["name"] == "Ravi")
    selvi = next(w for w in workers if w["name"] == "Selvi")
    manoj = next(w for w in workers if w["name"] == "Manoj")
    demo_day = demo_date_for(today_ist()).isoformat()

    # 1. Ravi reports absent -> awaiting_plan_approval
    ravi_token = ravi["portal_link"]["token"]
    portal = client.get(f"/api/worker/portal/{ravi_token}")
    assert portal.status_code == 200 and portal.json()["worker"]["language"] == "ta"

    rep = client.post(
        f"/api/worker/portal/{ravi_token}/absences",
        json={"date": demo_day, "shift_id": "morning", "reason": "fever"},
    )
    assert rep.status_code == 201
    ab_id = rep.json()["id"]

    # 2. Supervisor approves Kumar plan -> cover link becomes active
    ap1 = client.post(f"/api/supervisor/absences/{ab_id}/approve-plan", headers=headers).json()["absence"]
    kumar_token = ap1["active_plan_requests"][0]["cover_link"].rsplit("/", 1)[-1]

    k_view = client.get(f"/api/worker/cover/{kumar_token}")
    assert k_view.status_code == 200 and k_view.json()["status"] == "pending"

    k_dec = client.post(f"/api/worker/cover/{kumar_token}/respond", json={"decision": "decline"})
    assert k_dec.status_code == 200 and k_dec.json()["changed"] is True
    assert client.post(f"/api/worker/cover/{kumar_token}/respond", json={"decision": "decline"}).json()["changed"] is False

    # No auto-replan -> supervisor chooses "Find another worker"
    ab_nd = client.get(f"/api/supervisor/absences/{ab_id}", headers=headers).json()
    assert ab_nd["status"] == "needs_decision"
    replan = client.post(f"/api/supervisor/absences/{ab_id}/replan", headers=headers).json()
    assert replan["status"] == "awaiting_plan_approval"

    # Supervisor approves Selvi + Manoj swap
    ap2 = client.post(f"/api/supervisor/absences/{ab_id}/approve-plan", headers=headers).json()["absence"]
    swap_reqs = ap2["active_plan_requests"]
    assert {r["worker_asked_id"] for r in swap_reqs} == {selvi["id"], manoj["id"]}

    manoj_token = next(r for r in swap_reqs if r["worker_asked_id"] == manoj["id"])["cover_link"].rsplit("/", 1)[-1]
    selvi_token = next(r for r in swap_reqs if r["worker_asked_id"] == selvi["id"])["cover_link"].rsplit("/", 1)[-1]

    assert client.get(f"/api/worker/cover/{manoj_token}").json()["worker"]["language"] == "hi"
    assert client.get(f"/api/worker/cover/{selvi_token}").json()["worker"]["language"] == "ta"

    assert client.post(f"/api/worker/cover/{selvi_token}/respond", json={"decision": "accept"}).json()["changed"] is True
    assert client.post(f"/api/worker/cover/{selvi_token}/respond", json={"decision": "accept"}).json()["changed"] is False

    # Manoj accepts -> AUTO-CONFIRMED, updated shifts immediately visible!
    m_acc = client.post(
        f"/api/worker/cover/{manoj_token}/respond", json={"decision": "accept", "via_voice_screen": True}
    ).json()
    assert m_acc["changed"] is True and m_acc["auto_confirmed"] is True
    assert m_acc["request"]["confirmed_via_voice_screen"] is True

    s_after = client.get(f"/api/worker/cover/{selvi_token}").json()
    assert s_after["absence_status"] == "confirmed" and s_after["current_machine_ids"] == ["ring_frame_1"]
    m_after = client.get(f"/api/worker/cover/{manoj_token}").json()
    assert m_after["absence_status"] == "confirmed" and m_after["current_machine_ids"] == ["winding_1"]


def test_revoked_portal_and_cover_links_return_410(client: TestClient) -> None:
    headers = _sup_headers(client)
    workers = client.get("/api/supervisor/workers", headers=headers).json()
    ravi = next(w for w in workers if w["name"] == "Ravi")
    link_id = ravi["portal_link"]["id"]
    token = ravi["portal_link"]["token"]
    demo_day = demo_date_for(today_ist()).isoformat()

    assert client.post(f"/api/supervisor/portal-links/{link_id}/revoke", headers=headers).status_code == 200
    assert client.get(f"/api/worker/portal/{token}").status_code == 410
    assert client.post(f"/api/worker/portal/{token}/absences", json={"date": demo_day, "shift_id": "morning"}).status_code == 410

    ab = client.post(
        "/api/supervisor/absences",
        json={"worker_id": ravi["id"], "date": demo_day, "shift_id": "morning"},
        headers=headers,
    ).json()
    ap = client.post(f"/api/supervisor/absences/{ab['id']}/approve-plan", headers=headers).json()["absence"]
    req_id = ap["active_plan_requests"][0]["id"]
    c_token = ap["active_plan_requests"][0]["cover_link"].rsplit("/", 1)[-1]
    assert client.post(f"/api/supervisor/cover-requests/{req_id}/revoke", headers=headers).status_code == 200
    assert client.get(f"/api/worker/cover/{c_token}").status_code == 410
    assert client.post(f"/api/worker/cover/{c_token}/respond", json={"decision": "accept"}).status_code == 410
