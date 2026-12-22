"""Independent server-side validation.

``build_snapshot`` reads the persisted schedule straight from the database with its own
queries (it never reuses generator output), then ``clash_detection.validate`` re-checks
every rule. Generation calls this *inside* the open transaction after flushing, so a
schedule that fails is rolled back before anything is committed.
"""
from collections import defaultdict

from ..algorithms import clash_detection
from ..extensions import db
from ..models import (
    Examination, ExamSession, ExamSlot, Faculty, FacultyAvailability, InvigilationDuty, Registration, Room,
    RoomAllocation, ScheduleVersion, SeatAllocation, Student, Subject, TimetableEntry, faculty_subjects,
)
from ..utils.clock import utcnow


def build_snapshot(version):
    session = db.session.get(ExamSession, version.session_id)
    sid = session.id

    exams = {}
    for eid, code, dur, locked, lslot, esid, subj in (
            db.session.query(Examination.id, Subject.code, Examination.duration_min, Examination.is_locked,
                             Examination.locked_slot_id, Examination.session_id, Examination.subject_id)
            .join(Subject, Subject.id == Examination.subject_id).filter(Examination.session_id == sid)):
        exams[eid] = {"code": code, "duration": dur, "locked_slot": lslot if locked else None,
                      "session_id": esid, "subject_id": subj}

    slots = {}
    for s in ExamSlot.query.filter_by(session_id=sid).all():
        slots[s.id] = {"session_id": s.session_id, "day": s.exam_date.toordinal(), "length": s.duration_min,
                       "label": f"{s.exam_date.strftime('%d %b')} {s.start_time.strftime('%H:%M')}"}

    regs = defaultdict(set)
    inactive = 0
    for eid, stid, status in (
            db.session.query(Examination.id, Registration.student_id, Student.status)
            .join(Registration, Registration.subject_id == Examination.subject_id)
            .join(Student, Student.id == Registration.student_id)
            .filter(Examination.session_id == sid)):
        if status == "ACTIVE":
            regs[eid].add(stid)
        else:
            inactive += 1
    for eid in exams:
        regs.setdefault(eid, set())

    # Subjects in the session's scope that have active registrations but no examination record.
    dept_ids = [d.id for d in session.departments]
    sem_ids = [s.id for s in session.semesters]
    orphan = []
    if dept_ids and sem_ids:
        exam_subjects = {e["subject_id"] for e in exams.values()}
        q = (db.session.query(Subject.id, Subject.code, db.func.count(Registration.id))
             .join(Registration, Registration.subject_id == Subject.id)
             .join(Student, Student.id == Registration.student_id)
             .filter(Subject.department_id.in_(dept_ids), Subject.semester_id.in_(sem_ids),
                     Subject.is_active.is_(True), Student.status == "ACTIVE")
             .group_by(Subject.id, Subject.code))
        orphan = [{"code": code, "count": n} for subj_id, code, n in q if subj_id not in exam_subjects]

    entries = [{"id": e.id, "exam_id": e.exam_id, "slot_id": e.slot_id, "session_id": e.session_id,
                "version_session_id": version.session_id}
               for e in TimetableEntry.query.filter_by(version_id=version.id).all()]

    rooms = {r.id: {"number": r.room_number, "capacity": r.capacity, "rows": r.num_rows, "cols": r.num_cols,
                    "active": r.is_active} for r in Room.query.all()}

    allocs = [{"id": a.id, "exam_id": a.exam_id, "slot_id": a.slot_id, "room_id": a.room_id,
               "count": a.allocated_count, "seat_capacity": a.seat_capacity, "relaxed": a.gap_relaxed,
               "entry_id": a.entry_id}
              for a in RoomAllocation.query.filter_by(version_id=version.id).all()]

    seats = [{"id": i, "alloc_id": a, "exam_id": e, "slot_id": s, "room_id": r, "student_id": st, "row": rw,
              "col": c}
             for i, a, e, s, r, st, rw, c in db.session.query(
                 SeatAllocation.id, SeatAllocation.room_allocation_id, SeatAllocation.exam_id,
                 SeatAllocation.slot_id, SeatAllocation.room_id, SeatAllocation.student_id,
                 SeatAllocation.row_no, SeatAllocation.col_no).filter(SeatAllocation.version_id == version.id)]

    duties = [{"id": i, "alloc_id": a, "slot_id": s, "faculty_id": f, "position": p}
              for i, a, s, f, p in db.session.query(
                  InvigilationDuty.id, InvigilationDuty.room_allocation_id, InvigilationDuty.slot_id,
                  InvigilationDuty.faculty_id, InvigilationDuty.position_no)
              .filter(InvigilationDuty.version_id == version.id)]

    fsubj = defaultdict(set)
    for f, s in db.session.execute(db.select(faculty_subjects.c.faculty_id, faculty_subjects.c.subject_id)):
        fsubj[f].add(s)
    faculty = {f.id: {"code": f"{f.faculty_code} {f.name}", "active": f.is_active, "max_duties": f.max_duties,
                      "subject_ids": fsubj.get(f.id, set())} for f in Faculty.query.all()}

    unavailable = set()
    if slots:
        unavailable = {(f, s) for f, s in db.session.query(FacultyAvailability.faculty_id,
                                                          FacultyAvailability.slot_id)
                       .filter(FacultyAvailability.slot_id.in_(list(slots)),
                               FacultyAvailability.is_available.is_(False))}

    names = {}
    ids = {s for v in regs.values() for s in v} | {s["student_id"] for s in seats}
    if ids:
        for i, usn, name in db.session.query(Student.id, Student.usn, Student.name).filter(Student.id.in_(ids)):
            names[i] = f"{usn} ({name})"

    return {
        "session_id": sid, "exams": exams, "slots": slots, "registrations": dict(regs), "entries": entries,
        "rooms": rooms, "room_allocations": allocs, "seats": seats, "duties": duties, "faculty": faculty,
        "unavailable": unavailable, "seating_policy": session.seating_policy,
        "invigilator_rules": session.invigilator_rules, "own_subject_policy": session.own_subject_policy,
        "max_exams_per_day": session.max_exams_per_day, "student_names": names,
        "orphan_registrations": orphan, "inactive_registrations": inactive,
    }


def validate_version(version):
    report = clash_detection.validate(build_snapshot(version))
    report["validated_at"] = utcnow().isoformat(timespec="seconds")
    report["version_no"] = version.version_no
    return report


def latest_for_session(session_id):
    return (ScheduleVersion.query.filter_by(session_id=session_id)
            .order_by(ScheduleVersion.version_no.desc()).first())
