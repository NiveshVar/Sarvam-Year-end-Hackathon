"""Worker portal & backup cover-link tests aligned with Approve leave -> Calling -> Accepted -> Final confirm."""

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
    monkeypatch.setenv("DEMO_WORKER_PIN", "2468")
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


def test_worker_portal_and_backup_cover_link_flow(client: TestClient) -> None:
    headers = _sup_headers(client)
    workers = client.get("/api/supervisor/workers", headers=headers).json()
    ravi = next(w for w in workers if w["name"] == "Ravi")
    selvi = next(w for w in workers if w["name"] == "Selvi")
    manoj = next(w for w in workers if w["name"] == "Manoj")
    demo_day = demo_date_for(today_ist()).isoformat()

    ravi_token = ravi["portal_link"]["token"]
    portal = client.get(f"/api/worker/portal/{ravi_token}")
    assert portal.status_code == 200 and portal.json()["worker"]["language"] == "ta"

    rep = client.post(f"/api/worker/portal/{ravi_token}/absences", json={"date": demo_day, "shift_id": "morning", "reason": "fever"})
    assert rep.status_code == 201 and rep.json()["status"] == "requested"
    ab_id = rep.json()["id"]

    # Approve leave -> auto-calls Kumar
    ap1 = client.post(f"/api/supervisor/absences/{ab_id}/approve-leave", headers=headers).json()
    kumar_token = ap1["active_plan_requests"][0]["cover_link"].rsplit("/", 1)[-1]
    assert client.get(f"/api/worker/cover/{kumar_token}").json()["status"] == "calling"

    # Kumar declines -> auto-calls Selvi + Manoj swap!
    assert client.post(f"/api/worker/cover/{kumar_token}/respond", json={"decision": "decline"}).json()["changed"] is True
    assert client.post(f"/api/worker/cover/{kumar_token}/respond", json={"decision": "decline"}).json()["changed"] is False

    ab2 = client.get(f"/api/supervisor/absences/{ab_id}", headers=headers).json()
    swap_reqs = ab2["active_plan_requests"]
    assert {r["worker_asked_id"] for r in swap_reqs} == {selvi["id"], manoj["id"]}
    manoj_token = next(r for r in swap_reqs if r["worker_asked_id"] == manoj["id"])["cover_link"].rsplit("/", 1)[-1]
    selvi_token = next(r for r in swap_reqs if r["worker_asked_id"] == selvi["id"])["cover_link"].rsplit("/", 1)[-1]

    assert client.post(f"/api/worker/cover/{selvi_token}/respond", json={"decision": "accept"}).json()["changed"] is True
    assert client.post(f"/api/worker/cover/{manoj_token}/respond", json={"decision": "accept", "via_voice_screen": True}).json()["changed"] is True
    assert client.get(f"/api/supervisor/absences/{ab_id}", headers=headers).json()["status"] == "accepted"

    # Final confirm -> roster updated!
    fc = client.post(f"/api/supervisor/absences/{ab_id}/final-confirm", headers=headers).json()
    assert fc["approved"] is True and fc["absence"]["status"] == "confirmed"
    assert client.get(f"/api/worker/cover/{selvi_token}").json()["current_machine_ids"] == ["ring_frame_1"]
    assert client.get(f"/api/worker/cover/{manoj_token}").json()["current_machine_ids"] == ["winding_1"]


def test_revoked_portal_and_cover_links_return_410(client: TestClient) -> None:
    headers = _sup_headers(client)
    workers = client.get("/api/supervisor/workers", headers=headers).json()
    ravi = next(w for w in workers if w["name"] == "Ravi")
    link_id = ravi["portal_link"]["id"]
    token = ravi["portal_link"]["token"]
    demo_day = demo_date_for(today_ist()).isoformat()

    assert client.post(f"/api/supervisor/portal-links/{link_id}/revoke", headers=headers).status_code == 200
    assert client.get(f"/api/worker/portal/{token}").status_code == 410
    ab = client.post(
        "/api/supervisor/absences",
        json={"worker_id": ravi["id"], "date": demo_day, "shift_id": "morning"},
        headers=headers,
    ).json()
    ap = client.post(f"/api/supervisor/absences/{ab['id']}/approve-leave", headers=headers).json()
    req_id = ap["active_plan_requests"][0]["id"]
    c_token = ap["active_plan_requests"][0]["cover_link"].rsplit("/", 1)[-1]
    assert client.post(f"/api/supervisor/cover-requests/{req_id}/revoke", headers=headers).status_code == 200
    assert client.get(f"/api/worker/cover/{c_token}").status_code == 410
