"""Demo seed data using relative Asia/Kolkata dates and synthetic names/phones."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import delete
from sqlalchemy.orm import Session

from backend.app.auth import hash_pin
from backend.app.config import get_config, today_ist, utcnow_naive
from backend.app.models import (
    Absence,
    Assignment,
    AuditLog,
    CoverRequest,
    Machine,
    PinAttempt,
    Settings,
    Shift,
    Worker,
    WorkerPortalLink,
    worker_skills,
)
from backend.app.workflow import create_portal_link, write_audit


def demo_date_for(base_today: date | None = None) -> date:
    """Demo absence date is always tomorrow in Asia/Kolkata."""
    return (base_today or today_ist()) + timedelta(days=1)


def seed_demo_data(
    db: Session,
    base_today: date | None = None,
    now: datetime | None = None,
    actor: str = "system:seed",
) -> date:
    """Populate a clean demo database relative to base_today (default: today IST).

    Returns the demo absence date (tomorrow's morning shift).
    """
    ref_today = base_today or today_ist()
    demo_day = demo_date_for(ref_today)
    ref_now = now or utcnow_naive()

    # Configurable demo limits (not legal advice)
    db.add(
        Settings(
            id=1,
            min_rest_hours=12.0,
            max_weekly_hours=48.0,
            reply_timeout_minutes=30,
            portal_link_expiry_days=7,
            supervisor_language="en",
        )
    )

    # 4 machines (language-neutral IDs)
    machines_data = [
        ("carding_1", "Carding 1", 1, 1),
        ("ring_frame_1", "Ring Frame 1", 1, 2),
        ("winding_1", "Winding 1", 1, 3),
        ("loom_1", "Loom 1", 1, 4),
    ]
    machines: dict[str, Machine] = {}
    for mid, name, req, order in machines_data:
        m = Machine(id=mid, name=name, staff_required=req, sort_order=order)
        db.add(m)
        machines[mid] = m

    # 3 shifts (night crosses midnight: 22:00 -> 06:00)
    shifts_data = [
        ("morning", "Morning", "06:00", "14:00", 1),
        ("afternoon", "Afternoon", "14:00", "22:00", 2),
        ("night", "Night", "22:00", "06:00", 3),
    ]
    for sid, name, start, end, order in shifts_data:
        db.add(Shift(id=sid, name=name, start_time=start, end_time=end, sort_order=order))

    db.flush()

    # 10 synthetic workers (4 Hindi-speaking: Manoj, Priya, Amit, Sunita)
    # Sunita has has_smartphone=False (non-smartphone worker).
    # Manoj (Hindi, smartphone=True) fills Selvi's winding_1 slot in the demo swap.
    workers_spec = [
        ("Ravi", "+91 90000 00001", "ta", True, ["ring_frame_1", "carding_1"]),
        ("Selvi", "+91 90000 00002", "ta", True, ["winding_1", "ring_frame_1"]),
        ("Suresh", "+91 90000 00003", "ta", True, ["carding_1"]),
        ("Arjun", "+91 90000 00004", "en", True, ["loom_1"]),
        ("Kumar", "+91 90000 00005", "ta", True, ["ring_frame_1", "winding_1"]),
        ("Manoj", "+91 90000 00006", "hi", True, ["winding_1"]),
        ("Priya", "+91 90000 00007", "hi", True, ["ring_frame_1", "winding_1"]),
        ("Amit", "+91 90000 00008", "hi", True, ["winding_1", "loom_1"]),
        ("Sunita", "+91 90000 00009", "hi", False, ["carding_1", "ring_frame_1"]),
        ("Karthik", "+91 90000 00010", "en", True, ["ring_frame_1", "loom_1"]),
    ]
    worker_pin_hash = hash_pin(get_config().demo_worker_pin)
    workers: dict[str, Worker] = {}
    for name, phone, lang, has_phone, skill_ids in workers_spec:
        w = Worker(
            name=name,
            phone=phone,
            language=lang,
            has_smartphone=has_phone,
            active=True,
            pin_hash=worker_pin_hash,
            skills=[machines[sid] for sid in skill_ids],
        )
        db.add(w)
        workers[name] = w

    db.flush()

    def add_shift(day_offset_from_demo: int, shift_id: str, machine_id: str, worker_name: str) -> None:
        db.add(
            Assignment(
                date=demo_day + timedelta(days=day_offset_from_demo),
                shift_id=shift_id,
                machine_id=machine_id,
                worker_id=workers[worker_name].id,
            )
        )

    # Prior shifts for balanced rolling 7-day history (D-5, D-4, D-3 = 24h each)
    for d_off in (-5, -4, -3):
        add_shift(d_off, "morning", "ring_frame_1", "Ravi")
        add_shift(d_off, "morning", "winding_1", "Selvi")
        add_shift(d_off, "morning", "carding_1", "Suresh")
        add_shift(d_off, "morning", "loom_1", "Arjun")
        add_shift(d_off, "afternoon", "carding_1", "Kumar")
        add_shift(d_off, "afternoon", "winding_1", "Manoj")
        add_shift(d_off, "afternoon", "ring_frame_1", "Priya")
        add_shift(d_off, "afternoon", "loom_1", "Amit")
        add_shift(d_off, "night", "carding_1", "Sunita")

    # Karthik: 6 consecutive morning shifts D-6..D-1 => 48h in rolling 7-day window [D-6, D]
    # Rest between D-1 morning (ends 14:00) and D morning (starts 06:00) is 16h (>= 12h),
    # so Karthik is rejected strictly for exceeding max weekly hours (56h > 48h).
    for d_off in (-6, -5, -4, -3, -2, -1):
        add_shift(d_off, "morning", "loom_1", "Karthik")

    # Sunita: D-1 night shift (22:00 -> D 06:00) => 0h rest before D morning
    add_shift(-1, "night", "carding_1", "Sunita")

    # Demo day (D = tomorrow): morning shift fully staffed
    add_shift(0, "morning", "ring_frame_1", "Ravi")
    add_shift(0, "morning", "winding_1", "Selvi")
    add_shift(0, "morning", "carding_1", "Suresh")
    add_shift(0, "morning", "loom_1", "Arjun")

    # Demo day (D = tomorrow): afternoon shift (Priya & Amit have 0h rest after D morning)
    add_shift(0, "afternoon", "ring_frame_1", "Priya")
    add_shift(0, "afternoon", "winding_1", "Amit")

    db.flush()

    # Issue initial expiring, revocable portal links for each worker
    for w in workers.values():
        create_portal_link(db, w.id, actor=actor, now=ref_now)

    write_audit(
        db,
        actor=actor,
        action="demo_seeded",
        before=None,
        after={"demo_date": demo_day.isoformat(), "worker_count": len(workers), "machine_count": len(machines)},
        now=ref_now,
    )
    db.flush()
    return demo_day


def reset_demo(
    db: Session,
    base_today: date | None = None,
    now: datetime | None = None,
    actor: str = "supervisor",
) -> date:
    """Wipe all domain tables and re-seed the demo roster relative to today."""
    db.execute(delete(CoverRequest))
    db.execute(delete(Absence))
    db.execute(delete(Assignment))
    db.execute(delete(WorkerPortalLink))
    db.execute(delete(worker_skills))
    db.execute(delete(Worker))
    db.execute(delete(Machine))
    db.execute(delete(Shift))
    db.execute(delete(PinAttempt))
    db.execute(delete(AuditLog))
    db.execute(delete(Settings))
    db.flush()
    return seed_demo_data(db, base_today=base_today, now=now, actor=actor)
