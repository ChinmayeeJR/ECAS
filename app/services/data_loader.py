"""Convert database records into the plain structures consumed by the algorithms."""
from collections import defaultdict
from dataclasses import dataclass, field

from ..algorithms.seating_allocation import usable_seats
from ..algorithms.types import ExamSpec, FacultySpec, RoomSpec, SlotSpec, StudentSpec
from ..extensions import db
from ..models import (
    Department, Examination, Faculty, FacultyAvailability, ExamSlot, Registration, Room, Student, Subject,
    faculty_subjects,
)


def minutes(t):
    return t.hour * 60 + t.minute


def slot_specs(session):
    slots = sorted(session.slots, key=lambda s: (s.exam_date, s.start_time))
    return [SlotSpec(id=s.id, order=i, day=s.exam_date.toordinal(), start=minutes(s.start_time),
                     end=minutes(s.end_time)) for i, s in enumerate(slots)]


def room_specs(active_only=True):
    q = Room.query
    if active_only:
        q = q.filter(Room.is_active.is_(True), Room.is_available.is_(True))
    return [RoomSpec(id=r.id, number=r.room_number, capacity=r.capacity, rows=r.num_rows, cols=r.num_cols,
                     floor=r.floor, building=r.building) for r in q.order_by(Room.room_number).all()]


def exam_students(session_id):
    """{exam_id: set(active student ids registered for the exam's subject)}"""
    rows = (db.session.query(Examination.id, Registration.student_id)
            .join(Registration, Registration.subject_id == Examination.subject_id)
            .join(Student, Student.id == Registration.student_id)
            .filter(Examination.session_id == session_id, Student.status == "ACTIVE").all())
    result = defaultdict(set)
    for exam_id, sid in rows:
        result[exam_id].add(sid)
    return result


def student_specs(student_ids):
    if not student_ids:
        return {}
    rows = (db.session.query(Student.id, Student.usn, Department.code, Student.section)
            .join(Department, Department.id == Student.department_id)
            .filter(Student.id.in_(list(student_ids))).all())
    return {sid: StudentSpec(id=sid, usn=usn, group=(dept, section or "")) for sid, usn, dept, section in rows}


def faculty_specs():
    subj = defaultdict(set)
    for fid, sid in db.session.execute(db.select(faculty_subjects.c.faculty_id, faculty_subjects.c.subject_id)):
        subj[fid].add(sid)
    return [FacultySpec(id=f.id, code=f.faculty_code, name=f.name, max_duties=f.max_duties, active=f.is_active,
                        department_id=f.department_id, subject_ids=frozenset(subj.get(f.id, ())))
            for f in Faculty.query.order_by(Faculty.faculty_code).all()]


def unavailable_pairs(session):
    slot_ids = [s.id for s in session.slots]
    if not slot_ids:
        return set()
    rows = (db.session.query(FacultyAvailability.faculty_id, FacultyAvailability.slot_id)
            .filter(FacultyAvailability.slot_id.in_(slot_ids), FacultyAvailability.is_available.is_(False)).all())
    return {(f, s) for f, s in rows}


@dataclass
class SessionInputs:
    session: object
    exams: list = field(default_factory=list)            # Examination rows
    exam_specs: list = field(default_factory=list)
    slots: list = field(default_factory=list)            # SlotSpec
    rooms: list = field(default_factory=list)            # RoomSpec
    room_usable: dict = field(default_factory=dict)      # room_id -> usable seats under policy
    students: dict = field(default_factory=dict)         # student_id -> StudentSpec
    registrations: dict = field(default_factory=dict)    # exam_id -> set(student ids)
    faculty: list = field(default_factory=list)
    unavailable: set = field(default_factory=set)
    policy: dict = field(default_factory=dict)


def load_session_inputs(session):
    exams = (Examination.query.join(Subject).filter(Examination.session_id == session.id)
             .order_by(Subject.code).all())
    regs = exam_students(session.id)
    specs = [ExamSpec(id=e.id, code=e.subject.code, name=e.subject.name, duration=e.duration_min,
                      students=frozenset(regs.get(e.id, set())),
                      locked_slot=e.locked_slot_id if e.is_locked else None,
                      subject_id=e.subject_id, department_id=e.subject.department_id) for e in exams]
    policy = session.seating_policy
    rooms = room_specs()
    all_students = set().union(*regs.values()) if regs else set()
    return SessionInputs(
        session=session, exams=exams, exam_specs=specs, slots=slot_specs(session), rooms=rooms,
        room_usable={r.id: usable_seats(r, policy) for r in rooms}, students=student_specs(all_students),
        registrations={e.id: regs.get(e.id, set()) for e in exams}, faculty=faculty_specs(),
        unavailable=unavailable_pairs(session), policy=policy,
    )


def slot_label(slot):
    return f"{slot.exam_date.strftime('%d %b')} {slot.start_time.strftime('%H:%M')}"


def slot_map(session):
    return {s.id: s for s in ExamSlot.query.filter_by(session_id=session.id).all()}
