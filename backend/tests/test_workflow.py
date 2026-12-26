"""End-to-end workflow tests: demo scenario, dates, swap cancellations, timeouts, links, competition."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db import Base, make_engine, make_session_factory
from backend.app.models import (
    AbsenceStatus,
    Assignment,
    AuditLog,
    CancellationReason,
    CoverRequest,
    CoverRequestStatus,
    Worker,
)
from backend.app.i18n import load_locale, translate
from backend.app.seed import reset_demo, seed_demo_data
from backend.app.workflow import (
    WorkflowError,
    approve_absence_plan,
    create_portal_link,
    expire_overdue_requests,
    mark_cancellation_notified,
    report_absence,
    resolve_portal_link,
    respond_to_cover_request,
    revoke_cover_link,
    revoke_portal_link,
)


def _fresh_db() -> Session:
    engine = make_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    return factory()


def _worker_by_name(db: Session, name: str) -> Worker:
    w = db.scalar(select(Worker).where(Worker.name == name))
    assert w is not None
    return w


@pytest.mark.parametrize(
    "base_today",
    [
        date(2026, 12, 26),  # Saturday
        date(2026, 12, 28),  # Monday
        date(2026, 12, 31),  # Year boundary (demo = 2027-01-01)
        date(2028, 2, 28),   # Leap year Feb 28 -> Feb 29
        date(2026, 6, 7),    # Sunday
    ],
)
def test_demo_scenario_end_to_end_on_any_date(base_today: date) -> None:
    """Ravi absent tomorrow morning -> Kumar is ONLY direct replacement and declines ->
    app proposes swap Selvi (ta, winding_1 -> ring_frame_1) + Manoj (hi, free -> winding_1) ->
    both accept -> supervisor approves -> roster updated atomically.
    """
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

    # Verify seed language / smartphone requirements
    hindi_workers = db.scalars(select(Worker).where(Worker.language == "hi")).all()
    assert len(hindi_workers) >= 3
    assert manoj.language == "hi" and manoj.has_smartphone is True
    assert sunita.language == "hi" and sunita.has_smartphone is False

    # 1. Ravi reports absent for tomorrow's morning shift
    absence, reqs = report_absence(
        db,
        worker_id=ravi.id,
        absence_date=demo_day,
        shift_id="morning",
        actor=f"worker:{ravi.id}",
        reason="fever",
        now=now,
    )
    assert absence.status == AbsenceStatus.ASKING.value
    assert len(reqs) == 1
    assert reqs[0].worker_asked_id == kumar.id  # Kumar is the ONLY free direct cover

    # Verify Karthik was rejected strictly for max_weekly_hours
    karthik_rej = next(r for r in absence.last_rejection_reasons if r["worker_id"] == karthik.id)
    assert any(reason["code"] == "max_weekly_hours" for reason in karthik_rej["reasons"])

    # Verify Sunita was rejected for insufficient_rest_before (from D-1 night shift)
    sunita_rej = next(r for r in absence.last_rejection_reasons if r["worker_id"] == sunita.id)
    assert any(reason["code"] == "insufficient_rest_before" for reason in sunita_rej["reasons"])

    # 2. Kumar declines -> replan proposes Selvi + Manoj swap
    kumar_outcome = respond_to_cover_request(
        db, reqs[0].token, "decline", actor=f"worker:{kumar.id}", now=now + timedelta(minutes=2)
    )
    assert kumar_outcome.changed is True
    assert kumar_outcome.request.status == CoverRequestStatus.DECLINED.value
    assert len(kumar_outcome.replanned_requests) == 2

    asked_ids = {r.worker_asked_id for r in kumar_outcome.replanned_requests}
    assert asked_ids == {selvi.id, manoj.id}
    assert kumar.id not in asked_ids

    # 3. Selvi accepts (and duplicate tap does nothing!)
    selvi_req = next(r for r in kumar_outcome.replanned_requests if r.worker_asked_id == selvi.id)
    manoj_req = next(r for r in kumar_outcome.replanned_requests if r.worker_asked_id == manoj.id)

    s1 = respond_to_cover_request(
        db, selvi_req.token, "accept", actor=f"worker:{selvi.id}", now=now + timedelta(minutes=5)
    )
    assert s1.changed is True
    assert absence.status == AbsenceStatus.ASKING.value  # Still waiting for Manoj

    s_dup = respond_to_cover_request(
        db, selvi_req.token, "accept", actor=f"worker:{selvi.id}", now=now + timedelta(minutes=6)
    )
    assert s_dup.changed is False

    # 4. Manoj accepts -> absence becomes awaiting_approval
    m1 = respond_to_cover_request(
        db, manoj_req.token, "accept", actor=f"worker:{manoj.id}", now=now + timedelta(minutes=8)
    )
    assert m1.changed is True
    assert absence.status == AbsenceStatus.AWAITING_APPROVAL.value

    # 5. Supervisor approves -> hard rules re-checked, assignments updated
    approval = approve_absence_plan(db, absence.id, actor="supervisor", now=now + timedelta(minutes=10))
    assert approval.approved is True
    assert approval.changed is True
    assert absence.status == AbsenceStatus.CONFIRMED.value

    # Duplicate approval is a safe no-op
    dup_approval = approve_absence_plan(db, absence.id, actor="supervisor", now=now + timedelta(minutes=11))
    assert dup_approval.approved is True
    assert dup_approval.changed is False

    morning_rows = {
        (a.machine_id, a.worker_id)
        for a in db.scalars(
            select(Assignment).where(Assignment.date == demo_day, Assignment.shift_id == "morning")
        ).all()
    }
    assert ("ring_frame_1", selvi.id) in morning_rows
    assert ("winding_1", manoj.id) in morning_rows
    assert all(wid != ravi.id for _, wid in morning_rows)

    actions = {log.action for log in db.scalars(select(AuditLog)).all()}
    assert {"absence_reported", "cover_request_declined", "absence_plan_approved"}.issubset(actions)


def test_swap_partner_decline_cancels_accepted_partner_and_flags_notification() -> None:
    db = _fresh_db()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)
    demo_day = seed_demo_data(db, base_today=date(2026, 12, 26), now=now)

    ravi = _worker_by_name(db, "Ravi")
    kumar = _worker_by_name(db, "Kumar")
    selvi = _worker_by_name(db, "Selvi")
    manoj = _worker_by_name(db, "Manoj")

    absence, reqs = report_absence(db, ravi.id, demo_day, "morning", actor="test", now=now)
    k_out = respond_to_cover_request(db, reqs[0].token, "decline", actor="kumar", now=now + timedelta(minutes=1))

    selvi_req = next(r for r in k_out.replanned_requests if r.worker_asked_id == selvi.id)
    manoj_req = next(r for r in k_out.replanned_requests if r.worker_asked_id == manoj.id)

    # Selvi accepts FIRST
    respond_to_cover_request(db, selvi_req.token, "accept", actor="selvi", now=now + timedelta(minutes=2))
    assert selvi_req.status == CoverRequestStatus.ACCEPTED.value

    # Then Manoj declines!
    m_out = respond_to_cover_request(db, manoj_req.token, "decline", actor="manoj", now=now + timedelta(minutes=3))
    assert len(m_out.cancelled_accepted_requests) == 1
    cancelled = m_out.cancelled_accepted_requests[0]
    assert cancelled.id == selvi_req.id
    assert cancelled.status == CoverRequestStatus.CANCELLED.value
    assert cancelled.cancelled_reason == CancellationReason.PARTNER_DECLINED.value
    assert cancelled.cancellation_notified_at is None
    assert absence.status == AbsenceStatus.UNFILLED.value

    # Supervisor marks notification sent
    mark_cancellation_notified(db, cancelled.id, actor="supervisor", now=now + timedelta(minutes=4))
    assert cancelled.cancellation_notified_at is not None


def test_timeout_triggers_replan_and_notifies_accepted_swap_partner() -> None:
    db = _fresh_db()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)
    demo_day = seed_demo_data(db, base_today=date(2026, 12, 26), now=now)

    ravi = _worker_by_name(db, "Ravi")
    kumar = _worker_by_name(db, "Kumar")
    selvi = _worker_by_name(db, "Selvi")
    manoj = _worker_by_name(db, "Manoj")

    absence, reqs = report_absence(db, ravi.id, demo_day, "morning", actor="test", now=now)
    assert reqs[0].worker_asked_id == kumar.id

    # Kumar ignores for 31 minutes (> 30m timeout) -> expires & replans to Selvi+Manoj swap!
    expired, cancelled_acc, replanned = expire_overdue_requests(db, now=now + timedelta(minutes=31))
    assert len(expired) == 1
    assert expired[0].worker_asked_id == kumar.id
    assert cancelled_acc == []
    assert {r.worker_asked_id for r in replanned} == {selvi.id, manoj.id}

    # Selvi accepts, Manoj times out -> Selvi's accepted request is cancelled with PARTNER_EXPIRED!
    selvi_req = next(r for r in replanned if r.worker_asked_id == selvi.id)
    respond_to_cover_request(db, selvi_req.token, "accept", actor="selvi", now=now + timedelta(minutes=35))

    expired2, cancelled_acc2, _replanned2 = expire_overdue_requests(db, now=now + timedelta(minutes=62))
    assert len(expired2) == 1
    assert expired2[0].worker_asked_id == manoj.id
    assert len(cancelled_acc2) == 1
    assert cancelled_acc2[0].id == selvi_req.id
    assert cancelled_acc2[0].cancelled_reason == CancellationReason.PARTNER_EXPIRED.value
    assert absence.status == AbsenceStatus.UNFILLED.value


def test_two_competing_absences_recheck_prevents_double_booking() -> None:
    db = _fresh_db()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)
    demo_day = seed_demo_data(db, base_today=date(2026, 12, 26), now=now)

    ravi = _worker_by_name(db, "Ravi")
    selvi = _worker_by_name(db, "Selvi")
    kumar = _worker_by_name(db, "Kumar")

    # Both Ravi (ring_frame_1) and Selvi (winding_1) report absent; Kumar is skilled on BOTH!
    abs1, reqs1 = report_absence(db, ravi.id, demo_day, "morning", actor="test", now=now)
    abs2, reqs2 = report_absence(db, selvi.id, demo_day, "morning", actor="test", now=now)

    assert reqs1[0].worker_asked_id == kumar.id
    assert reqs2[0].worker_asked_id == kumar.id

    # Kumar accepts both before supervisor approves either
    respond_to_cover_request(db, reqs1[0].token, "accept", actor="kumar", now=now + timedelta(minutes=1))
    respond_to_cover_request(db, reqs2[0].token, "accept", actor="kumar", now=now + timedelta(minutes=2))
    assert abs1.status == AbsenceStatus.AWAITING_APPROVAL.value
    assert abs2.status == AbsenceStatus.AWAITING_APPROVAL.value

    # Approving #1 succeeds
    out1 = approve_absence_plan(db, abs1.id, actor="supervisor", now=now + timedelta(minutes=3))
    assert out1.approved is True
    assert abs1.status == AbsenceStatus.CONFIRMED.value

    # Approving #2 fails hard-rule re-check (overlapping_shift for Kumar), cancels Kumar's stale accepted
    # request, and automatically replans to Manoj!
    out2 = approve_absence_plan(db, abs2.id, actor="supervisor", now=now + timedelta(minutes=4))
    assert out2.approved is False
    assert any(e["code"] == "overlapping_shift" for e in out2.errors)
    assert len(out2.cancelled_accepted_requests) == 1
    assert out2.cancelled_accepted_requests[0].cancelled_reason == CancellationReason.SUPERSEDED.value
    assert len(out2.replanned_requests) == 1
    assert out2.replanned_requests[0].worker_asked_id == _worker_by_name(db, "Manoj").id


def test_portal_and_cover_links_expire_and_revoke() -> None:
    db = _fresh_db()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)
    demo_day = seed_demo_data(db, base_today=date(2026, 12, 26), now=now)
    ravi = _worker_by_name(db, "Ravi")

    # Portal link valid now, expired after 8 days
    link = create_portal_link(db, ravi.id, actor="supervisor", expires_in_days=7, now=now)
    assert resolve_portal_link(db, link.token, now=now + timedelta(days=6)) is not None
    assert resolve_portal_link(db, link.token, now=now + timedelta(days=8)) is None

    # Revoking immediately invalidates even before expiry
    revoke_portal_link(db, link.id, actor="supervisor", now=now + timedelta(hours=1))
    assert resolve_portal_link(db, link.token, now=now + timedelta(hours=2)) is None

    # Cover request link revocation blocks accept/decline
    _abs, reqs = report_absence(db, ravi.id, demo_day, "morning", actor="test", now=now)
    revoke_cover_link(db, reqs[0].id, actor="supervisor", now=now + timedelta(minutes=1))
    with pytest.raises(WorkflowError):
        respond_to_cover_request(db, reqs[0].token, "accept", actor="kumar", now=now + timedelta(minutes=2))


def test_reset_demo_and_device_confirmation_and_locales() -> None:
    db = _fresh_db()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)
    demo_day = seed_demo_data(db, base_today=date(2026, 12, 26), now=now)
    ravi = _worker_by_name(db, "Ravi")
    _abs, reqs = report_absence(db, ravi.id, demo_day, "morning", actor="test", now=now)
    out = respond_to_cover_request(
        db, reqs[0].token, "accept", actor="supervisor", on_supervisor_device=True, now=now + timedelta(minutes=1)
    )
    assert out.request.confirmed_on_supervisor_device is True

    # Reset demo wipes absences/requests and restores clean seed state
    new_demo_day = reset_demo(db, base_today=date(2026, 12, 27), now=now + timedelta(days=1))
    assert new_demo_day == date(2026, 12, 28)
    assert db.scalars(select(CoverRequest)).all() == []
    assert len(db.scalars(select(Worker)).all()) == 10

    # All 3 locale files share the exact same key tree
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
