"""Dashboard analytics, computed live from the database."""
from collections import Counter
from datetime import date

from ..extensions import db
from ..models import (
    AuditLog, Department, Examination, ExamSession, ExamSlot, Faculty, GenerationRun, InvigilationDuty, Notification,
    Room, RoomAllocation, ScheduleVersion, Student, Subject, TimetableEntry,
)
from . import invigilation_service, room_service


def reference_version(session):
    """The version dashboards report on: published if any, else the latest."""
    return session.published_version or session.latest_version


def admin_dashboard(user):
    sessions = ExamSession.query.order_by(ExamSession.start_date.desc()).all()
    stats = {
        "students": Student.query.filter_by(status="ACTIVE").count(),
        "faculty": Faculty.query.filter_by(is_active=True).count(),
        "departments": Department.query.filter_by(is_active=True).count(),
        "subjects": Subject.query.filter_by(is_active=True).count(),
        "sessions": len(sessions),
        "rooms": Room.query.filter_by(is_active=True).count(),
        "scheduled_exams": 0, "duties": 0,
    }
    focus = None
    for s in sessions:
        v = reference_version(s)
        if v:
            stats["scheduled_exams"] += TimetableEntry.query.filter_by(version_id=v.id).count()
            stats["duties"] += InvigilationDuty.query.filter_by(version_id=v.id).count()
            if focus is None:
                focus = (s, v)

    session_status = [{"session": s, "status": s.status, "version": reference_version(s),
                       "exams": len(s.examinations), "slots": len(s.slots)} for s in sessions]

    upcoming = []
    for s in sessions:
        v = reference_version(s)
        if not v:
            continue
        rows = (db.session.query(TimetableEntry, ExamSlot, Subject)
                .join(ExamSlot, ExamSlot.id == TimetableEntry.slot_id)
                .join(Examination, Examination.id == TimetableEntry.exam_id)
                .join(Subject, Subject.id == Examination.subject_id)
                .filter(TimetableEntry.version_id == v.id, ExamSlot.exam_date >= date.today())
                .order_by(ExamSlot.exam_date, ExamSlot.start_time, Subject.code).limit(8).all())
        upcoming += [{"session": s, "slot": slot, "subject": subj, "status": v.status} for _, slot, subj in rows]
    upcoming = sorted(upcoming, key=lambda x: (x["slot"].exam_date, x["slot"].start_time))[:8]

    recent_versions = ScheduleVersion.query.order_by(ScheduleVersion.created_at.desc()).limit(6).all()
    recent_runs = GenerationRun.query.order_by(GenerationRun.created_at.desc()).limit(6).all()

    util, workload, validation = [], [], None
    if focus:
        s, v = focus
        util = room_service.utilization(v.id)
        workload = [w for w in invigilation_service.workload(v.id) if w["faculty"].is_active]
        validation = v.validation

    # rooms / faculty free in the next upcoming slot of the focus session
    available_rooms = Room.query.filter_by(is_active=True, is_available=True).count()
    next_slot_info = None
    if focus:
        s, v = focus
        nxt = (ExamSlot.query.filter(ExamSlot.session_id == s.id, ExamSlot.exam_date >= date.today())
               .order_by(ExamSlot.exam_date, ExamSlot.start_time).first())
        if nxt:
            busy_rooms = RoomAllocation.query.filter_by(version_id=v.id, slot_id=nxt.id).count()
            busy_fac = InvigilationDuty.query.filter_by(version_id=v.id, slot_id=nxt.id).count()
            next_slot_info = {"slot": nxt, "free_rooms": available_rooms - busy_rooms,
                              "free_faculty": stats["faculty"] - busy_fac}

    dept_counts = Counter(d for (d,) in db.session.query(Department.code).join(
        Student, Student.department_id == Department.id).filter(Student.status == "ACTIVE"))

    return {
        "stats": stats, "session_status": session_status, "upcoming": upcoming, "recent_versions": recent_versions,
        "recent_runs": recent_runs, "utilization": util, "workload": workload, "validation": validation,
        "focus": focus, "available_rooms": available_rooms, "next_slot": next_slot_info,
        "activities": AuditLog.query.order_by(AuditLog.created_at.desc()).limit(8).all(),
        "alerts": Notification.query.filter_by(user_id=user.id, is_read=False)
        .order_by(Notification.created_at.desc()).limit(5).all(),
        "dept_counts": dict(sorted(dept_counts.items())),
    }
