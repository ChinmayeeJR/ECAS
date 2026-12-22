"""Schedule lifecycle: DRAFT -> GENERATED -> VALIDATED -> APPROVED -> PUBLISHED.

* Every modification is validated inside its transaction; failures roll back completely.
* APPROVED / PUBLISHED versions are never edited in place: a modification first clones them
  into a new revision (parent_version_id links the history), which must be re-validated,
  re-approved and re-published. The live published schedule stays untouched until then.
* Approval and publication re-run the independent validator server-side, so a schedule
  that became invalid (e.g. a faculty member later marked unavailable) can never be
  approved or published.
"""
import json

from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import (
    InvigilationDuty, RoomAllocation, ScheduleVersion, SeatAllocation, TimetableEntry,
)
from ..utils.audit import log_action
from ..utils.notify import notify_faculty, notify_role, notify_students
from .common import Outcome, Timer, fail, next_version_no, record_run, supersede_older
from .validation_service import validate_version
from ..utils.clock import utcnow


class WorkflowError(Exception):
    pass


def latest_version(session_id):
    return (ScheduleVersion.query.filter_by(session_id=session_id)
            .order_by(ScheduleVersion.version_no.desc()).first())


def clone_version(version, user, summary):
    new = ScheduleVersion(session_id=version.session_id, version_no=next_version_no(version.session_id),
                          status="GENERATED", parent_version_id=version.id,
                          strategy_requested=version.strategy_requested, strategy_used=version.strategy_used,
                          change_summary=summary[:300], created_by_id=user.id if user else None,
                          stats_json=version.stats_json)
    db.session.add(new)
    db.session.flush()
    entry_map = {}
    for e in TimetableEntry.query.filter_by(version_id=version.id).all():
        ne = TimetableEntry(version_id=new.id, session_id=e.session_id, exam_id=e.exam_id, slot_id=e.slot_id,
                            is_locked=e.is_locked)
        db.session.add(ne)
        entry_map[e.id] = ne
    db.session.flush()
    alloc_map = {}
    for a in RoomAllocation.query.filter_by(version_id=version.id).all():
        na = RoomAllocation(version_id=new.id, entry_id=entry_map[a.entry_id].id, exam_id=a.exam_id, slot_id=a.slot_id,
                            room_id=a.room_id, allocated_count=a.allocated_count, seat_capacity=a.seat_capacity,
                            room_capacity=a.room_capacity, gap_relaxed=a.gap_relaxed)
        db.session.add(na)
        alloc_map[a.id] = na
    db.session.flush()
    seat_rows = [{"version_id": new.id, "room_allocation_id": alloc_map[s.room_allocation_id].id, "exam_id": s.exam_id,
                  "subject_id": s.subject_id, "slot_id": s.slot_id, "room_id": s.room_id, "student_id": s.student_id,
                  "row_no": s.row_no, "col_no": s.col_no, "seat_no": s.seat_no, "seat_label": s.seat_label}
                 for s in SeatAllocation.query.filter_by(version_id=version.id).all()]
    if seat_rows:
        db.session.execute(db.insert(SeatAllocation), seat_rows)
    duty_rows = [{"version_id": new.id, "room_allocation_id": alloc_map[d.room_allocation_id].id,
                  "slot_id": d.slot_id, "faculty_id": d.faculty_id, "position_no": d.position_no,
                  "is_locked": d.is_locked}
                 for d in InvigilationDuty.query.filter_by(version_id=version.id).all()]
    if duty_rows:
        db.session.execute(db.insert(InvigilationDuty), duty_rows)
    db.session.flush()
    log_action("version.revision", "ScheduleVersion", new.id, {"parent": version.id, "summary": summary})
    return new


def ensure_editable(version, user, summary):
    """Return (editable_version, cloned?). Approved/published versions are cloned into a revision."""
    latest = latest_version(version.session_id)
    if version.status == "SUPERSEDED":
        raise WorkflowError("Superseded versions are read-only history.")
    if version.status in ("APPROVED", "PUBLISHED"):
        if latest.id != version.id and latest.status in ("GENERATED", "VALIDATED"):
            raise WorkflowError(f"A newer working revision (v{latest.version_no}) already exists; edit that one.")
        return clone_version(version, user, summary), True
    if latest.id != version.id:
        raise WorkflowError("Only the latest version can be modified.")
    return version, False


def map_duty(old_duty, new_version):
    old_alloc = old_duty.room_allocation
    new_alloc = RoomAllocation.query.filter_by(version_id=new_version.id, exam_id=old_alloc.exam_id,
                                               slot_id=old_alloc.slot_id, room_id=old_alloc.room_id).one()
    return InvigilationDuty.query.filter_by(version_id=new_version.id, room_allocation_id=new_alloc.id,
                                            position_no=old_duty.position_no).one()


def finalize_modification(version, session, user, timer, run_type, message, extra=None):
    """Flush, validate independently, then commit or roll back the whole modification."""
    try:
        db.session.flush()
    except IntegrityError as exc:
        return fail(session, run_type, "Database constraint rejected the change: " + _constraint(exc),
                    {"stage": "database"}, user=user, timer=timer)
    report = validate_version(version)
    if not report["valid"]:
        return fail(session, run_type, f"Change rejected: validation found {report['total_violations']} violation(s).",
                    {"stage": "validation", "validation": report}, user=user, timer=timer)
    version.status = "VALIDATED"
    version.validation_json = json.dumps(report)
    version.validated_at = utcnow()
    supersede_older(session.id, version.id)
    run = record_run(session, run_type, True, message, {"validation": report, **(extra or {})}, user=user,
                     version=version, timer=timer)
    log_action(f"{run_type}.success", "ScheduleVersion", version.id, {"message": message})
    db.session.commit()
    return Outcome(True, message, {"validation": report}, version, run)


def _constraint(exc):
    text = str(exc.orig) if getattr(exc, "orig", None) else str(exc)
    return text.split("\n")[0][:300]


def revalidate(version, user=None):
    """Re-run validation for display; stores the report on the version (no status change if valid)."""
    report = validate_version(version)
    version.validation_json = json.dumps(report)
    if not report["valid"] and version.status in ("VALIDATED", "APPROVED"):
        version.status = "GENERATED"
        notify_role("admin", f"Validation failed – {version.session.name} v{version.version_no}",
                    f"{report['total_violations']} violation(s) found on re-validation.", "danger",
                    link=f"/admin/versions/{version.id}/validation")
    log_action("version.validate", "ScheduleVersion", version.id, {"valid": report["valid"]})
    db.session.commit()
    return report


def approve(version, user):
    timer = Timer()
    session = version.session
    latest = latest_version(session.id)
    if latest.id != version.id:
        return Outcome(False, "Only the latest version can be approved.")
    if version.status != "VALIDATED":
        return Outcome(False, f"Only VALIDATED versions can be approved (current status: {version.status}).")
    report = validate_version(version)
    if not report["valid"]:
        version.status = "GENERATED"
        version.validation_json = json.dumps(report)
        record_run(session, "approve", False, "Approval refused: schedule no longer passes validation.",
                   {"validation": report}, user=user, version=version, timer=timer)
        notify_role("admin", f"Approval refused – {session.name}",
                    f"Version {version.version_no} failed re-validation with {report['total_violations']} violation(s).",
                    "danger", link=f"/admin/versions/{version.id}/validation")
        db.session.commit()
        return Outcome(False, "Approval refused: the schedule no longer passes validation.", {"validation": report})
    version.status = "APPROVED"
    version.validation_json = json.dumps(report)
    version.approved_at = utcnow()
    version.approved_by_id = user.id if user else None
    record_run(session, "approve", True, f"Version {version.version_no} approved.", {}, user=user, version=version,
               timer=timer)
    log_action("version.approve", "ScheduleVersion", version.id)
    db.session.commit()
    return Outcome(True, f"Version {version.version_no} approved.", version=version)


def publish(version, user):
    timer = Timer()
    session = version.session
    if version.status != "APPROVED":
        return Outcome(False, f"Only APPROVED versions can be published (current status: {version.status}).")
    report = validate_version(version)
    if not report["valid"]:
        version.status = "GENERATED"
        version.validation_json = json.dumps(report)
        record_run(session, "publish", False, "Publication refused: schedule no longer passes validation.",
                   {"validation": report}, user=user, version=version, timer=timer)
        notify_role("admin", f"Publication refused – {session.name}",
                    f"Version {version.version_no} failed validation before publishing.", "danger",
                    link=f"/admin/versions/{version.id}/validation")
        db.session.commit()
        return Outcome(False, "Publication refused: the schedule no longer passes validation.", {"validation": report})
    previous = ScheduleVersion.query.filter_by(session_id=session.id, status="PUBLISHED").first()
    if previous:
        previous.status = "SUPERSEDED"
        db.session.flush()  # free the one-published-per-session unique index first
    version.status = "PUBLISHED"
    version.validation_json = json.dumps(report)
    version.published_at = utcnow()
    version.published_by_id = user.id if user else None
    db.session.flush()
    counts = _notify_publication(session, version, previous)
    record_run(session, "publish", True, f"Version {version.version_no} published.", {"notifications": counts},
               user=user, version=version, timer=timer)
    log_action("version.publish", "ScheduleVersion", version.id, counts)
    db.session.commit()
    return Outcome(True, f"Version {version.version_no} published. Notified {counts['students']} students and "
                         f"{counts['faculty']} faculty.", version=version)


def _seat_map(version_id):
    return {(s, e): (sl, r, lbl) for s, e, sl, r, lbl in db.session.query(
        SeatAllocation.student_id, SeatAllocation.exam_id, SeatAllocation.slot_id, SeatAllocation.room_id,
        SeatAllocation.seat_label).filter(SeatAllocation.version_id == version_id)}


def _duty_map(version_id):
    out = {}
    for f, sl, room in (db.session.query(InvigilationDuty.faculty_id, InvigilationDuty.slot_id, RoomAllocation.room_id)
                        .join(RoomAllocation, RoomAllocation.id == InvigilationDuty.room_allocation_id)
                        .filter(InvigilationDuty.version_id == version_id)):
        out.setdefault(f, set()).add((sl, room))
    return out


def _notify_publication(session, version, previous):
    new_seats = _seat_map(version.id)
    new_duties = _duty_map(version.id)
    students = {s for s, _ in new_seats}
    link_s, link_f = "/student/timetable", "/faculty/duties"
    if previous is None:
        notify_students(students, f"Timetable published – {session.name}",
                        "Your examination timetable is now available.", "success", link_s)
        notify_students(students, f"Seating arrangement published – {session.name}",
                        "Your room and seat numbers are now available. Download your hall ticket.", "info",
                        "/student/seating")
        notify_faculty(new_duties.keys(), f"Invigilation duties assigned – {session.name}",
                       "Your invigilation duties have been published.", "info", link_f)
        return {"students": len(students), "faculty": len(new_duties)}

    old_seats = _seat_map(previous.id)
    old_duties = _duty_map(previous.id)
    time_changed, room_changed, new_students = set(), set(), set()
    for key, (slot, room, label) in new_seats.items():
        old = old_seats.get(key)
        if old is None:
            new_students.add(key[0])
        elif old[0] != slot:
            time_changed.add(key[0])
        elif (old[1], old[2]) != (room, label):
            room_changed.add(key[0])
    notify_students(new_students - time_changed, f"Timetable published – {session.name}",
                    "Your examination timetable is now available.", "success", link_s)
    notify_students(time_changed, f"Examination timings changed – {session.name}",
                    "One or more of your examinations moved to a different date or time. Please review your timetable.",
                    "warning", link_s)
    notify_students(room_changed - time_changed, f"Room allocation changed – {session.name}",
                    "Your examination room or seat has changed. Please review your seating details.", "warning",
                    "/student/seating")
    changed_fac = {f for f in set(new_duties) | set(old_duties) if new_duties.get(f) != old_duties.get(f)}
    assigned = {f for f in new_duties if f not in old_duties}
    notify_faculty(assigned, f"Invigilation duties assigned – {session.name}",
                   "Your invigilation duties have been published.", "info", link_f)
    notify_faculty(changed_fac - assigned, f"Duty assignments changed – {session.name}",
                   "Your invigilation duties were updated in the newly published schedule.", "warning", link_f)
    if time_changed:
        notify_faculty(set(new_duties) - changed_fac, f"Examination schedule changed – {session.name}",
                       "The examination timetable was revised. Your own duties are unchanged.", "info", link_f)
    return {"students": len(new_students | time_changed | room_changed), "faculty": len(changed_fac)}
