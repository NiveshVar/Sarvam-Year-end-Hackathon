"""Worker portal and cover-link API tests (Phase 3)."""

from __future__ import annotations

from datetime import date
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
    kumar = next(w for w in workers if w["name"] == "Kumar")
    selvi = next(w for w in workers if w["name"] == "Selvi")
    manoj = next(w for w in workers if w["name"] == "Manoj")

    # 1. Ravi opens his portal link -> sees upcoming shift, reports absent for tomorrow morning
    ravi_token = ravi["portal_link"]["token"]
    portal = client.get(f"/api/worker/portal/{ravi_token}")
    assert portal.status_code == 200
    assert portal.json()["worker"]["language"] == "ta"

    rep = client.post(
        f"/api/worker/portal/{ravi_token}/absences",
        json={"date": demo_date_for(today_ist()).isoformat(), "shift_id": "morning", "reason": "fever"},
    )
    assert rep.status_code == 201
    ab_id = rep.json()["id"]

    # 2. Kumar gets WhatsApp cover link and declines via worker endpoint
    ab = client.get(f"/api/supervisor/absences/{ab_id}", headers=headers).json()
    kumar_link = ab["active_plan_requests"][0]["cover_link"]
    kumar_token = kumar_link.rsplit("/", 1)[-1]

    k_view = client.get(f"/api/worker/cover/{kumar_token}")
    assert k_view.status_code == 200
    assert k_view.json()["status"] == "pending"
    assert k_view.json()["worker"]["name"] == "Kumar"

    k_dec = client.post(f"/api/worker/cover/{kumar_token}/respond", json={"decision": "decline"})
    assert k_dec.status_code == 200
    assert k_dec.json()["changed"] is True
    assert k_dec.json()["request"]["status"] == "declined"

    # Duplicate decline is idempotent
    k_dup = client.post(f"/api/worker/cover/{kumar_token}/respond", json={"decision": "decline"})
    assert k_dup.status_code == 200 and k_dup.json()["changed"] is False

    # 3. Selvi (ta) and Manoj (hi) both open cover links and accept!
    ab2 = client.get(f"/api/supervisor/absences/{ab_id}", headers=headers).json()
    swap_reqs = ab2["active_plan_requests"]
    assert {r["worker_asked_id"] for r in swap_reqs} == {selvi["id"], manoj["id"]}

    manoj_token = next(r for r in swap_reqs if r["worker_asked_id"] == manoj["id"])["cover_link"].rsplit("/", 1)[-1]
    selvi_token = next(r for r in swap_reqs if r["worker_asked_id"] == selvi["id"])["cover_link"].rsplit("/", 1)[-1]

    m_view = client.get(f"/api/worker/cover/{manoj_token}")
    assert m_view.json()["worker"]["language"] == "hi"
    s_view = client.get(f"/api/worker/cover/{selvi_token}")
    assert s_view.json()["worker"]["language"] == "ta"

    assert client.post(f"/api/worker/cover/{selvi_token}/respond", json={"decision": "accept"}).json()["changed"] is True
    # Duplicate accept does nothing
    assert client.post(f"/api/worker/cover/{selvi_token}/respond", json={"decision": "accept"}).json()["changed"] is False
    assert client.post(f"/api/worker/cover/{manoj_token}/respond", json={"decision": "accept"}).json()["changed"] is True

    # 4. Supervisor approves -> worker result view shows updated machine!
    app_res = client.post(f"/api/supervisor/absences/{ab_id}/approve", headers=headers)
    assert app_res.status_code == 200 and app_res.json()["approved"] is True

    s_after = client.get(f"/api/worker/cover/{selvi_token}").json()
    assert s_after["absence_status"] == "confirmed"
    assert s_after["current_machine_ids"] == ["ring_frame_1"]

    m_after = client.get(f"/api/worker/cover/{manoj_token}").json()
    assert m_after["absence_status"] == "confirmed"
    assert m_after["current_machine_ids"] == ["winding_1"]


def test_revoked_portal_and_cover_links_return_410(client: TestClient) -> None:
    headers = _sup_headers(client)
    workers = client.get("/api/supervisor/workers", headers=headers).json()
    ravi = next(w for w in workers if w["name"] == "Ravi")
    link_id = ravi["portal_link"]["id"]
    token = ravi["portal_link"]["token"]

    assert client.post(f"/api/supervisor/portal-links/{link_id}/revoke", headers=headers).status_code == 200
    assert client.get(f"/api/worker/portal/{token}").status_code == 410
    assert client.post(
        f"/api/worker/portal/{token}/absences",
        json={"date": demo_date_for(today_ist()).isoformat(), "shift_id": "morning"},
    ).status_code == 410

    # Revoked cover link also returns 410
    ab = client.post(
        "/api/supervisor/absences",
        json={"worker_id": ravi["id"], "date": demo_date_for(today_ist()).isoformat(), "shift_id": "morning"},
        headers=headers,
    ).json()
    req_id = ab["active_plan_requests"][0]["id"]
    c_token = ab["active_plan_requests"][0]["cover_link"].rsplit("/", 1)[-1]
    assert client.post(f"/api/supervisor/cover-requests/{req_id}/revoke", headers=headers).status_code == 200
    assert client.get(f"/api/worker/cover/{c_token}").status_code == 410
    assert client.post(f"/api/worker/cover/{c_token}/respond", json={"decision": "accept"}).status_code == 410
