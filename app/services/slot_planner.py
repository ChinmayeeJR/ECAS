"""Automatic exam-day planner.

Given a session (date window, daily limit, departments, semesters) this works out how
many exam days are needed from the actual registrations and creates the slots, so the
admin no longer types them in by hand.

Needed days = the larger of
  * slots required (DSATUR colour count of the conflict graph) / slots per day, and
  * most exams any one student takes / the session's max_exams_per_day,
plus a few spare days. Readiness and the generator still validate the final result.
"""
import math
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from ..extensions import db
from ..models import ExamSlot, Registration, Student, Subject

# label, start, end. Used for the first N entries when slots_per_day = N.
DEFAULT_WINDOWS = (("FN", time(10, 0), time(13, 0)), ("AN", time(14, 0), time(17, 0)))


def _dsatur_colour_count(adj):
    """Number of colours DSATUR needs for the conflict graph (adjacency: node -> set)."""
    if not adj:
        return 0
    colour = {}
    sat = {n: set() for n in adj}
    while len(colour) < len(adj):
        node = max((n for n in adj if n not in colour), key=lambda n: (len(sat[n]), len(adj[n])))
        used = {colour[m] for m in adj[node] if m in colour}
        c = 0
        while c in used:
            c += 1
        colour[node] = c
        for m in adj[node]:
            sat[m].add(c)
    return max(colour.values()) + 1


def analyse_session(session):
    """Facts about the session's exams, from the database."""
    dept_ids = [d.id for d in session.departments]
    sem_ids = [s.id for s in session.semesters]
    rows = (
        db.session.query(Registration.student_id, Registration.subject_id, Subject.exam_duration_min)
        .join(Subject, Subject.id == Registration.subject_id)
        .join(Student, Student.id == Registration.student_id)
        .filter(Subject.department_id.in_(dept_ids), Subject.semester_id.in_(sem_ids),
                Subject.is_active.is_(True), Student.status == "ACTIVE")
        .all()
    )
    by_student, duration = defaultdict(set), {}
    for student_id, subject_id, dur in rows:
        by_student[student_id].add(subject_id)
        duration[subject_id] = dur
    adj = {sid: set() for sid in duration}
    for subjects in by_student.values():
        for a in subjects:
            adj[a] |= subjects - {a}
    return {
        "exams": len(duration),
        "students": len(by_student),
        "max_exams_per_student": max((len(s) for s in by_student.values()), default=0),
        "slots_needed": _dsatur_colour_count(adj),
        "longest_exam_min": max(duration.values(), default=0),
    }


def _candidate_days(start, end, skip_weekdays, skip_dates):
    day = start
    while day <= end:
        if day.weekday() not in skip_weekdays and day not in skip_dates:
            yield day
        day += timedelta(days=1)


def plan_slots(session, slots_per_day=1, windows=None, skip_weekdays=(6,), skip_dates=(), spare_days=1):
    """Dry run: returns the plan (days and slots) without touching the database.

    skip_weekdays uses Python numbering (Monday=0 ... Sunday=6); Sunday is skipped by default.
    """
    windows = list(windows or DEFAULT_WINDOWS)[:slots_per_day]
    if len(windows) < slots_per_day:
        raise ValueError(f"Only {len(windows)} time windows are defined; need {slots_per_day}.")
    facts = analyse_session(session)
    if not facts["exams"]:
        raise ValueError("No exams found: check the session's departments and semesters and the registrations.")

    for label, start, end in windows:
        minutes = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
        if minutes < facts["longest_exam_min"]:
            raise ValueError(
                f"Window {label} is {minutes} min but the longest exam is {facts['longest_exam_min']} min."
            )

    limit = session.max_exams_per_day
    days_for_slots = math.ceil(facts["slots_needed"] / slots_per_day)
    days_for_limit = math.ceil(facts["max_exams_per_student"] / limit) if limit > 0 else 1
    days_needed = max(days_for_slots, days_for_limit)
    days_to_use = days_needed + max(0, spare_days)

    available = list(_candidate_days(session.start_date, session.end_date, set(skip_weekdays), set(skip_dates)))
    if len(available) < days_needed:
        raise ValueError(
            f"Needs at least {days_needed} exam days but only {len(available)} are available between "
            f"{session.start_date} and {session.end_date}. Extend the end date or raise the daily limit."
        )
    chosen = available[:days_to_use]  # if fewer than requested, use all available (spares are optional)
    slots = [(d, label, start, end) for d in chosen for label, start, end in windows]
    return {**facts, "days_needed": days_needed, "days_used": len(chosen), "spare_days": len(chosen) - days_needed,
            "slots": slots}


def create_slots(session, replace_existing=False, **plan_kwargs):
    """Create the planned slots on the session. Caller commits. Returns the plan."""
    plan = plan_slots(session, **plan_kwargs)
    if replace_existing:
        if session.versions:
            raise ValueError("A schedule was already generated; deleting slots would remove it. "
                             "Create a new revision instead.")
        for slot in list(session.slots):
            db.session.delete(slot)
        db.session.flush()
    existing = {(s.exam_date, s.start_time) for s in session.slots}
    created = 0
    for d, label, start, end in plan["slots"]:
        if (d, start) in existing:
            continue
        db.session.add(ExamSlot(session_id=session.id, exam_date=d, start_time=start, end_time=end, label=label))
        created += 1
    plan["created"] = created
    return plan
