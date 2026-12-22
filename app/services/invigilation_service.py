"""Invigilation service: positions, allocation runs, manual replacement and locks."""
from collections import Counter

from ..algorithms.invigilation_allocation import allocate_invigilation, required_invigilators
from ..extensions import db
from ..models import (
    ExamSlot, Faculty, FacultyAvailability, InvigilationDuty, Room, RoomAllocation, faculty_subjects,
)
from . import data_loader
from .common import Outcome, Timer, fail
from ..utils.audit import log_action


def build_positions(allocs, rules, subject_of_exam, room_number):
    """allocs: list of dicts with id, exam_id, slot_id, room_id, count. Keys: (alloc_id, position_no)."""
    positions = []
    for a in allocs:
        for k in range(1, required_invigilators(a["count"], rules) + 1):
            positions.append({"key": (a["id"], k), "slot_id": a["slot_id"], "subject_id": subject_of_exam[a["exam_id"]],
                              "room": room_number[a["room_id"]], "label": f"Room {room_number[a['room_id']]} #{k}"})
    return positions


def recommendations(unfilled):
    recs = set()
    for u in unfilled:
        ex = u["excluded"]
        if ex["duty_limit"]:
            recs.add(f"Raise the maximum duty limit of faculty such as {', '.join(ex['duty_limit'][:4])}.")
        if ex["unavailable"]:
            recs.add("Review availability: some faculty marked unavailable in this slot could be released.")
        if ex["subject_restricted"]:
            recs.add("Set the own-subject policy to 'allow' or add faculty who do not teach the subject.")
        recs.add("Add active faculty members or reduce invigilators-per-room in the session settings.")
    return sorted(recs)


def explain_unfilled(unfilled, slots):
    out = []
    for u in unfilled:
        s = slots.get(u["slot_id"])
        out.append({**u, "slot": s.display if s else u["slot_id"]})
    return out


def run_for_version(version, session, allocs, keep_locked=None, initial_load=None):
    """Run the matching for given allocation dicts. Returns algorithm result."""
    subject_of_exam = {e.id: e.subject_id for e in session.examinations}
    room_number = {r.id: r.room_number for r in Room.query.all()}
    positions = build_positions(allocs, session.invigilator_rules, subject_of_exam, room_number)
    slot_order = [s.id for s in data_loader.slot_specs(session)]
    return allocate_invigilation(
        positions, data_loader.faculty_specs(), slot_order, data_loader.unavailable_pairs(session),
        session.own_subject_policy, locked=keep_locked or {}, initial_load=initial_load or {},
    )


def duty_rows(version_id, assignment, allocs_by_id, locked_keys=()):
    rows = []
    for (alloc_id, pos), fid in sorted(assignment.items()):
        rows.append({"version_id": version_id, "room_allocation_id": alloc_id,
                     "slot_id": allocs_by_id[alloc_id]["slot_id"], "faculty_id": fid, "position_no": pos,
                     "is_locked": (alloc_id, pos) in locked_keys})
    return rows


def alloc_dicts(version_id):
    return [{"id": a.id, "exam_id": a.exam_id, "slot_id": a.slot_id, "room_id": a.room_id, "count": a.allocated_count}
            for a in RoomAllocation.query.filter_by(version_id=version_id).all()]


def regenerate(version, user=None):
    """Regenerate all unlocked duties of an editable version, keeping locked ones."""
    from .workflow_service import ensure_editable, finalize_modification
    timer = Timer()
    session = version.session
    version, cloned = ensure_editable(version, user, "Invigilation regenerated")
    locked = {(d.room_allocation_id, d.position_no): d.faculty_id
              for d in InvigilationDuty.query.filter_by(version_id=version.id, is_locked=True)}
    InvigilationDuty.query.filter_by(version_id=version.id, is_locked=False).delete()
    allocs = alloc_dicts(version.id)
    result = run_for_version(version, session, allocs, keep_locked=locked,
                             initial_load=Counter(locked.values()))
    if result["unfilled"]:
        slots = {s.id: s for s in session.slots}
        return fail(session, "invigilation", f"{len(result['unfilled'])} invigilation position(s) could not be filled.",
                    {"stage": "invigilation", "unfilled": explain_unfilled(result["unfilled"], slots),
                     "recommendations": recommendations(result["unfilled"])}, user=user, timer=timer)
    by_id = {a["id"]: a for a in allocs}
    new = {k: f for k, f in result["assignment"].items() if k not in locked}
    rows = duty_rows(version.id, new, by_id)
    if rows:
        db.session.execute(db.insert(InvigilationDuty), rows)
    return finalize_modification(version, session, user, timer, "invigilation",
                                 f"Invigilation regenerated ({len(rows)} duties, {len(locked)} locked kept).",
                                 extra={"stats": result["stats"]})


def eligibility_problems(duty, faculty, session, version_id):
    """Reasons why `faculty` cannot take `duty` (empty list => eligible)."""
    problems = []
    if not faculty.is_active:
        problems.append(f"{faculty.name} is inactive.")
    avail = FacultyAvailability.query.filter_by(faculty_id=faculty.id, slot_id=duty.slot_id).first()
    if avail and not avail.is_available:
        problems.append(f"{faculty.name} is marked unavailable for this slot ({avail.reason or 'no reason'}).")
    clash = InvigilationDuty.query.filter(InvigilationDuty.version_id == version_id,
                                          InvigilationDuty.slot_id == duty.slot_id,
                                          InvigilationDuty.faculty_id == faculty.id,
                                          InvigilationDuty.id != duty.id).first()
    if clash:
        problems.append(f"{faculty.name} already invigilates room {clash.room_allocation.room.room_number} "
                        "in this slot.")
    load = InvigilationDuty.query.filter(InvigilationDuty.version_id == version_id,
                                         InvigilationDuty.faculty_id == faculty.id,
                                         InvigilationDuty.id != duty.id).count()
    if load >= faculty.max_duties:
        problems.append(f"{faculty.name} already has {load} duties (limit {faculty.max_duties}).")
    if session.own_subject_policy == "disallow":
        subject_id = duty.room_allocation.exam.subject_id
        teaches = db.session.execute(db.select(faculty_subjects).where(
            faculty_subjects.c.faculty_id == faculty.id, faculty_subjects.c.subject_id == subject_id)).first()
        if teaches:
            problems.append(f"{faculty.name} teaches this subject and the own-subject policy disallows it.")
    return problems


def replace_duty(version, duty_id, faculty_id, user=None, lock=False):
    from .workflow_service import ensure_editable, finalize_modification, map_duty
    timer = Timer()
    session = version.session
    duty = db.session.get(InvigilationDuty, duty_id)
    faculty = db.session.get(Faculty, faculty_id)
    if duty is None or duty.version_id != version.id or faculty is None:
        return Outcome(False, "Duty or faculty not found in this version.")
    if duty.faculty_id == faculty.id:
        return Outcome(False, f"{faculty.name} already holds this duty.")
    version, cloned = ensure_editable(version, user, f"Duty replaced with {faculty.faculty_code}")
    if cloned:
        duty = map_duty(duty, version)
    problems = eligibility_problems(duty, faculty, session, version.id)
    if problems:
        return fail(session, "duty_replace", "Replacement rejected: " + " ".join(problems),
                    {"problems": problems}, user=user, timer=timer, notify=False)
    old = duty.faculty_id
    duty.faculty_id = faculty.id
    duty.is_locked = lock or duty.is_locked
    log_action("duty.replace", "InvigilationDuty", duty.id, {"from": old, "to": faculty.id})
    return finalize_modification(version, session, user, timer, "duty_replace",
                                 f"Duty in room {duty.room_allocation.room.room_number} reassigned to {faculty.name}.")


def toggle_lock(duty_id, user=None):
    duty = db.session.get(InvigilationDuty, duty_id)
    if duty is None:
        return Outcome(False, "Duty not found.")
    duty.is_locked = not duty.is_locked
    log_action("duty.lock" if duty.is_locked else "duty.unlock", "InvigilationDuty", duty.id)
    db.session.commit()
    return Outcome(True, "Duty locked." if duty.is_locked else "Duty unlocked.")


def eligible_faculty(duty, session, version_id):
    out = []
    for f in Faculty.query.filter_by(is_active=True).order_by(Faculty.faculty_code).all():
        problems = eligibility_problems(duty, f, session, version_id)
        load = InvigilationDuty.query.filter_by(version_id=version_id, faculty_id=f.id).count()
        out.append({"faculty": f, "ok": not problems and f.id != duty.faculty_id, "problems": problems,
                    "load": load})
    out.sort(key=lambda x: (not x["ok"], x["load"], x["faculty"].faculty_code))
    return out


def workload(version_id):
    rows = (db.session.query(Faculty, db.func.count(InvigilationDuty.id))
            .outerjoin(InvigilationDuty, db.and_(InvigilationDuty.faculty_id == Faculty.id,
                                                 InvigilationDuty.version_id == version_id))
            .group_by(Faculty.id).order_by(Faculty.faculty_code).all())
    return [{"faculty": f, "duties": n, "max": f.max_duties,
             "pct": round(100 * n / f.max_duties, 1) if f.max_duties else 0} for f, n in rows]


def duties_for_version(version_id, faculty_id=None):
    q = (InvigilationDuty.query.filter_by(version_id=version_id)
         .join(ExamSlot, ExamSlot.id == InvigilationDuty.slot_id)
         .join(RoomAllocation, RoomAllocation.id == InvigilationDuty.room_allocation_id)
         .join(Room, Room.id == RoomAllocation.room_id))
    if faculty_id:
        q = q.filter(InvigilationDuty.faculty_id == faculty_id)
    return q.order_by(ExamSlot.exam_date, ExamSlot.start_time, Room.room_number, InvigilationDuty.position_no).all()


def current_load(version_id):
    return Counter(f for (f,) in db.session.query(InvigilationDuty.faculty_id).filter_by(version_id=version_id))
