"""Deliberately corrupt generator output and prove that nothing is persisted (rollback)
and that the previously approved / published schedule is preserved."""
from app.algorithms import invigilation_allocation, timetable_scheduler
from app.extensions import db
from app.models import (
    FacultyAvailability, GenerationRun, InvigilationDuty, RoomAllocation, ScheduleVersion, SeatAllocation, TimetableEntry,
)
from app.services import invigilation_service, timetable_service, workflow_service


def counts():
    return (ScheduleVersion.query.count(), TimetableEntry.query.count(), RoomAllocation.query.count(),
            SeatAllocation.query.count(), InvigilationDuty.query.count())


def test_clashing_timetable_is_rolled_back(app, s1, admin, monkeypatch):
    real = timetable_scheduler.schedule

    def buggy(*a, **kw):
        res = real(*a, **kw)
        # Force two conflicting exams (CS31, CS32 share every student) into the same slot.
        ids = {e.subject.code: e.id for e in s1.examinations}
        res["assignment"][ids["CS32"]] = res["assignment"][ids["CS31"]]
        res["room_plan"][ids["CS32"]] = [(r, c) for r, c in res["room_plan"][ids["CS32"]]]
        return res

    monkeypatch.setattr(timetable_scheduler, "schedule", buggy)
    before = counts()
    out = timetable_service.generate(s1, user=admin)
    assert not out.success
    assert counts() == before  # nothing partially saved
    run = db.session.get(GenerationRun, out.run.id)
    assert run.success is False and run.report["stage"] in ("database", "validation", "seating")


def test_double_booked_faculty_rejected_by_db_constraint(app, s1, admin, monkeypatch):
    real = invigilation_allocation.allocate_invigilation

    def buggy(positions, *a, **kw):
        res = real(positions, *a, **kw)
        by_slot = {}
        for p in positions:
            by_slot.setdefault(p["slot_id"], []).append(p["key"])
        keys = next(v for v in by_slot.values() if len(v) > 1)
        res["assignment"][keys[1]] = res["assignment"][keys[0]]  # same faculty, two rooms, one slot
        return res

    monkeypatch.setattr(invigilation_service, "allocate_invigilation", buggy)
    before = counts()
    out = timetable_service.generate(s1, user=admin)
    assert not out.success
    assert "constraint" in out.message.lower() or "validation" in out.message.lower()
    assert counts() == before


def test_unavailable_faculty_caught_by_validation_and_rolled_back(app, s1, admin, monkeypatch):
    """A violation the database cannot see (availability) must be caught by the validator."""
    real = invigilation_allocation.allocate_invigilation

    def buggy(positions, faculty, slot_order, unavailable, *a, **kw):
        return real(positions, faculty, slot_order, set(), *a, **kw)  # ignore availability

    # make one faculty unavailable everywhere so ignoring availability certainly violates it
    from app.models import Faculty
    f = Faculty.query.filter_by(is_active=True).order_by(Faculty.faculty_code).first()
    for slot in s1.slots:
        if not FacultyAvailability.query.filter_by(faculty_id=f.id, slot_id=slot.id).first():
            db.session.add(FacultyAvailability(faculty_id=f.id, slot_id=slot.id, is_available=False))
    db.session.commit()
    monkeypatch.setattr(invigilation_service, "allocate_invigilation", buggy)
    before = counts()
    out = timetable_service.generate(s1, user=admin)
    assert not out.success
    assert out.run.report["stage"] == "validation"
    assert out.run.report["validation"]["counts"]["faculty"] > 0
    assert counts() == before


def test_failed_regeneration_preserves_published_schedule(app, s1, admin, monkeypatch):
    v1 = timetable_service.generate(s1, user=admin).version
    workflow_service.approve(v1, admin)
    workflow_service.publish(v1, admin)
    snapshot = sorted((e.exam_id, e.slot_id) for e in TimetableEntry.query.filter_by(version_id=v1.id))
    monkeypatch.setattr(timetable_scheduler, "schedule",
                        lambda *a, **k: {"success": False, "failures": [], "strategy_used": "spread", "fallback": False,
                                         "message": "forced failure", "graph_stats": {}, "assignment": {},
                                         "room_plan": {}, "relaxed": {}})
    out = timetable_service.generate(s1, user=admin)
    assert not out.success
    v1 = db.session.get(ScheduleVersion, v1.id)
    assert v1.status == "PUBLISHED"
    assert sorted((e.exam_id, e.slot_id) for e in TimetableEntry.query.filter_by(version_id=v1.id)) == snapshot
    assert ScheduleVersion.query.filter_by(session_id=s1.id).count() == 1


def test_unique_constraints_block_direct_double_booking(app, s1, admin):
    import pytest
    from sqlalchemy.exc import IntegrityError
    v = timetable_service.generate(s1, user=admin).version
    d = InvigilationDuty.query.filter_by(version_id=v.id).first()
    other = InvigilationDuty.query.filter(InvigilationDuty.version_id == v.id, InvigilationDuty.slot_id == d.slot_id,
                                          InvigilationDuty.id != d.id).first()
    if other:
        other.faculty_id = d.faculty_id
        with pytest.raises(IntegrityError):
            db.session.flush()
        db.session.rollback()
    seat = SeatAllocation.query.filter_by(version_id=v.id).first()
    twin = SeatAllocation.query.filter(SeatAllocation.room_allocation_id == seat.room_allocation_id,
                                       SeatAllocation.id != seat.id).first()
    twin.row_no, twin.col_no = seat.row_no, seat.col_no
    with pytest.raises(IntegrityError):
        db.session.flush()
    db.session.rollback()
    # composite FK: a timetable entry cannot point to a slot of another session
    from app.models import ExamSlot
    foreign_slot = ExamSlot.query.filter(ExamSlot.session_id != s1.id).first()
    entry = TimetableEntry.query.filter_by(version_id=v.id).first()
    entry.slot_id = foreign_slot.id
    with pytest.raises(IntegrityError):
        db.session.flush()
    db.session.rollback()
