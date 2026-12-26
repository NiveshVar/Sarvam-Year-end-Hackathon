"""Unit tests for the pure deterministic scheduler (no DB, no LLM)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from backend.app.scheduler import (
    AssignmentSnap,
    LimitsSnap,
    MachineSnap,
    Move,
    ShiftSnap,
    WorkerSnap,
    find_cover_plan,
    max_rolling_7day_hours,
    verify_plan_hard_rules,
)


def _base_shifts() -> dict[str, ShiftSnap]:
    return {
        "morning": ShiftSnap("morning", "06:00", "14:00"),
        "afternoon": ShiftSnap("afternoon", "14:00", "22:00"),
        "night": ShiftSnap("night", "22:00", "06:00"),
    }


def _base_machines() -> dict[str, MachineSnap]:
    return {
        "m1": MachineSnap("m1", 1),
        "m2": MachineSnap("m2", 1),
    }


def _limits(min_rest: float = 12.0, max_weekly: float = 48.0) -> LimitsSnap:
    return LimitsSnap(min_rest_hours=min_rest, max_weekly_hours=max_weekly)


def _reasons_for(result, worker_id: int) -> set[str]:
    for r in result.rejections:
        if r.worker_id == worker_id:
            return {reason.code for reason in r.reasons}
    return set()


def test_hard_rule_inactive_and_missing_skill() -> None:
    d = date(2026, 6, 10)
    workers = {
        1: WorkerSnap(1, "Absent", "ta", frozenset({"m1"}), active=True),
        2: WorkerSnap(2, "Inactive", "ta", frozenset({"m1"}), active=False),
        3: WorkerSnap(3, "Unskilled", "hi", frozenset({"m2"}), active=True),
    }
    assignments = [AssignmentSnap(d, "morning", "m1", 1)]
    res = find_cover_plan(
        d, "morning", "m1", 1, workers, _base_machines(), _base_shifts(), assignments, _limits(), {1}
    )
    assert res.best_plan is None
    assert "inactive" in _reasons_for(res, 2)
    assert "missing_skill" in _reasons_for(res, 3)


def test_hard_rule_already_absent_and_declined() -> None:
    d = date(2026, 6, 10)
    workers = {
        1: WorkerSnap(1, "Absent1", "ta", frozenset({"m1"}), active=True),
        2: WorkerSnap(2, "Absent2", "hi", frozenset({"m1"}), active=True),
        3: WorkerSnap(3, "Decliner", "en", frozenset({"m1"}), active=True),
    }
    assignments = [AssignmentSnap(d, "morning", "m1", 1)]
    res = find_cover_plan(
        d,
        "morning",
        "m1",
        1,
        workers,
        _base_machines(),
        _base_shifts(),
        assignments,
        _limits(),
        absent_on_shift_worker_ids={1, 2},
        excluded_declined_ids={3},
    )
    assert res.best_plan is None
    assert "absent" in _reasons_for(res, 2)
    assert "already_declined" in _reasons_for(res, 3)


def test_night_shift_crossing_midnight_overlap_and_rest() -> None:
    d = date(2026, 6, 10)
    shifts = _base_shifts()
    # Add a shift that starts at 23:00 and ends at 07:00 to test true overlap with night (22:00-06:00)
    shifts["late_night"] = ShiftSnap("late_night", "23:00", "07:00")
    workers = {
        1: WorkerSnap(1, "Absent", "ta", frozenset({"m1"}), active=True),
        2: WorkerSnap(2, "PrevNight", "hi", frozenset({"m1"}), active=True),
        3: WorkerSnap(3, "Overlapping", "en", frozenset({"m1"}), active=True),
        4: WorkerSnap(4, "NextNight", "ta", frozenset({"m1"}), active=True),
    }
    assignments = [
        AssignmentSnap(d, "morning", "m1", 1),
        # Ends d 06:00 -> 0h rest before d morning (06:00-14:00)
        AssignmentSnap(d - timedelta(days=1), "night", "m2", 2),
        # Starts d-1 23:00, ends d 07:00 -> overlaps d morning 06:00-07:00!
        AssignmentSnap(d - timedelta(days=1), "late_night", "m2", 3),
        # Starts d 22:00 -> only 8h rest after d morning (14:00-22:00), needs 12h
        AssignmentSnap(d, "night", "m2", 4),
    ]
    res = find_cover_plan(
        d, "morning", "m1", 1, workers, _base_machines(), shifts, assignments, _limits(12.0, 48.0), {1}
    )
    assert res.best_plan is None
    assert "insufficient_rest_before" in _reasons_for(res, 2)
    assert "overlapping_shift" in _reasons_for(res, 3)
    assert "insufficient_rest_after" in _reasons_for(res, 4)


def test_rolling_7day_window_crosses_monday_boundary() -> None:
    """Worker works Fri, Sat, Sun, Mon, Tue, Wed (48h). Adding Thu must fail even though
    a naive Monday-to-Sunday calendar week would only show 32h.
    """
    thursday = date(2026, 6, 11)  # Thursday
    shifts = _base_shifts()
    workers = {
        1: WorkerSnap(1, "Absent", "ta", frozenset({"m1"}), active=True),
        2: WorkerSnap(2, "RollingMax", "en", frozenset({"m1"}), active=True),
    }
    assignments = [AssignmentSnap(thursday, "morning", "m1", 1)]
    for days_back in range(1, 7):  # Fri..Wed = 6 shifts = 48h
        assignments.append(AssignmentSnap(thursday - timedelta(days=days_back), "morning", "m2", 2))

    # Sanity check: max rolling 7-day hours WITH extra 8h on Thursday = 56h
    assert max_rolling_7day_hours(2, thursday, assignments, shifts, extra_hours_on_target=8.0) == 56.0

    res = find_cover_plan(
        thursday, "morning", "m1", 1, workers, _base_machines(), shifts, assignments, _limits(12.0, 48.0), {1}
    )
    assert res.best_plan is None
    assert "max_weekly_hours" in _reasons_for(res, 2)


def test_rolling_7day_window_checks_future_window_containing_shift() -> None:
    """A candidate shift on day D can push a window starting on D ([D, D+6]) over max_weekly_hours."""
    d = date(2026, 6, 10)
    shifts = _base_shifts()
    workers = {
        1: WorkerSnap(1, "Absent", "ta", frozenset({"m1"}), active=True),
        2: WorkerSnap(2, "FutureHeavy", "hi", frozenset({"m1"}), active=True),
    }
    assignments = [AssignmentSnap(d, "morning", "m1", 1)]
    for days_ahead in range(1, 7):  # D+1..D+6 = 6 shifts = 48h
        assignments.append(AssignmentSnap(d + timedelta(days=days_ahead), "morning", "m2", 2))

    res = find_cover_plan(
        d, "morning", "m1", 1, workers, _base_machines(), shifts, assignments, _limits(12.0, 48.0), {1}
    )
    assert res.best_plan is None
    assert "max_weekly_hours" in _reasons_for(res, 2)


def test_ranking_prefers_direct_then_fewest_hours_then_name() -> None:
    d = date(2026, 6, 10)
    shifts = _base_shifts()
    workers = {
        1: WorkerSnap(1, "Absent", "ta", frozenset({"m1"}), active=True),
        2: WorkerSnap(2, "Zara", "en", frozenset({"m1"}), active=True),   # 8h
        3: WorkerSnap(3, "Bala", "ta", frozenset({"m1"}), active=True),   # 8h (wins over Zara by name)
        4: WorkerSnap(4, "Asha", "hi", frozenset({"m1"}), active=True),   # 16h (loses to 8h)
    }
    assignments = [
        AssignmentSnap(d, "morning", "m1", 1),
        AssignmentSnap(d - timedelta(days=3), "morning", "m2", 2),
        AssignmentSnap(d - timedelta(days=3), "morning", "m2", 3),
        AssignmentSnap(d - timedelta(days=3), "morning", "m2", 4),
        AssignmentSnap(d - timedelta(days=2), "morning", "m2", 4),
    ]
    res = find_cover_plan(
        d, "morning", "m1", 1, workers, _base_machines(), shifts, assignments, _limits(), {1}
    )
    assert res.best_plan is not None
    assert res.best_plan.kind == "direct"
    assert res.best_plan.moves[0].worker_id == 3  # Bala
    assert [c.moves[0].worker_id for c in res.candidates] == [3, 2, 4]


def test_one_step_swap_and_understaffed_rejection() -> None:
    d = date(2026, 6, 10)
    workers = {
        1: WorkerSnap(1, "Ravi", "ta", frozenset({"m1"}), active=True),
        2: WorkerSnap(2, "Selvi", "ta", frozenset({"m1", "m2"}), active=True),
        3: WorkerSnap(3, "Manoj", "hi", frozenset({"m2"}), active=True),
    }
    assignments = [
        AssignmentSnap(d, "morning", "m1", 1),
        AssignmentSnap(d, "morning", "m2", 2),
    ]
    # With Manoj available -> clean 1-step swap
    res = find_cover_plan(
        d, "morning", "m1", 1, workers, _base_machines(), _base_shifts(), assignments, _limits(), {1}
    )
    assert res.best_plan is not None
    assert res.best_plan.kind == "swap"
    assert res.best_plan.people_disturbed == 2
    assert {(m.worker_id, m.from_machine_id, m.to_machine_id) for m in res.best_plan.moves} == {
        (2, "m2", "m1"),
        (3, None, "m2"),
    }

    # Without Manoj -> moving Selvi alone would leave m2 understaffed!
    workers_no_manoj = {k: v for k, v in workers.items() if k != 3}
    res2 = find_cover_plan(
        d, "morning", "m1", 1, workers_no_manoj, _base_machines(), _base_shifts(), assignments, _limits(), {1}
    )
    assert res2.best_plan is None
    assert "leaves_machine_understaffed" in _reasons_for(res2, 2)

    # verify_plan_hard_rules explicitly rejects moving Selvi alone
    bad_validation = verify_plan_hard_rules(
        moves=[Move(2, d, "morning", "m2", "m1")],
        target_date=d,
        target_shift_id="morning",
        gap_machine_id="m1",
        absent_worker_id=1,
        workers=workers_no_manoj,
        machines=_base_machines(),
        shifts=_base_shifts(),
        assignments=assignments,
        limits=_limits(),
        absent_on_shift_worker_ids={1},
        excluded_declined_ids=set(),
        excluded_timed_out_ids=set(),
    )
    assert not bad_validation.valid
    assert any(e["code"] == "leaves_machine_understaffed" for e in bad_validation.errors)
