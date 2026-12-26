"""Workflow tests for the final flow: Requested -> Approve/Reject -> Calling -> Accepted -> Final confirm."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db import Base, make_engine, make_session_factory
from backend.app.i18n import load_locale, translate
from backend.app.models import (
    AbsenceStatus,
    Assignment,
    AuditLog,
    CancellationReason,
    CoverRequest,
    CoverRequestStatus,
    Worker,
)
from backend.app.seed import reset_demo, seed_demo_data
from backend.app.workflow import (
    WorkflowError,
    approve_leave,
    create_portal_link,
    expire_overdue_requests,
    final_confirm_absence,
    mark_cancellation_notified,
    reject_leave,
    report_absence,
    resolve_portal_link,
    respond_to_cover_request,
    revoke_cover_link,
    revoke_portal_link,
)


def _fresh_db() -> Session:
    engine = make_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return make_session_factory(engine)()


def _worker_by_name(db: Session, name: str) -> Worker:
    w = db.scalar(select(Worker).where(Worker.name == name))
    assert w is not None
    return w


@pytest.mark.parametrize(
    "base_today",
    [
        date(2026, 12, 26),
        date(2026, 12, 28),
        date(2026, 12, 31),
        date(2028, 2, 28),
        date(2026, 6, 7),
    ],
)
def test_demo_scenario_end_to_end_on_any_date(base_today: date) -> None:
    db = _fresh_db()
    now = datetime(base_today.year, base_today.month, base_today.day, 10, 0, tzinfo=timezone.utc)
    demo_day = seed_demo_data(db, base_today=base_today, now=now)
    assert demo_day == base_today + timedelta(days=1)

    ravi = _worker_by_name(db, "Ravi")
    kumar = _worker_by_name(db, "Kumar")
    selvi = _worker_by_name(db, "Selvi")
    manoj = _worker_by_name(db, "Manoj")
    sunita = _worker_by_name(db, "Sunita")
    karthik = _worker_by_name(db, "Karthik")

    assert len(db.scalars(select(Worker).where(Worker.language == "hi")).all()) >= 3
    assert manoj.language == "hi" and manoj.has_smartphone is True
    assert sunita.language == "hi" and sunita.has_smartphone is False

    # 1. Ravi requests leave -> status is `requested`, NO calls started yet!
    absence, reqs = report_absence(db, ravi.id, demo_day, "morning", actor=f"worker:{ravi.id}", reason="fever", now=now)
    assert absence.status == AbsenceStatus.REQUESTED.value
    assert reqs == []

    # 2. Supervisor approves leave -> auto-calls Kumar (direct cover)
    absence, call_reqs = approve_leave(db, absence.id, actor="supervisor", now=now + timedelta(minutes=1))
    assert absence.status == AbsenceStatus.CALLING.value
    assert len(call_reqs) == 1 and call_reqs[0].worker_asked_id == kumar.id
    assert call_reqs[0].status == CoverRequestStatus.CALLING.value

    karthik_rej = next(r for r in absence.last_rejection_reasons if r["worker_id"] == karthik.id)
    assert any(reason["code"] == "max_weekly_hours" for reason in karthik_rej["reasons"])
    sunita_rej = next(r for r in absence.last_rejection_reasons if r["worker_id"] == sunita.id)
    assert any(reason["code"] == "insufficient_rest_before" for reason in sunita_rej["reasons"])

    # 3. Kumar says NO -> AUTOMATICALLY calls Selvi (ta) + Manoj (hi) swap, never asks Kumar twice!
    k_out = respond_to_cover_request(db, call_reqs[0].token, "decline", actor="kumar", now=now + timedelta(minutes=2))
    assert k_out.changed is True
    assert k_out.request.status == CoverRequestStatus.DECLINED.value
    assert absence.status == AbsenceStatus.CALLING.value
    assert {r.worker_asked_id for r in k_out.next_call_requests} == {selvi.id, manoj.id}
    assert kumar.id not in {r.worker_asked_id for r in k_out.next_call_requests}

    selvi_req = next(r for r in k_out.next_call_requests if r.worker_asked_id == selvi.id)
    manoj_req = next(r for r in k_out.next_call_requests if r.worker_asked_id == manoj.id)

    # 4. Selvi accepts (duplicate tap does nothing); still waiting for Manoj
    s1 = respond_to_cover_request(db, selvi_req.token, "accept", actor="selvi", now=now + timedelta(minutes=4))
    assert s1.changed is True and absence.status == AbsenceStatus.CALLING.value
    assert respond_to_cover_request(db, selvi_req.token, "accept", actor="selvi", now=now + timedelta(minutes=5)).changed is False

    # 5. Manoj accepts -> absence moves to `accepted` (waits for supervisor Final confirm!)
    m1 = respond_to_cover_request(db, manoj_req.token, "accept", actor="manoj", now=now + timedelta(minutes=6))
    assert m1.changed is True and absence.status == AbsenceStatus.ACCEPTED.value

    # 6. Supervisor taps Final confirm -> hard rules re-checked, roster updated!
    fc = final_confirm_absence(db, absence.id, actor="supervisor", now=now + timedelta(minutes=8))
    assert fc.approved is True and fc.changed is True
    assert absence.status == AbsenceStatus.CONFIRMED.value
    assert final_confirm_absence(db, absence.id, actor="supervisor", now=now + timedelta(minutes=9)).changed is False

    morning_rows = {
        (a.machine_id, a.worker_id)
        for a in db.scalars(select(Assignment).where(Assignment.date == demo_day, Assignment.shift_id == "morning")).all()
    }
    assert ("ring_frame_1", selvi.id) in morning_rows
    assert ("winding_1", manoj.id) in morning_rows
    assert all(wid != ravi.id for _, wid in morning_rows)

    actions = {log.action for log in db.scalars(select(AuditLog)).all()}
    assert {"leave_requested", "leave_approved", "in_app_calls_started", "absence_final_confirmed"}.issubset(actions)


def test_reject_leave_changes_nothing() -> None:
    db = _fresh_db()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)
    demo_day = seed_demo_data(db, base_today=date(2026, 12, 26), now=now)
    ravi = _worker_by_name(db, "Ravi")

    ab, _ = report_absence(db, ravi.id, demo_day, "morning", actor="ravi", now=now)
    reject_leave(db, ab.id, actor="supervisor", now=now + timedelta(minutes=1))
    assert ab.status == AbsenceStatus.REJECTED.value
    assert db.scalars(select(CoverRequest)).all() == []
    assert db.scalar(select(Assignment).where(Assignment.worker_id == ravi.id, Assignment.date == demo_day)) is not None


def test_swap_partner_decline_cancels_accepted_partner_and_marks_uncovered() -> None:
    db = _fresh_db()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)
    demo_day = seed_demo_data(db, base_today=date(2026, 12, 26), now=now)
    ravi = _worker_by_name(db, "Ravi")
    selvi = _worker_by_name(db, "Selvi")
    manoj = _worker_by_name(db, "Manoj")

    ab, _ = report_absence(db, ravi.id, demo_day, "morning", actor="test", now=now)
    _, reqs = approve_leave(db, ab.id, actor="supervisor", now=now)
    k_out = respond_to_cover_request(db, reqs[0].token, "decline", actor="kumar", now=now + timedelta(minutes=1))

    selvi_req = next(r for r in k_out.next_call_requests if r.worker_asked_id == selvi.id)
    manoj_req = next(r for r in k_out.next_call_requests if r.worker_asked_id == manoj.id)

    respond_to_cover_request(db, selvi_req.token, "accept", actor="selvi", now=now + timedelta(minutes=2))
    m_out = respond_to_cover_request(db, manoj_req.token, "decline", actor="manoj", now=now + timedelta(minutes=3))
    assert len(m_out.cancelled_accepted_requests) == 1
    cancelled = m_out.cancelled_accepted_requests[0]
    assert cancelled.status == CoverRequestStatus.CANCELLED.value
    assert cancelled.cancelled_reason == CancellationReason.PARTNER_DECLINED.value
    assert ab.status == AbsenceStatus.UNCOVERED.value

    mark_cancellation_notified(db, cancelled.id, actor="supervisor", now=now + timedelta(minutes=4))
    assert cancelled.cancellation_notified_at is not None


def test_timeout_auto_calls_next_plan_then_uncovered() -> None:
    db = _fresh_db()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)
    demo_day = seed_demo_data(db, base_today=date(2026, 12, 26), now=now)
    ravi = _worker_by_name(db, "Ravi")
    kumar = _worker_by_name(db, "Kumar")
    selvi = _worker_by_name(db, "Selvi")
    manoj = _worker_by_name(db, "Manoj")

    ab, _ = report_absence(db, ravi.id, demo_day, "morning", actor="test", now=now)
    approve_leave(db, ab.id, actor="supervisor", now=now)

    expired, _, next_calls = expire_overdue_requests(db, now=now + timedelta(minutes=31))
    assert len(expired) == 1 and expired[0].worker_asked_id == kumar.id
    assert {r.worker_asked_id for r in next_calls} == {selvi.id, manoj.id}
    assert ab.status == AbsenceStatus.CALLING.value

    expired2, _, next_calls2 = expire_overdue_requests(db, now=now + timedelta(minutes=62))
    assert len(expired2) == 2 and next_calls2 == []
    assert ab.status == AbsenceStatus.UNCOVERED.value


def test_competing_absences_final_confirm_prevents_double_booking() -> None:
    db = _fresh_db()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)
    demo_day = seed_demo_data(db, base_today=date(2026, 12, 26), now=now)
    ravi = _worker_by_name(db, "Ravi")
    selvi = _worker_by_name(db, "Selvi")
    kumar = _worker_by_name(db, "Kumar")

    abs1, _ = report_absence(db, ravi.id, demo_day, "morning", actor="test", now=now)
    abs2, _ = report_absence(db, selvi.id, demo_day, "morning", actor="test", now=now)
    _, r1 = approve_leave(db, abs1.id, actor="supervisor", now=now)
    _, r2 = approve_leave(db, abs2.id, actor="supervisor", now=now)

    assert r1[0].worker_asked_id == kumar.id and r2[0].worker_asked_id == kumar.id
    respond_to_cover_request(db, r1[0].token, "accept", actor="kumar", now=now + timedelta(minutes=1))
    respond_to_cover_request(db, r2[0].token, "accept", actor="kumar", now=now + timedelta(minutes=2))

    # Final confirm #1 succeeds
    assert final_confirm_absence(db, abs1.id, actor="supervisor", now=now + timedelta(minutes=3)).approved is True
    # Final confirm #2 catches overlapping_shift and auto-calls Manoj!
    out2 = final_confirm_absence(db, abs2.id, actor="supervisor", now=now + timedelta(minutes=4))
    assert out2.approved is False
    assert any(e["code"] == "overlapping_shift" for e in out2.errors)
    assert len(out2.next_call_requests) == 1
    assert out2.next_call_requests[0].worker_asked_id == _worker_by_name(db, "Manoj").id


def test_portal_and_cover_links_expire_and_revoke() -> None:
    db = _fresh_db()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)
    demo_day = seed_demo_data(db, base_today=date(2026, 12, 26), now=now)
    ravi = _worker_by_name(db, "Ravi")

    link = create_portal_link(db, ravi.id, actor="supervisor", expires_in_days=7, now=now)
    assert resolve_portal_link(db, link.token, now=now + timedelta(days=6)) is not None
    assert resolve_portal_link(db, link.token, now=now + timedelta(days=8)) is None
    revoke_portal_link(db, link.id, actor="supervisor", now=now + timedelta(hours=1))
    assert resolve_portal_link(db, link.token, now=now + timedelta(hours=2)) is None

    ab, _ = report_absence(db, ravi.id, demo_day, "morning", actor="test", now=now)
    _, reqs = approve_leave(db, ab.id, actor="supervisor", now=now)
    revoke_cover_link(db, reqs[0].id, actor="supervisor", now=now + timedelta(minutes=1))
    with pytest.raises(WorkflowError):
        respond_to_cover_request(db, reqs[0].token, "accept", actor="kumar", now=now + timedelta(minutes=2))


def test_reset_demo_and_device_confirmation_and_locales() -> None:
    db = _fresh_db()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)
    demo_day = seed_demo_data(db, base_today=date(2026, 12, 26), now=now)
    ravi = _worker_by_name(db, "Ravi")
    ab, _ = report_absence(db, ravi.id, demo_day, "morning", actor="test", now=now)
    _, reqs = approve_leave(db, ab.id, actor="supervisor", now=now)
    out = respond_to_cover_request(
        db, reqs[0].token, "accept", actor="supervisor", on_supervisor_device=True, now=now + timedelta(minutes=1)
    )
    assert out.request.confirmed_on_supervisor_device is True
    assert ab.status == AbsenceStatus.ACCEPTED.value

    new_demo_day = reset_demo(db, base_today=date(2026, 12, 27), now=now + timedelta(days=1))
    assert new_demo_day == date(2026, 12, 28)
    assert db.scalars(select(CoverRequest)).all() == []
    assert len(db.scalars(select(Worker)).all()) == 10

    en = load_locale("en")
    for code in ("ta", "hi"):
        loc = load_locale(code)
        assert set(loc.keys()) == set(en.keys())
        for section in en:
            if isinstance(en[section], dict):
                assert set(loc[section].keys()) == set(en[section].keys()), f"Key mismatch in {code}.{section}"
    assert "Ring Frame 1" in translate("en", "rejection_reasons.missing_skill", machine=translate("en", "machines.ring_frame_1"))
    assert "रिंग फ्रेम 1" in translate("hi", "rejection_reasons.missing_skill", machine=translate("hi", "machines.ring_frame_1"))
    assert "ரிங் ஃப்ரேம் 1" in translate("ta", "rejection_reasons.missing_skill", machine=translate("ta", "machines.ring_frame_1"))
