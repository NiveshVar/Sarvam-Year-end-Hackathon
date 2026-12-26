"""Pure deterministic scheduling engine for Shift Fixer.

NO LLM calls, NO database I/O, NO randomness.
All time calculations are performed in Asia/Kolkata using shift_interval_ist.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from backend.app.config import shift_interval_ist


@dataclass(frozen=True)
class MachineSnap:
    id: str
    staff_required: int


@dataclass(frozen=True)
class ShiftSnap:
    id: str
    start_time: str  # HH:MM
    end_time: str    # HH:MM (<= start_time crosses midnight)


@dataclass(frozen=True)
class WorkerSnap:
    id: int
    name: str
    language: str
    skill_ids: frozenset[str]
    active: bool
    has_smartphone: bool = True


@dataclass(frozen=True)
class AssignmentSnap:
    date: date
    shift_id: str
    machine_id: str
    worker_id: int


@dataclass(frozen=True)
class LimitsSnap:
    min_rest_hours: float
    max_weekly_hours: float


@dataclass(frozen=True)
class Move:
    worker_id: int
    date: date
    shift_id: str
    from_machine_id: str | None  # None = free worker taking a shift
    to_machine_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "worker_id": self.worker_id,
            "date": self.date.isoformat(),
            "shift_id": self.shift_id,
            "from_machine_id": self.from_machine_id,
            "to_machine_id": self.to_machine_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Move":
        return cls(
            worker_id=int(data["worker_id"]),
            date=date.fromisoformat(data["date"]),
            shift_id=str(data["shift_id"]),
            from_machine_id=data.get("from_machine_id"),
            to_machine_id=str(data["to_machine_id"]),
        )


@dataclass(frozen=True)
class RejectionReason:
    code: str
    params: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "params": self.params}


@dataclass(frozen=True)
class WorkerRejection:
    worker_id: int
    worker_name: str
    reasons: list[RejectionReason]

    def to_dict(self) -> dict[str, Any]:
        return {
            "worker_id": self.worker_id,
            "worker_name": self.worker_name,
            "reasons": [r.to_dict() for r in self.reasons],
        }


@dataclass(frozen=True)
class PlanCandidate:
    kind: str  # "direct" | "swap" | "overstaff_move"
    moves: tuple[Move, ...]
    people_disturbed: int
    weekly_hours_before: float
    worker_names_key: tuple[str, ...]

    def sort_key(self) -> tuple[int, float, tuple[str, ...]]:
        return (self.people_disturbed, round(self.weekly_hours_before, 4), self.worker_names_key)


@dataclass(frozen=True)
class ScheduleResult:
    best_plan: PlanCandidate | None
    candidates: list[PlanCandidate]
    rejections: list[WorkerRejection]


@dataclass(frozen=True)
class PlanValidationResult:
    valid: bool
    errors: list[dict[str, Any]]


def _interval(d: date, shift: ShiftSnap) -> tuple[datetime, datetime]:
    return shift_interval_ist(d, shift.start_time, shift.end_time)


def _duration_hours(d: date, shift: ShiftSnap) -> float:
    start_dt, end_dt = _interval(d, shift)
    return (end_dt - start_dt).total_seconds() / 3600.0


def _intervals_overlap(a: tuple[datetime, datetime], b: tuple[datetime, datetime]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def max_rolling_7day_hours(
    worker_id: int,
    target_date: date,
    assignments: list[AssignmentSnap],
    shifts: dict[str, ShiftSnap],
    extra_hours_on_target: float = 0.0,
) -> float:
    """Compute the maximum hours worked in any 7-consecutive-day window containing target_date.

    Checks all 7 windows: [target_date - offset, target_date - offset + 6] for offset in 0..6.
    """
    daily_hours: dict[date, float] = {}
    for a in assignments:
        if a.worker_id != worker_id:
            continue
        shift = shifts[a.shift_id]
        daily_hours[a.date] = daily_hours.get(a.date, 0.0) + _duration_hours(a.date, shift)

    if extra_hours_on_target:
        daily_hours[target_date] = daily_hours.get(target_date, 0.0) + extra_hours_on_target

    worst = 0.0
    for offset in range(7):
        w_start = target_date - timedelta(days=offset)
        total = 0.0
        for day_i in range(7):
            total += daily_hours.get(w_start + timedelta(days=day_i), 0.0)
        if total > worst:
            worst = total
    return worst


def _check_worker_for_slot(
    worker: WorkerSnap,
    target_date: date,
    target_shift: ShiftSnap,
    target_machine_id: str,
    assignments: list[AssignmentSnap],
    shifts: dict[str, ShiftSnap],
    limits: LimitsSnap,
    absent_worker_id: int,
    absent_on_shift_worker_ids: set[int],
    excluded_declined_ids: set[int],
    excluded_timed_out_ids: set[int],
    ignore_assignment: AssignmentSnap | None = None,
) -> list[RejectionReason]:
    """Evaluate all worker-level hard rules for assigning worker to (date, shift, machine)."""
    reasons: list[RejectionReason] = []

    if not worker.active:
        reasons.append(RejectionReason("inactive"))
    if worker.id == absent_worker_id:
        reasons.append(RejectionReason("is_absent_worker"))
    elif worker.id in absent_on_shift_worker_ids:
        reasons.append(RejectionReason("absent"))
    if worker.id in excluded_declined_ids:
        reasons.append(RejectionReason("already_declined"))
    if worker.id in excluded_timed_out_ids:
        reasons.append(RejectionReason("already_timed_out"))
    if target_machine_id not in worker.skill_ids:
        reasons.append(RejectionReason("missing_skill", {"machine": target_machine_id}))

    # Filter worker's assignments (optionally excluding the exact assignment being replaced by a move)
    other_assignments = [
        a for a in assignments
        if a.worker_id == worker.id and a != ignore_assignment
    ]

    target_interval = _interval(target_date, target_shift)
    target_duration = (target_interval[1] - target_interval[0]).total_seconds() / 3600.0

    # Check if already on the target machine on this exact shift
    for a in other_assignments:
        if a.date == target_date and a.shift_id == target_shift.id and a.machine_id == target_machine_id:
            reasons.append(RejectionReason("already_on_target_machine", {"machine": target_machine_id}))
            return reasons

    # Overlap + rest before/after checks across all other assignments (handles overnight shifts)
    overlap_found = False
    min_rest_before: float | None = None
    min_rest_after: float | None = None

    for a in other_assignments:
        other_shift = shifts[a.shift_id]
        other_interval = _interval(a.date, other_shift)
        if _intervals_overlap(target_interval, other_interval):
            if not overlap_found:
                reasons.append(
                    RejectionReason(
                        "overlapping_shift",
                        {"date": a.date.isoformat(), "shift": a.shift_id},
                    )
                )
                overlap_found = True
            continue

        if other_interval[1] <= target_interval[0]:
            rest_hours = (target_interval[0] - other_interval[1]).total_seconds() / 3600.0
            if min_rest_before is None or rest_hours < min_rest_before:
                min_rest_before = rest_hours
        elif target_interval[1] <= other_interval[0]:
            rest_hours = (other_interval[0] - target_interval[1]).total_seconds() / 3600.0
            if min_rest_after is None or rest_hours < min_rest_after:
                min_rest_after = rest_hours

    if min_rest_before is not None and min_rest_before < limits.min_rest_hours - 1e-9:
        reasons.append(
            RejectionReason(
                "insufficient_rest_before",
                {"hours": round(min_rest_before, 2), "required": limits.min_rest_hours},
            )
        )
    if min_rest_after is not None and min_rest_after < limits.min_rest_hours - 1e-9:
        reasons.append(
            RejectionReason(
                "insufficient_rest_after",
                {"hours": round(min_rest_after, 2), "required": limits.min_rest_hours},
            )
        )

    # Rolling 7-day window hours check (all 7 windows containing target_date)
    projected_max = max_rolling_7day_hours(
        worker_id=worker.id,
        target_date=target_date,
        assignments=other_assignments,
        shifts=shifts,
        extra_hours_on_target=target_duration,
    )
    if projected_max > limits.max_weekly_hours + 1e-9:
        reasons.append(
            RejectionReason(
                "max_weekly_hours",
                {"hours": round(projected_max, 2), "limit": limits.max_weekly_hours},
            )
        )

    return reasons


def _apply_moves_to_assignments(
    assignments: list[AssignmentSnap],
    moves: tuple[Move, ...] | list[Move],
    absent_worker_id: int,
    target_date: date,
    target_shift_id: str,
    gap_machine_id: str,
) -> tuple[list[AssignmentSnap], list[str]]:
    """Apply moves plus remove the absent worker's gap assignment. Returns (new_list, errors)."""
    working = list(assignments)
    errors: list[str] = []

    absent_row = AssignmentSnap(target_date, target_shift_id, gap_machine_id, absent_worker_id)
    if absent_row in working:
        working.remove(absent_row)

    for m in moves:
        if m.from_machine_id is not None:
            src = AssignmentSnap(m.date, m.shift_id, m.from_machine_id, m.worker_id)
            if src not in working:
                errors.append(f"Worker {m.worker_id} is no longer on {m.from_machine_id}")
                continue
            working.remove(src)
        working.append(AssignmentSnap(m.date, m.shift_id, m.to_machine_id, m.worker_id))

    return working, errors


def _staff_count_on_shift(
    assignments: list[AssignmentSnap],
    target_date: date,
    target_shift_id: str,
    machine_id: str,
    absent_on_shift_worker_ids: set[int],
    workers: dict[int, WorkerSnap],
) -> int:
    return sum(
        1
        for a in assignments
        if a.date == target_date
        and a.shift_id == target_shift_id
        and a.machine_id == machine_id
        and a.worker_id not in absent_on_shift_worker_ids
        and workers.get(a.worker_id) is not None
        and workers[a.worker_id].active
    )


def verify_plan_hard_rules(
    moves: list[Move],
    target_date: date,
    target_shift_id: str,
    gap_machine_id: str,
    absent_worker_id: int,
    workers: dict[int, WorkerSnap],
    machines: dict[str, MachineSnap],
    shifts: dict[str, ShiftSnap],
    assignments: list[AssignmentSnap],
    limits: LimitsSnap,
    absent_on_shift_worker_ids: set[int],
    excluded_declined_ids: set[int],
    excluded_timed_out_ids: set[int],
) -> PlanValidationResult:
    """Re-verify every hard scheduling rule for a proposed plan against current state."""
    errors: list[dict[str, Any]] = []
    shift = shifts.get(target_shift_id)
    if shift is None:
        return PlanValidationResult(False, [{"code": "unknown_shift", "shift_id": target_shift_id}])
    if gap_machine_id not in machines:
        return PlanValidationResult(False, [{"code": "unknown_machine", "machine_id": gap_machine_id}])
    if not moves:
        return PlanValidationResult(False, [{"code": "empty_plan"}])

    # Confirm the absent worker still actually needs cover on gap_machine_id
    absent_present = any(
        a.worker_id == absent_worker_id
        and a.date == target_date
        and a.shift_id == target_shift_id
        and a.machine_id == gap_machine_id
        for a in assignments
    )
    if not absent_present:
        return PlanValidationResult(False, [{"code": "gap_no_longer_exists", "machine": gap_machine_id}])

    # Pre-plan counts for machines touched by the plan
    touched_machines = {gap_machine_id}
    for m in moves:
        touched_machines.add(m.to_machine_id)
        if m.from_machine_id is not None:
            touched_machines.add(m.from_machine_id)

    pre_counts = {
        mid: _staff_count_on_shift(
            assignments, target_date, target_shift_id, mid, absent_on_shift_worker_ids, workers
        )
        for mid in touched_machines
    }

    # Check each moved worker individually against base schedule minus their own moved-from assignment
    seen_workers: set[int] = set()
    for m in moves:
        if m.worker_id in seen_workers:
            errors.append({"code": "duplicate_worker_in_plan", "worker_id": m.worker_id})
            continue
        seen_workers.add(m.worker_id)

        worker = workers.get(m.worker_id)
        if worker is None:
            errors.append({"code": "unknown_worker", "worker_id": m.worker_id})
            continue
        if m.date != target_date or m.shift_id != target_shift_id:
            errors.append({"code": "invalid_move_shift", "worker_id": m.worker_id})
            continue
        if m.to_machine_id not in machines:
            errors.append({"code": "unknown_machine", "machine_id": m.to_machine_id})
            continue

        ignore_row: AssignmentSnap | None = None
        if m.from_machine_id is not None:
            ignore_row = AssignmentSnap(m.date, m.shift_id, m.from_machine_id, m.worker_id)
            if ignore_row not in assignments:
                errors.append(
                    {
                        "code": "source_assignment_missing",
                        "worker_id": m.worker_id,
                        "machine": m.from_machine_id,
                    }
                )
                continue

        reasons = _check_worker_for_slot(
            worker=worker,
            target_date=m.date,
            target_shift=shift,
            target_machine_id=m.to_machine_id,
            assignments=assignments,
            shifts=shifts,
            limits=limits,
            absent_worker_id=absent_worker_id,
            absent_on_shift_worker_ids=absent_on_shift_worker_ids,
            excluded_declined_ids=excluded_declined_ids,
            excluded_timed_out_ids=excluded_timed_out_ids,
            ignore_assignment=ignore_row,
        )
        for r in reasons:
            errors.append({"code": r.code, "worker_id": m.worker_id, "worker_name": worker.name, "params": r.params})

    # Apply full plan and verify no machine is left understaffed (or worsened below required)
    post_assignments, apply_errors = _apply_moves_to_assignments(
        assignments, moves, absent_worker_id, target_date, target_shift_id, gap_machine_id
    )
    for err in apply_errors:
        errors.append({"code": "apply_error", "detail": err})

    for mid in sorted(touched_machines):
        post_count = _staff_count_on_shift(
            post_assignments, target_date, target_shift_id, mid, absent_on_shift_worker_ids, workers
        )
        req = machines[mid].staff_required
        if mid == gap_machine_id:
            if post_count < req and post_count <= pre_counts[mid]:
                errors.append({"code": "gap_not_filled", "machine": mid, "post": post_count, "required": req})
        else:
            if post_count < req:
                errors.append(
                    {"code": "leaves_machine_understaffed", "machine": mid, "post": post_count, "required": req}
                )

    return PlanValidationResult(valid=len(errors) == 0, errors=errors)


def find_cover_plan(
    target_date: date,
    target_shift_id: str,
    gap_machine_id: str,
    absent_worker_id: int,
    workers: dict[int, WorkerSnap],
    machines: dict[str, MachineSnap],
    shifts: dict[str, ShiftSnap],
    assignments: list[AssignmentSnap],
    limits: LimitsSnap,
    absent_on_shift_worker_ids: set[int],
    excluded_declined_ids: set[int] | None = None,
    excluded_timed_out_ids: set[int] | None = None,
) -> ScheduleResult:
    """Find the best valid cover plan following the strict search order:

    1. Direct cover: a free qualified worker.
    2. Otherwise: a one-step swap (move an eligible on-shift worker to the gap;
       if their machine would be left understaffed, fill it with an eligible free worker).
    3. Otherwise: no valid cover, with per-worker rejection reasons.

    Ranking: (fewest people disturbed, fewest rolling 7-day hours before plan, name).
    """
    declined = excluded_declined_ids or set()
    timed_out = excluded_timed_out_ids or set()
    target_shift = shifts[target_shift_id]

    direct_candidates: list[PlanCandidate] = []
    rejection_map: dict[int, list[RejectionReason]] = {}

    # Track workers currently assigned on the target (date, shift)
    on_shift_assignments: dict[int, list[AssignmentSnap]] = {}
    for a in assignments:
        if a.date == target_date and a.shift_id == target_shift_id and a.worker_id != absent_worker_id:
            on_shift_assignments.setdefault(a.worker_id, []).append(a)

    # Step 1: evaluate every worker for direct cover
    for w in sorted(workers.values(), key=lambda x: x.name.lower()):
        reasons = _check_worker_for_slot(
            worker=w,
            target_date=target_date,
            target_shift=target_shift,
            target_machine_id=gap_machine_id,
            assignments=assignments,
            shifts=shifts,
            limits=limits,
            absent_worker_id=absent_worker_id,
            absent_on_shift_worker_ids=absent_on_shift_worker_ids,
            excluded_declined_ids=declined,
            excluded_timed_out_ids=timed_out,
        )
        if not reasons:
            move = Move(
                worker_id=w.id,
                date=target_date,
                shift_id=target_shift_id,
                from_machine_id=None,
                to_machine_id=gap_machine_id,
            )
            hours_before = max_rolling_7day_hours(w.id, target_date, assignments, shifts)
            direct_candidates.append(
                PlanCandidate(
                    kind="direct",
                    moves=(move,),
                    people_disturbed=1,
                    weekly_hours_before=hours_before,
                    worker_names_key=(w.name.lower(),),
                )
            )
        else:
            rejection_map[w.id] = reasons

    if direct_candidates:
        direct_candidates.sort(key=lambda c: c.sort_key())
        rejections = [
            WorkerRejection(w_id, workers[w_id].name, rs)
            for w_id, rs in sorted(rejection_map.items(), key=lambda item: workers[item[0]].name.lower())
        ]
        return ScheduleResult(best_plan=direct_candidates[0], candidates=direct_candidates, rejections=rejections)

    # Step 2: one-step swap (or moving a worker off an overstaffed machine without creating a gap)
    swap_candidates: list[PlanCandidate] = []

    for donor in sorted(workers.values(), key=lambda x: x.name.lower()):
        donor_rows = on_shift_assignments.get(donor.id, [])
        if not donor_rows:
            continue
        # Only consider single-machine assignments for clean 1-step swaps
        for donor_row in donor_rows:
            if donor_row.machine_id == gap_machine_id:
                continue

            # Check donor eligibility for gap_machine_id when freed from donor_row
            donor_reasons = _check_worker_for_slot(
                worker=donor,
                target_date=target_date,
                target_shift=target_shift,
                target_machine_id=gap_machine_id,
                assignments=assignments,
                shifts=shifts,
                limits=limits,
                absent_worker_id=absent_worker_id,
                absent_on_shift_worker_ids=absent_on_shift_worker_ids,
                excluded_declined_ids=declined,
                excluded_timed_out_ids=timed_out,
                ignore_assignment=donor_row,
            )
            if donor_reasons:
                continue

            src_machine_id = donor_row.machine_id
            src_count_before = _staff_count_on_shift(
                assignments, target_date, target_shift_id, src_machine_id, absent_on_shift_worker_ids, workers
            )
            src_required = machines[src_machine_id].staff_required

            donor_move = Move(
                worker_id=donor.id,
                date=target_date,
                shift_id=target_shift_id,
                from_machine_id=src_machine_id,
                to_machine_id=gap_machine_id,
            )

            # Case 2a: source machine stays adequately staffed even without donor (1 person disturbed)
            if src_count_before - 1 >= src_required:
                validation = verify_plan_hard_rules(
                    moves=[donor_move],
                    target_date=target_date,
                    target_shift_id=target_shift_id,
                    gap_machine_id=gap_machine_id,
                    absent_worker_id=absent_worker_id,
                    workers=workers,
                    machines=machines,
                    shifts=shifts,
                    assignments=assignments,
                    limits=limits,
                    absent_on_shift_worker_ids=absent_on_shift_worker_ids,
                    excluded_declined_ids=declined,
                    excluded_timed_out_ids=timed_out,
                )
                if validation.valid:
                    hours_before = max_rolling_7day_hours(donor.id, target_date, assignments, shifts)
                    swap_candidates.append(
                        PlanCandidate(
                            kind="overstaff_move",
                            moves=(donor_move,),
                            people_disturbed=1,
                            weekly_hours_before=hours_before,
                            worker_names_key=(donor.name.lower(),),
                        )
                    )
                continue

            # Case 2b: find an eligible free worker to fill donor's source machine (2 people disturbed)
            found_filler = False
            for filler in sorted(workers.values(), key=lambda x: x.name.lower()):
                if filler.id == donor.id or filler.id == absent_worker_id:
                    continue
                filler_reasons = _check_worker_for_slot(
                    worker=filler,
                    target_date=target_date,
                    target_shift=target_shift,
                    target_machine_id=src_machine_id,
                    assignments=assignments,
                    shifts=shifts,
                    limits=limits,
                    absent_worker_id=absent_worker_id,
                    absent_on_shift_worker_ids=absent_on_shift_worker_ids,
                    excluded_declined_ids=declined,
                    excluded_timed_out_ids=timed_out,
                )
                if filler_reasons:
                    continue

                filler_move = Move(
                    worker_id=filler.id,
                    date=target_date,
                    shift_id=target_shift_id,
                    from_machine_id=None,
                    to_machine_id=src_machine_id,
                )
                moves = [donor_move, filler_move]
                validation = verify_plan_hard_rules(
                    moves=moves,
                    target_date=target_date,
                    target_shift_id=target_shift_id,
                    gap_machine_id=gap_machine_id,
                    absent_worker_id=absent_worker_id,
                    workers=workers,
                    machines=machines,
                    shifts=shifts,
                    assignments=assignments,
                    limits=limits,
                    absent_on_shift_worker_ids=absent_on_shift_worker_ids,
                    excluded_declined_ids=declined,
                    excluded_timed_out_ids=timed_out,
                )
                if validation.valid:
                    found_filler = True
                    hours_sum = (
                        max_rolling_7day_hours(donor.id, target_date, assignments, shifts)
                        + max_rolling_7day_hours(filler.id, target_date, assignments, shifts)
                    )
                    swap_candidates.append(
                        PlanCandidate(
                            kind="swap",
                            moves=tuple(moves),
                            people_disturbed=2,
                            weekly_hours_before=hours_sum,
                            worker_names_key=(donor.name.lower(), filler.name.lower()),
                        )
                    )

            if not found_filler:
                rejection_map.setdefault(donor.id, []).append(
                    RejectionReason("leaves_machine_understaffed", {"machine": src_machine_id})
                )

    swap_candidates.sort(key=lambda c: c.sort_key())
    rejections = [
        WorkerRejection(w_id, workers[w_id].name, rs)
        for w_id, rs in sorted(rejection_map.items(), key=lambda item: workers[item[0]].name.lower())
    ]

    if swap_candidates:
        return ScheduleResult(best_plan=swap_candidates[0], candidates=swap_candidates, rejections=rejections)

    return ScheduleResult(best_plan=None, candidates=[], rejections=rejections)
