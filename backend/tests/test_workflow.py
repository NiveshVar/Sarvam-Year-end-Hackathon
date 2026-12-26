"""End-to-end workflow tests for the updated approval-first, auto-confirm, no-auto-replan lifecycle."""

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
    approve_proposed_plan,
    create_portal_link,
    expire_overdue_requests,
    grant_leave_without_cover,
    mark_cancellation_notified,
    plan_next_for_absence,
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

    hindi_workers = db.scalars(select(Worker).where(Worker.language == "hi")).all()
    assert len(hindi_workers) >= 3
    assert manoj.language == "hi" and manoj.has_smartphone is True
    assert sunita.language == "hi" and sunita.has_smartphone is False

    # 1. Ravi reports absent -> plan proposed (awaiting_plan_approval, NOT contactable yet!)
    absence, reqs = report_absence(db, ravi.id, demo_day, "morning", actor=f"worker:{ravi.id}", reason="fever", now=now)
    assert absence.status == AbsenceStatus.AWAITING_PLAN_APPROVAL.value
    assert len(reqs) == 1 and reqs[0].worker_asked_id == kumar.id
    assert reqs[0].status == CoverRequestStatus.PROPOSED.value

    karthik_rej = next(r for r in absence.last_rejection_reasons if r["worker_id"] == karthik.id)
    assert any(reason["code"] == "max_weekly_hours" for reason in karthik_rej["reasons"])
    sunita_rej = next(r for r in absence.last_rejection_reasons if r["worker_id"] == sunita.id)
    assert any(reason["code"] == "insufficient_rest_before" for reason in sunita_rej["reasons"])

    # Reply before supervisor approves plan is BLOCKED
    with pytest.raises(WorkflowError, match="plan_not_approved"):
        respond_to_cover_request(db, reqs[0].token, "accept", actor="kumar", now=now)

    # 2. Supervisor approves plan -> asking
    app_out = approve_proposed_plan(db, absence.id, actor="supervisor", now=now + timedelta(minutes=1))
    assert app_out.approved is True
    assert absence.status == AbsenceStatus.ASKING.value
    assert reqs[0].status == CoverRequestStatus.PENDING.value

    # 3. Kumar declines -> needs_decision (NO auto-replan!)
    k_out = respond_to_cover_request(db, reqs[0].token, "decline", actor="kumar", now=now + timedelta(minutes=2))
    assert k_out.changed is True
    assert k_out.request.status == CoverRequestStatus.DECLINED.value
    assert absence.status == AbsenceStatus.NEEDS_DECISION.value

    # 4. Supervisor clicks "Find another worker" -> proposes Selvi (ta) + Manoj (hi) swap
    swap_reqs, _ = plan_next_for_absence(db, absence.id, actor="supervisor", now=now + timedelta(minutes=3))
    assert absence.status == AbsenceStatus.AWAITING_PLAN_APPROVAL.value
    assert {r.worker_asked_id for r in swap_reqs} == {selvi.id, manoj.id}
    assert kumar.id not in {r.worker_asked_id for r in swap_reqs}

    # Approve swap plan
    assert approve_proposed_plan(db, absence.id, actor="supervisor", now=now + timedelta(minutes=4)).approved is True
    selvi_req = next(r for r in swap_reqs if r.worker_asked_id == selvi.id)
    manoj_req = next(r for r in swap_reqs if r.worker_asked_id == manoj.id)

    # 5. Selvi accepts (duplicate tap is a no-op)
    s1 = respond_to_cover_request(db, selvi_req.token, "accept", actor="selvi", now=now + timedelta(minutes=5))
    assert s1.changed is True and s1.auto_confirmed is False
    assert absence.status == AbsenceStatus.ASKING.value
    assert respond_to_cover_request(db, selvi_req.token, "accept", actor="selvi", now=now + timedelta(minutes=6)).changed is False

    # 6. Manoj accepts -> hard rules re-checked & AUTO-CONFIRMED (NO second approval!)
    m1 = respond_to_cover_request(db, manoj_req.token, "accept", actor="manoj", now=now + timedelta(minutes=8))
    assert m1.changed is True and m1.auto_confirmed is True
    assert absence.status == AbsenceStatus.CONFIRMED.value

    morning_rows = {
        (a.machine_id, a.worker_id)
        for a in db.scalars(select(Assignment).where(Assignment.date == demo_day, Assignment.shift_id == "morning")).all()
    }
    assert ("ring_frame_1", selvi.id) in morning_rows
    assert ("winding_1", manoj.id) in morning_rows
    assert all(wid != ravi.id for _, wid in morning_rows)

    actions = {log.action for log in db.scalars(select(AuditLog)).all()}
    assert {"cover_plan_approved_for_outreach", "cover_request_declined", "absence_auto_confirmed"}.issubset(actions)


def test_swap_partner_decline_cancels_accepted_partner_and_needs_decision() -> None:
    db = _fresh_db()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)
    demo_day = seed_demo_data(db, base_today=date(2026, 12, 26), now=now)

    ravi = _worker_by_name(db, "Ravi")
    selvi = _worker_by_name(db, "Selvi")
    manoj = _worker_by_name(db, "Manoj")

    absence, reqs = report_absence(db, ravi.id, demo_day, "morning", actor="test", now=now)
    approve_proposed_plan(db, absence.id, actor="supervisor", now=now)
    respond_to_cover_request(db, reqs[0].token, "decline", actor="kumar", now=now + timedelta(minutes=1))

    swap_reqs, _ = plan_next_for_absence(db, absence.id, actor="supervisor", now=now + timedelta(minutes=2))
    approve_proposed_plan(db, absence.id, actor="supervisor", now=now + timedelta(minutes=2))
    selvi_req = next(r for r in swap_reqs if r.worker_asked_id == selvi.id)
    manoj_req = next(r for r in swap_reqs if r.worker_asked_id == manoj.id)

    respond_to_cover_request(db, selvi_req.token, "accept", actor="selvi", now=now + timedelta(minutes=3))
    m_out = respond_to_cover_request(db, manoj_req.token, "decline", actor="manoj", now=now + timedelta(minutes=4))
    assert len(m_out.cancelled_accepted_requests) == 1
    cancelled = m_out.cancelled_accepted_requests[0]
    assert cancelled.status == CoverRequestStatus.CANCELLED.value
    assert cancelled.cancelled_reason == CancellationReason.PARTNER_DECLINED.value
    assert cancelled.cancellation_notified_at is None
    assert absence.status == AbsenceStatus.NEEDS_DECISION.value

    mark_cancellation_notified(db, cancelled.id, actor="supervisor", now=now + timedelta(minutes=5))
    assert cancelled.cancellation_notified_at is not None

    # Supervisor grants leave without cover
    grant_leave_without_cover(db, absence.id, actor="supervisor", now=now + timedelta(minutes=6))
    assert absence.status == AbsenceStatus.GRANTED_WITHOUT_COVER.value


def test_timeout_moves_to_needs_decision_without_auto_replan() -> None:
    db = _fresh_db()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)
    demo_day = seed_demo_data(db, base_today=date(2026, 12, 26), now=now)
    ravi = _worker_by_name(db, "Ravi")

    absence, reqs = report_absence(db, ravi.id, demo_day, "morning", actor="test", now=now)
    approve_proposed_plan(db, absence.id, actor="supervisor", now=now)

    expired, cancelled_acc = expire_overdue_requests(db, now=now + timedelta(minutes=31))
    assert len(expired) == 1 and cancelled_acc == []
    assert absence.status == AbsenceStatus.NEEDS_DECISION.value
    # Confirm no new CoverRequest was auto-created
    assert len(db.scalars(select(CoverRequest).where(CoverRequest.absence_id == absence.id)).all()) == 1


def test_two_competing_absences_auto_confirm_prevents_double_booking() -> None:
    db = _fresh_db()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)
    demo_day = seed_demo_data(db, base_today=date(2026, 12, 26), now=now)

    ravi = _worker_by_name(db, "Ravi")
    selvi = _worker_by_name(db, "Selvi")
    kumar = _worker_by_name(db, "Kumar")

    abs1, reqs1 = report_absence(db, ravi.id, demo_day, "morning", actor="test", now=now)
    abs2, reqs2 = report_absence(db, selvi.id, demo_day, "morning", actor="test", now=now)
    approve_proposed_plan(db, abs1.id, actor="supervisor", now=now)
    approve_proposed_plan(db, abs2.id, actor="supervisor", now=now)

    assert reqs1[0].worker_asked_id == kumar.id
    assert reqs2[0].worker_asked_id == kumar.id

    # Kumar accepts #1 -> AUTO-CONFIRMED!
    o1 = respond_to_cover_request(db, reqs1[0].token, "accept", actor="kumar", now=now + timedelta(minutes=1))
    assert o1.auto_confirmed is True and abs1.status == AbsenceStatus.CONFIRMED.value

    # Kumar accepts #2 -> hard-rule re-check catches overlapping_shift, rejects auto-confirm, sets needs_decision!
    o2 = respond_to_cover_request(db, reqs2[0].token, "accept", actor="kumar", now=now + timedelta(minutes=2))
    assert o2.auto_confirmed is False
    assert any(e["code"] == "overlapping_shift" for e in o2.hard_rule_errors)
    assert abs2.status == AbsenceStatus.NEEDS_DECISION.value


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

    ab, reqs = report_absence(db, ravi.id, demo_day, "morning", actor="test", now=now)
    approve_proposed_plan(db, ab.id, actor="supervisor", now=now)
    revoke_cover_link(db, reqs[0].id, actor="supervisor", now=now + timedelta(minutes=1))
    with pytest.raises(WorkflowError):
        respond_to_cover_request(db, reqs[0].token, "accept", actor="kumar", now=now + timedelta(minutes=2))


def test_reset_demo_and_device_confirmation_and_locales() -> None:
    db = _fresh_db()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)
    demo_day = seed_demo_data(db, base_today=date(2026, 12, 26), now=now)
    ravi = _worker_by_name(db, "Ravi")
    ab, reqs = report_absence(db, ravi.id, demo_day, "morning", actor="test", now=now)
    approve_proposed_plan(db, ab.id, actor="supervisor", now=now)
    out = respond_to_cover_request(
        db, reqs[0].token, "accept", actor="supervisor", on_supervisor_device=True, now=now + timedelta(minutes=1)
    )
    assert out.request.confirmed_on_supervisor_device is True
    assert out.auto_confirmed is True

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
