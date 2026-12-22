"""Timetable service: readiness analysis, the transactional generation pipeline, manual
moves and exam locks.

Generation pipeline (one database transaction):
    load inputs -> DSATUR slot-aware timetable -> Best-Fit rooms -> student seating
    -> Kuhn invigilation -> INSERT everything -> flush (UNIQUE/FK/CHECK constraints fire)
    -> independent validation re-reads the DB -> COMMIT only if zero violations.
Any failure rolls back every row of the new version, so the previously approved or
published schedule is never touched. The failed attempt and its full diagnostic report
are then logged in a separate transaction.
"""
import json
from collections import Counter, defaultdict

from sqlalchemy.exc import IntegrityError

from ..algorithms import timetable_scheduler
from ..algorithms.conflict_graph import ConflictGraph
from ..algorithms.invigilation_allocation import allocate_invigilation, required_invigilators
from ..algorithms.room_allocation import best_fit_rooms
from ..algorithms.timetable_coloring import dsatur_coloring
from ..extensions import db
from ..models import (
    Examination, ExamSlot, InvigilationDuty, Registration, RoomAllocation, ScheduleVersion, SeatAllocation, Student,
    Subject, TimetableEntry,
)
from ..utils.audit import log_action
from ..utils.notify import notify_role
from . import data_loader, invigilation_service, room_service, seating_service
from .common import Outcome, Timer, fail, next_version_no, record_run, supersede_older
from .validation_service import validate_version
from .workflow_service import WorkflowError, ensure_editable, finalize_modification
from ..utils.clock import utcnow


# --------------------------------------------------------------------------- exams sync
def sync_examinations(session):
    """Create one Examination per active subject in the session's departments x semesters."""
    dept_ids = [d.id for d in session.departments]
    sem_ids = [s.id for s in session.semesters]
    if not dept_ids or not sem_ids:
        return 0
    existing = {e.subject_id for e in session.examinations}
    added = 0
    for subj in (Subject.query.filter(Subject.department_id.in_(dept_ids), Subject.semester_id.in_(sem_ids),
                                      Subject.is_active.is_(True)).order_by(Subject.code)):
        if subj.id not in existing:
            db.session.add(Examination(session_id=session.id, subject_id=subj.id, duration_min=subj.exam_duration_min))
            added += 1
    return added


# --------------------------------------------------------------------------- readiness
def readiness(session):
    inp = data_loader.load_session_inputs(session)
    issues = []

    def issue(level, msg, fix=None):
        issues.append({"level": level, "message": msg, "fix": fix})

    exams, slots, rooms = inp.exam_specs, inp.slots, inp.rooms
    graph = ConflictGraph({e.id: e.students for e in exams}, {e.id: e.code for e in exams})
    coloring, colors_needed = dsatur_coloring(graph) if exams else ({}, 0)
    clique = graph.max_clique_greedy() if exams else []
    lower = max(len(clique), graph.max_exams_per_student) if exams else 0
    days = sorted({s.day for s in slots})
    max_len = max((s.length for s in slots), default=0)
    usable_total = sum(inp.room_usable.values())
    physical_total = sum(r.capacity for r in rooms)
    sizes = {e.id: len(e.students) for e in exams}
    largest = max(exams, key=lambda e: len(e.students), default=None)

    if not slots:
        issue("error", "No examination slots are defined.", "Add slots on the Slots tab.")
    if not exams:
        issue("error", "The session has no examinations.", "Use 'Sync examinations' or add subjects to the session.")
    if not rooms:
        issue("error", "No active, available rooms exist.", "Add or activate rooms.")
    empty = [e.code for e in exams if not e.students]
    if empty:
        issue("warning", f"{len(empty)} exam(s) have no registered students: {', '.join(empty[:8])}.",
              "Import registrations, or remove these exams from the session.")
    if slots and lower > len(slots):
        issue("error", f"At least {lower} slots are needed (a group of {lower} mutually conflicting exams) but only "
                       f"{len(slots)} exist.", f"Add at least {lower - len(slots)} more slot(s).")
    elif slots and colors_needed > len(slots):
        issue("warning", f"DSATUR needs {colors_needed} slots for the conflict graph but only {len(slots)} exist.",
              "Add slots; the scheduler may still fail.")
    if session.max_exams_per_day and graph.max_exams_per_student:
        need_days = -(-graph.max_exams_per_student // session.max_exams_per_day)
        if need_days > len(days):
            issue("error", f"A student takes {graph.max_exams_per_student} exams with a limit of "
                           f"{session.max_exams_per_day}/day, needing {need_days} days, but slots span {len(days)} day(s).",
                  "Add exam days or raise the daily limit.")
    too_long = [f"{e.code} ({e.duration} min)" for e in exams if e.duration > max_len]
    if slots and too_long:
        issue("error", f"Exams longer than every slot: {', '.join(too_long)}. Longest slot is {max_len} min.",
              "Add a longer slot or reduce the exam duration.")
    if largest and len(largest.students) > usable_total:
        if len(largest.students) <= physical_total:
            issue("warning" if inp.policy.get("enforcement") == "best_effort" else "error",
                  f"{largest.code} has {len(largest.students)} students but only {usable_total} seats are usable under "
                  f"the seating gap policy ({physical_total} physical).",
                  "Switch the seating policy to best-effort, reduce the gap, or add rooms.")
        else:
            issue("error", f"{largest.code} has {len(largest.students)} students but all rooms together seat only "
                           f"{physical_total}.", "Add rooms or split the exam.")
    demand = sum(sizes.values())
    if slots and usable_total and demand > usable_total * len(slots):
        issue("error", f"Total seat demand {demand} exceeds total usable capacity {usable_total} x {len(slots)} slots.",
              "Add slots or rooms.")

    # locked exams
    locked = [e for e in exams if e.locked_slot]
    slot_by_id = {s.id: s for s in slots}
    for i, a in enumerate(locked):
        if a.locked_slot not in slot_by_id:
            issue("error", f"{a.code} is locked to a slot that no longer exists.", "Unlock or re-lock the exam.")
            continue
        if a.duration > slot_by_id[a.locked_slot].length:
            issue("error", f"{a.code} is locked to a slot shorter than its duration.", "Unlock the exam.")
        for b in locked[i + 1:]:
            if a.locked_slot == b.locked_slot and graph.weight(a.id, b.id):
                issue("error", f"Locked exams {a.code} and {b.code} share {graph.weight(a.id, b.id)} student(s) and "
                               "are locked to the same slot.", "Unlock one of them.")

    # faculty capacity estimate
    rules = session.invigilator_rules
    room_list = [(r.id, inp.room_usable[r.id], r.number) for r in rooms]
    positions_total, peak_exam_positions = 0, 0
    for e in exams:
        alloc = best_fit_rooms(len(e.students), room_list) or []
        p = sum(required_invigilators(c, rules) for _, c in alloc)
        positions_total += p
        peak_exam_positions = max(peak_exam_positions, p)
    active_fac = [f for f in inp.faculty if f.active]
    duty_capacity = sum(f.max_duties for f in active_fac)
    if positions_total > duty_capacity:
        issue("error", f"About {positions_total} invigilation duties are needed but active faculty can take only "
                       f"{duty_capacity} in total.", "Raise duty limits or add faculty.")
    if peak_exam_positions > len(active_fac):
        issue("error", f"The largest exam alone needs {peak_exam_positions} invigilators; only {len(active_fac)} "
                       "faculty are active.", "Add faculty or reduce invigilators per room.")
    per_slot_avail = {s.id: sum(1 for f in active_fac if (f.id, s.id) not in inp.unavailable) for s in slots}
    thin = [s for s in slots if per_slot_avail[s.id] < peak_exam_positions]
    if thin:
        issue("warning", f"{len(thin)} slot(s) have fewer available faculty than the largest exam needs.",
              "Review faculty availability for those slots.")

    # missing data
    dept_ids = [d.id for d in session.departments]
    sem_ids = [s.id for s in session.semesters]
    if dept_ids and sem_ids:
        unscoped = (Subject.query.filter(Subject.department_id.in_(dept_ids), Subject.semester_id.in_(sem_ids),
                                         Subject.is_active.is_(True))
                    .filter(~Subject.id.in_([e.subject_id for e in inp.exams] or [0])).count())
        if unscoped:
            issue("warning", f"{unscoped} active subject(s) in scope have no examination in this session.",
                  "Click 'Sync examinations'.")
        no_regs = (Student.query.filter(Student.department_id.in_(dept_ids), Student.semester_id.in_(sem_ids),
                                        Student.status == "ACTIVE")
                   .filter(~Student.registrations.any()).count())
        if no_regs:
            issue("warning", f"{no_regs} active student(s) in scope have no subject registrations.",
                  "Import student-subject registrations.")
    inactive_regs = (db.session.query(Registration.id).join(Student)
                     .filter(Registration.subject_id.in_([e.subject_id for e in inp.exams] or [0]),
                             Student.status != "ACTIVE").count())
    if inactive_regs:
        issue("info", f"{inactive_regs} registration(s) belong to inactive students and will be excluded.")

    errors = sum(1 for i in issues if i["level"] == "error")
    warnings = sum(1 for i in issues if i["level"] == "warning")
    return {
        "status": "BLOCKED" if errors else ("WARNINGS" if warnings else "READY"),
        "errors": errors, "warnings": warnings, "issues": issues,
        "metrics": {
            "exams": len(exams), "students": graph.total_students, "slots": len(slots), "days": len(days),
            "conflict_pairs": graph.num_edges, "density": round(graph.density() * 100, 1),
            "max_conflict_group": lower, "max_clique": [graph.codes[v] for v in clique],
            "dsatur_slots": colors_needed, "max_exams_per_student": graph.max_exams_per_student,
            "rooms": len(rooms), "physical_seats": physical_total, "usable_seats": usable_total,
            "largest_exam": f"{largest.code} ({len(largest.students)})" if largest else "—",
            "seat_demand": demand, "faculty_active": len(active_fac), "duty_capacity": duty_capacity,
            "estimated_duties": positions_total, "unavailable_marks": len(inp.unavailable),
            "components": len(graph.components()) if exams else 0,
        },
        "graph": graph.to_dict(),
        "coloring": {str(k): v for k, v in coloring.items()},
    }


# --------------------------------------------------------------------------- generation
def _explain_timetable_failure(sched, slots_by_id):
    out = []
    for f in sched["failures"]:
        item = {"exam": f["exam"], "type": f["type"]}
        if f["type"] == "locked":
            item["reasons"] = f["reasons"]
        else:
            item["students"] = f.get("students")
            item["slots"] = [{"slot": slots_by_id[s["slot"]].display, "reasons": s["reasons"]} for s in f["slots"]]
        out.append(item)
    return out


def generate(session, strategy=None, user=None):
    timer = Timer()
    strategy = strategy or session.strategy
    run_kw = {"strategy_requested": strategy}
    inp = data_loader.load_session_inputs(session)
    if not inp.slots or not inp.exam_specs or not inp.rooms:
        missing = [n for n, v in (("slots", inp.slots), ("examinations", inp.exam_specs), ("rooms", inp.rooms)) if not v]
        return fail(session, "generate", f"Cannot generate: no {', '.join(missing)} configured.",
                    {"stage": "precheck"}, user=user, timer=timer, **run_kw)

    allow_relax = inp.policy.get("enforcement") == "best_effort"
    slots_by_id = {s.id: s for s in session.slots}
    rooms_by_id = {r.id: r for r in inp.rooms}

    # 1) Timetable (DSATUR over real slots, rooms checked per slot) ---------------------------
    sched = timetable_scheduler.schedule(inp.exam_specs, inp.slots,
                                         [(r, inp.room_usable[r.id]) for r in inp.rooms], strategy,
                                         session.max_exams_per_day, allow_relax)
    run_kw["strategy_used"] = sched["strategy_used"]
    if not sched["success"]:
        report = {"stage": "timetable", "failures": _explain_timetable_failure(sched, slots_by_id),
                  "graph_stats": sched["graph_stats"],
                  "suggestions": ["Add more examination slots or days.", "Add rooms or relax the seating gap.",
                                  "Review locked examinations.", "Raise the exams-per-day limit."]}
        if any(f["type"] == "locked" for f in sched["failures"]):
            notify_role("admin", f"Locked exam conflict – {session.name}",
                        "A locked examination cannot be honoured. Generation stopped without changes.", "danger")
        if any("rooms insufficient" in r for f in sched["failures"] for s in f.get("slots", [])
               for r in s["reasons"]):
            notify_role("admin", f"Rooms insufficient – {session.name}",
                        "Room capacity prevented a valid timetable. See the generation report.", "warning")
        return fail(session, "generate", sched["message"] + f" {len(sched['failures'])} exam(s) could not be placed.",
                    report, user=user, timer=timer, **run_kw)

    assignment = sched["assignment"]
    allocs = room_service.plan_allocations(sched["room_plan"], sched["relaxed"], rooms_by_id, inp.room_usable,
                                           assignment)

    # 2) Faculty locks carried over from the latest version when the same room/slot survives ---
    previous = ScheduleVersion.query.filter_by(session_id=session.id).order_by(ScheduleVersion.version_no.desc()).first()
    prev_locks = []
    if previous:
        for d in InvigilationDuty.query.filter_by(version_id=previous.id, is_locked=True).all():
            a = d.room_allocation
            prev_locks.append(((a.exam_id, a.slot_id, a.room_id, d.position_no), d.faculty_id))

    try:
        # 3) Persist version + timetable + rooms (flush assigns ids; constraints fire) -----------
        version = ScheduleVersion(session_id=session.id, version_no=next_version_no(session.id), status="GENERATED",
                                  strategy_requested=strategy, strategy_used=sched["strategy_used"],
                                  created_by_id=user.id if user else None,
                                  change_summary=("Full generation" + (" (spread -> compact fallback)"
                                                                       if sched["fallback"] else "")))
        db.session.add(version)
        db.session.flush()
        exam_by_id = {e.id: e for e in inp.exams}
        entries = {}
        for exam_id, slot_id in sorted(assignment.items()):
            entry = TimetableEntry(version_id=version.id, session_id=session.id, exam_id=exam_id, slot_id=slot_id,
                                   is_locked=bool(exam_by_id[exam_id].is_locked))
            db.session.add(entry)
            entries[exam_id] = entry
        db.session.flush()
        alloc_rows = []
        for a in allocs:
            ra = RoomAllocation(version_id=version.id, entry_id=entries[a["exam_id"]].id, exam_id=a["exam_id"],
                                slot_id=a["slot_id"], room_id=a["room_id"], allocated_count=a["count"],
                                seat_capacity=a["seat_capacity"], room_capacity=a["room_capacity"],
                                gap_relaxed=a["relaxed"])
            db.session.add(ra)
            alloc_rows.append((a, ra))
        db.session.flush()
        alloc_dicts = []
        for a, ra in alloc_rows:
            alloc_dicts.append({**a, "id": ra.id, "version_id": version.id})

        # 4) Seating ------------------------------------------------------------------------
        seat_rows, seating_reports = [], []
        by_exam = defaultdict(list)
        for a in alloc_dicts:
            by_exam[a["exam_id"]].append(a)
        for exam in inp.exams:
            if not by_exam.get(exam.id):
                continue
            studs = [inp.students[s] for s in inp.registrations[exam.id]]
            rows, rep = seating_service.seat_exam(exam, studs, by_exam[exam.id], rooms_by_id, inp.policy)
            seat_rows.extend(rows)
            seating_reports.append({"exam": exam.subject.code, **rep})
        if seat_rows:
            db.session.execute(db.insert(SeatAllocation), seat_rows)

        # 5) Invigilation -------------------------------------------------------------------
        locked_positions, dropped_locks = {}, []
        key_lookup = {(a["exam_id"], a["slot_id"], a["room_id"]): a["id"] for a in alloc_dicts}
        for (exam_id, slot_id, room_id, pos), fid in prev_locks:
            aid = key_lookup.get((exam_id, slot_id, room_id))
            if aid and pos <= required_invigilators(next(x["count"] for x in alloc_dicts if x["id"] == aid),
                                                    session.invigilator_rules):
                locked_positions[(aid, pos)] = fid
            else:
                dropped_locks.append(fid)
        inv = invigilation_service.run_for_version(version, session, alloc_dicts, keep_locked=locked_positions,
                                                   initial_load=Counter(locked_positions.values()))
        if inv["unfilled"]:
            return fail(session, "generate",
                        f"Invigilation incomplete: {len(inv['unfilled'])} position(s) could not be filled. "
                        "Nothing was saved.",
                        {"stage": "invigilation",
                         "unfilled": invigilation_service.explain_unfilled(inv["unfilled"], slots_by_id),
                         "recommendations": invigilation_service.recommendations(inv["unfilled"]),
                         "stats": inv["stats"]}, user=user, timer=timer, **run_kw)
        by_id = {a["id"]: a for a in alloc_dicts}
        duty_rows = invigilation_service.duty_rows(version.id, inv["assignment"], by_id, set(locked_positions))
        if duty_rows:
            db.session.execute(db.insert(InvigilationDuty), duty_rows)
        db.session.flush()
    except IntegrityError as exc:
        return fail(session, "generate", "Database integrity constraint rejected the generated schedule: "
                    + str(exc.orig).split("\n")[0][:250], {"stage": "database"}, user=user, timer=timer, **run_kw)
    except ValueError as exc:
        return fail(session, "generate", f"Seating failed: {exc}", {"stage": "seating"}, user=user, timer=timer,
                    **run_kw)

    # 6) Independent validation inside the same transaction -----------------------------------
    report = validate_version(version)
    if not report["valid"]:
        return fail(session, "generate",
                    f"Generated schedule failed independent validation ({report['total_violations']} violation(s)); "
                    "it was rolled back and the previous schedule is preserved.",
                    {"stage": "validation", "validation": report}, user=user, timer=timer, **run_kw)

    # 7) Commit ------------------------------------------------------------------------------
    used_seats = sum(a["count"] for a in alloc_dicts)
    stats = {
        "exams": len(assignment), "slots_used": len(set(assignment.values())), "rooms_allocated": len(alloc_dicts),
        "seats": len(seat_rows), "duties": len(duty_rows),
        "room_utilization": round(100 * used_seats / sum(a["room_capacity"] for a in alloc_dicts), 1)
        if alloc_dicts else 0,
        "usable_utilization": round(100 * used_seats / sum(a["seat_capacity"] for a in alloc_dicts), 1)
        if alloc_dicts else 0,
        "relaxed_exams": [exam_by_id[e].subject.code for e in sched["relaxed"]],
        "fallback": sched["fallback"], "strategy_used": sched["strategy_used"],
        "invigilation": inv["stats"], "dropped_locks": len(dropped_locks),
        "same_branch_adjacent": sum(r["same_branch_adjacent"] for s in seating_reports for r in s["rooms"]),
        "gaps": timetable_scheduler.slot_gaps(assignment, inp.slots, inp.exam_specs),
        "duration_ms": timer.ms,
    }
    version.status = "VALIDATED"
    version.validation_json = json.dumps(report)
    version.stats_json = json.dumps(stats)
    version.validated_at = utcnow()
    supersede_older(session.id, version.id)
    message = sched["message"] + f" Version {version.version_no} generated and validated with zero violations."
    if dropped_locks:
        message += f" {len(dropped_locks)} faculty lock(s) could not be carried over because their room changed."
    run = record_run(session, "generate", True, message, {"stats": stats, "validation": report}, user=user,
                     version=version, timer=timer, **run_kw)
    log_action("schedule.generate", "ScheduleVersion", version.id, {"strategy": sched["strategy_used"],
                                                                     "fallback": sched["fallback"]})
    if sched["fallback"]:
        notify_role("admin", f"Spread strategy fell back to compact – {session.name}", sched["message"], "warning",
                    link=f"/admin/versions/{version.id}")
    db.session.commit()
    return Outcome(True, message, {"stats": stats, "validation": report}, version, run)


# --------------------------------------------------------------------------- manual move
def move_exam(version, exam_id, target_slot_id, user=None):
    """Move one exam to another slot after explicit checks; reallocates its rooms, seats and duties."""
    timer = Timer()
    session = version.session
    exam = db.session.get(Examination, exam_id)
    target = db.session.get(ExamSlot, target_slot_id)
    if exam is None or exam.session_id != session.id:
        return Outcome(False, "Examination not found in this session.")
    if target is None or target.session_id != session.id:
        return Outcome(False, "Target slot does not belong to this session.")
    entry = TimetableEntry.query.filter_by(version_id=version.id, exam_id=exam.id).first()
    if entry is None:
        return Outcome(False, "Exam is not in this version's timetable.")
    if entry.slot_id == target.id:
        return Outcome(False, "The exam is already in that slot.")

    # Pre-checks that do not need a transaction (clear, specific rejection reasons).
    reasons = []
    if exam.is_locked:
        reasons.append(f"{exam.subject.code} is locked to {exam.locked_slot.display}. Unlock it first.")
    if exam.duration_min > target.duration_min:
        reasons.append(f"Duration {exam.duration_min} min does not fit the {target.duration_min}-min slot.")
    regs = data_loader.exam_students(session.id)
    mine = regs.get(exam.id, set())
    others = [e for e in TimetableEntry.query.filter_by(version_id=version.id, slot_id=target.id).all()]
    for other in others:
        shared = mine & regs.get(other.exam_id, set())
        if shared:
            sample = [s.usn for s in Student.query.filter(Student.id.in_(list(shared)[:5])).all()]
            reasons.append(f"{len(shared)} student(s) also write {other.exam.subject.code} in that slot "
                           f"(e.g. {', '.join(sample)}).")
    if session.max_exams_per_day:
        same_day = [e for e in TimetableEntry.query.filter_by(version_id=version.id).all()
                    if e.slot.exam_date == target.exam_date and e.exam_id != exam.id]
        day_count = Counter()
        for e in same_day:
            for s in regs.get(e.exam_id, set()) & mine:
                day_count[s] += 1
        over = sum(1 for n in day_count.values() if n >= session.max_exams_per_day)
        if over:
            reasons.append(f"{over} student(s) would exceed the limit of {session.max_exams_per_day} exam(s) per day.")
    locked_duties = (InvigilationDuty.query.join(RoomAllocation, RoomAllocation.id == InvigilationDuty.room_allocation_id)
                     .filter(RoomAllocation.version_id == version.id, RoomAllocation.exam_id == exam.id,
                             InvigilationDuty.is_locked.is_(True)).count())
    if locked_duties:
        reasons.append(f"{locked_duties} locked invigilation duty(ies) are attached to this exam. Unlock them first.")
    policy = session.seating_policy
    from ..algorithms.seating_allocation import usable_seats
    rooms = data_loader.room_specs()
    busy_rooms = {a.room_id for a in RoomAllocation.query.filter_by(version_id=version.id, slot_id=target.id).all()}
    free_rooms = [r for r in rooms if r.id not in busy_rooms]
    usable = {r.id: usable_seats(r, policy) for r in rooms}
    alloc, relaxed = room_service.allocate_single_exam(len(mine), free_rooms, usable,
                                                      policy.get("enforcement") == "best_effort")
    if alloc is None and mine:
        reasons.append(f"Rooms insufficient: {len(mine)} seats needed, {sum(usable[r.id] for r in free_rooms)} usable "
                       f"seats free in {len(free_rooms)} room(s) in that slot.")
    if reasons:
        record_run(session, "move_exam", False, f"Move of {exam.subject.code} rejected.", {"reasons": reasons},
                   user=user, timer=timer)
        db.session.commit()
        return Outcome(False, "Move rejected: " + " ".join(reasons), {"reasons": reasons})

    try:
        version, cloned = ensure_editable(version, user, f"Moved {exam.subject.code} to {target.short}")
    except WorkflowError as exc:
        return Outcome(False, str(exc))
    entry = TimetableEntry.query.filter_by(version_id=version.id, exam_id=exam.id).one()
    old_allocs = RoomAllocation.query.filter_by(version_id=version.id, exam_id=exam.id).all()
    for a in old_allocs:
        InvigilationDuty.query.filter_by(room_allocation_id=a.id).delete()
        SeatAllocation.query.filter_by(room_allocation_id=a.id).delete()
        db.session.delete(a)
    db.session.flush()
    entry.slot_id = target.id
    db.session.flush()

    rooms_by_id = {r.id: r for r in rooms}
    new_allocs = []
    for room_id, count in (alloc or []):
        ra = RoomAllocation(version_id=version.id, entry_id=entry.id, exam_id=exam.id, slot_id=target.id,
                            room_id=room_id, allocated_count=count,
                            seat_capacity=rooms_by_id[room_id].capacity if relaxed else usable[room_id],
                            room_capacity=rooms_by_id[room_id].capacity, gap_relaxed=relaxed)
        db.session.add(ra)
        new_allocs.append(ra)
    db.session.flush()
    alloc_dicts = [{"id": a.id, "version_id": version.id, "exam_id": exam.id, "slot_id": target.id,
                    "room_id": a.room_id, "count": a.allocated_count, "relaxed": a.gap_relaxed} for a in new_allocs]
    try:
        studs = list(data_loader.student_specs(mine).values())
        rows, _ = seating_service.seat_exam(exam, studs, alloc_dicts, rooms_by_id, policy)
        if rows:
            db.session.execute(db.insert(SeatAllocation), rows)
    except ValueError as exc:
        return fail(session, "move_exam", f"Seating failed: {exc}", {}, user=user, timer=timer, notify=False)

    # Invigilation for the new rooms only. Faculty already on duty in the target slot are fed
    # to the matcher as fixed (locked) positions, so it can never double-book them. Their
    # existing duties are already part of `load` (current_load counts every duty in the version).
    busy = {(d.room_allocation_id, d.position_no): d.faculty_id
            for d in InvigilationDuty.query.filter_by(version_id=version.id, slot_id=target.id).all()}
    load = invigilation_service.current_load(version.id)
    positions = invigilation_service.build_positions(alloc_dicts, session.invigilator_rules, {exam.id: exam.subject_id},
                                                     {r.id: r.number for r in rooms})
    fixed_positions = [{"key": k, "slot_id": target.id, "subject_id": -1, "room": "", "label": ""} for k in busy]
    inv = allocate_invigilation(positions + fixed_positions, data_loader.faculty_specs(), [target.id],
                                data_loader.unavailable_pairs(session), session.own_subject_policy,
                                locked=busy, initial_load=load)
    if inv["unfilled"]:
        slots_by_id = {s.id: s for s in session.slots}
        return fail(session, "move_exam", f"Move rejected: {len(inv['unfilled'])} invigilation position(s) cannot be "
                    "filled in the target slot.",
                    {"unfilled": invigilation_service.explain_unfilled(inv["unfilled"], slots_by_id),
                     "recommendations": invigilation_service.recommendations(inv["unfilled"])},
                    user=user, timer=timer, notify=False)
    new_keys = {p["key"] for p in positions}
    by_id = {a["id"]: a for a in alloc_dicts}
    rows = invigilation_service.duty_rows(version.id, {k: f for k, f in inv["assignment"].items() if k in new_keys},
                                          by_id)
    if rows:
        db.session.execute(db.insert(InvigilationDuty), rows)
    log_action("exam.move", "Examination", exam.id, {"to_slot": target.id, "version": version.version_no})
    return finalize_modification(version, session, user, timer, "move_exam",
                                 f"{exam.subject.code} moved to {target.display}"
                                 + (f" in new revision v{version.version_no}." if cloned else "."))


# --------------------------------------------------------------------------- locks
def lock_exam(exam, slot_id, user=None):
    slot = db.session.get(ExamSlot, slot_id)
    if slot is None or slot.session_id != exam.session_id:
        return Outcome(False, "Slot does not belong to this session.")
    if exam.duration_min > slot.duration_min:
        return Outcome(False, f"Cannot lock: {exam.duration_min}-min exam does not fit the {slot.duration_min}-min slot.")
    exam.is_locked = True
    exam.locked_slot_id = slot.id
    log_action("exam.lock", "Examination", exam.id, {"slot": slot.id})
    db.session.commit()
    return Outcome(True, f"{exam.subject.code} locked to {slot.display}. Regeneration will keep it there.")


def unlock_exam(exam, user=None):
    exam.is_locked = False
    exam.locked_slot_id = None
    log_action("exam.unlock", "Examination", exam.id)
    db.session.commit()
    return Outcome(True, f"{exam.subject.code} unlocked.")


# --------------------------------------------------------------------------- views
def timetable_grid(version):
    """{slot: [entry...]} plus per-exam student counts for the calendar view."""
    entries = (TimetableEntry.query.filter_by(version_id=version.id)
               .join(ExamSlot, ExamSlot.id == TimetableEntry.slot_id)
               .order_by(ExamSlot.exam_date, ExamSlot.start_time).all())
    counts = {e: len(s) for e, s in data_loader.exam_students(version.session_id).items()}
    by_slot = defaultdict(list)
    for e in entries:
        by_slot[e.slot_id].append(e)
    rooms = defaultdict(list)
    for a in RoomAllocation.query.filter_by(version_id=version.id).all():
        rooms[a.exam_id].append(a.room.room_number)
    return by_slot, counts, rooms
