"""End-to-end scheduling against the database, verified with independent SQL queries."""
from sqlalchemy import text

from app.extensions import db
from app.models import (
    Examination, ExamSession, FacultyAvailability, InvigilationDuty, Registration, RoomAllocation, ScheduleVersion,
    SeatAllocation, Student, TimetableEntry,
)
from app.services import invigilation_service, timetable_service, workflow_service


def scalar(sql, **kw):
    return db.session.execute(text(sql), kw).scalar()


class TestGeneration:
    def test_generate_validates_with_zero_violations(self, generated):
        assert generated.status == "VALIDATED"
        assert generated.validation["valid"]
        assert generated.validation["total_violations"] == 0

    def test_every_exam_scheduled_once(self, generated, s1):
        assert TimetableEntry.query.filter_by(version_id=generated.id).count() == len(s1.examinations)

    # ---- independent raw-SQL conflict queries (not using the validator) -------------------
    def test_sql_no_student_in_two_exams_same_slot(self, generated):
        n = scalar("""
            SELECT COUNT(*) FROM (
              SELECT r.student_id, te.slot_id, COUNT(*) c
              FROM timetable_entries te JOIN examinations e ON e.id = te.exam_id
              JOIN registrations r ON r.subject_id = e.subject_id
              JOIN students s ON s.id = r.student_id AND s.status = 'ACTIVE'
              WHERE te.version_id = :v GROUP BY r.student_id, te.slot_id HAVING COUNT(*) > 1) x""", v=generated.id)
        assert n == 0

    def test_sql_no_room_double_booked(self, generated):
        assert scalar("""SELECT COUNT(*) FROM (SELECT slot_id, room_id FROM room_allocations WHERE version_id=:v
                         GROUP BY slot_id, room_id HAVING COUNT(*) > 1) x""", v=generated.id) == 0

    def test_sql_capacity_never_exceeded(self, generated):
        assert scalar("""SELECT COUNT(*) FROM room_allocations ra JOIN rooms r ON r.id = ra.room_id
                         WHERE ra.version_id=:v AND (ra.allocated_count > r.capacity OR ra.allocated_count > ra.seat_capacity)""",
                      v=generated.id) == 0
        assert scalar("""SELECT COUNT(*) FROM (SELECT room_allocation_id, COUNT(*) c FROM seat_allocations WHERE version_id=:v
                         GROUP BY room_allocation_id) s JOIN room_allocations ra ON ra.id = s.room_allocation_id
                         WHERE s.c <> ra.allocated_count""", v=generated.id) == 0

    def test_sql_no_seat_shared_and_every_student_seated(self, generated):
        assert scalar("""SELECT COUNT(*) FROM (SELECT slot_id, room_id, row_no, col_no FROM seat_allocations WHERE version_id=:v
                         GROUP BY slot_id, room_id, row_no, col_no HAVING COUNT(*) > 1) x""", v=generated.id) == 0
        missing = scalar("""
            SELECT COUNT(*) FROM timetable_entries te JOIN examinations e ON e.id = te.exam_id
            JOIN registrations r ON r.subject_id = e.subject_id JOIN students s ON s.id = r.student_id AND s.status='ACTIVE'
            LEFT JOIN seat_allocations sa ON sa.version_id = te.version_id AND sa.exam_id = e.id AND sa.student_id = r.student_id
            WHERE te.version_id = :v AND sa.id IS NULL""", v=generated.id)
        assert missing == 0

    def test_sql_no_faculty_double_booking_or_unavailable(self, generated):
        assert scalar("""SELECT COUNT(*) FROM (SELECT slot_id, faculty_id FROM invigilation_duties WHERE version_id=:v
                         GROUP BY slot_id, faculty_id HAVING COUNT(*) > 1) x""", v=generated.id) == 0
        assert scalar("""SELECT COUNT(*) FROM invigilation_duties d JOIN faculty_availability fa
                         ON fa.faculty_id = d.faculty_id AND fa.slot_id = d.slot_id AND fa.is_available = 0
                         WHERE d.version_id=:v""", v=generated.id) == 0
        assert scalar("""SELECT COUNT(*) FROM (SELECT faculty_id, COUNT(*) c FROM invigilation_duties WHERE version_id=:v
                         GROUP BY faculty_id) x JOIN faculty f ON f.id = x.faculty_id WHERE x.c > f.max_duties OR f.is_active = 0""",
                      v=generated.id) == 0

    def test_own_subject_policy_respected(self, generated):
        assert scalar("""SELECT COUNT(*) FROM invigilation_duties d JOIN room_allocations ra ON ra.id = d.room_allocation_id
                         JOIN examinations e ON e.id = ra.exam_id
                         JOIN faculty_subjects fs ON fs.faculty_id = d.faculty_id AND fs.subject_id = e.subject_id
                         WHERE d.version_id=:v""", v=generated.id) == 0

    def test_daily_limit_respected(self, generated, s1):
        assert s1.max_exams_per_day == 1
        assert scalar("""SELECT COUNT(*) FROM (
              SELECT r.student_id, sl.exam_date FROM timetable_entries te JOIN exam_slots sl ON sl.id = te.slot_id
              JOIN examinations e ON e.id = te.exam_id JOIN registrations r ON r.subject_id = e.subject_id
              WHERE te.version_id=:v GROUP BY r.student_id, sl.exam_date HAVING COUNT(*) > 1) x""", v=generated.id) == 0

    def test_inactive_student_excluded(self, generated):
        inactive = Student.query.filter_by(status="INACTIVE").first()
        assert SeatAllocation.query.filter_by(version_id=generated.id, student_id=inactive.id).count() == 0

    def test_compact_and_spread(self, s1, admin):
        compact = timetable_service.generate(s1, "compact", admin)
        assert compact.success
        spread = timetable_service.generate(s1, "spread", admin)
        assert spread.success
        assert (spread.version.stats["gaps"]["avg_min_gap_days"] >= compact.version.stats["gaps"]["avg_min_gap_days"])

    def test_locked_exam_preserved_on_regeneration(self, s1, admin):
        exam = sorted(s1.examinations, key=lambda e: e.subject.code)[0]
        target = s1.slots[-1]
        assert timetable_service.lock_exam(exam, target.id).success
        out = timetable_service.generate(s1, user=admin)
        assert out.success
        entry = TimetableEntry.query.filter_by(version_id=out.version.id, exam_id=exam.id).one()
        assert entry.slot_id == target.id and entry.is_locked

    def test_conflict_demo_session_is_refused(self, app, admin):
        s3 = ExamSession.query.filter(ExamSession.name.like("%Conflict%")).one()
        r = timetable_service.readiness(s3)
        assert r["status"] == "BLOCKED"
        before = ScheduleVersion.query.count()
        out = timetable_service.generate(s3, user=admin)
        assert not out.success
        assert ScheduleVersion.query.count() == before
        assert out.run.report["failures"][0]["type"] == "locked"

    def test_insufficient_slots_explained(self, s1, admin):
        for slot in s1.slots[3:]:
            db.session.delete(slot)
        db.session.commit()
        out = timetable_service.generate(s1, user=admin)
        assert not out.success
        assert out.run.report["stage"] == "timetable"
        assert out.run.report["failures"]

    def test_readiness_metrics(self, s1):
        r = timetable_service.readiness(s1)
        assert r["status"] in ("READY", "WARNINGS")
        m = r["metrics"]
        assert m["exams"] == 28 and m["slots"] == 12
        assert m["max_conflict_group"] <= m["dsatur_slots"] <= m["slots"]


class TestSeatingPolicy:
    def test_strict_gap_enforced_in_db(self, generated, s1):
        gap = s1.seating_policy["same_subject_gap"]
        assert gap == 1
        # no two seats in the same room/slot are horizontally adjacent
        assert scalar("""SELECT COUNT(*) FROM seat_allocations a JOIN seat_allocations b
                         ON a.version_id=b.version_id AND a.room_allocation_id=b.room_allocation_id AND a.row_no=b.row_no
                         AND b.col_no = a.col_no + 1 WHERE a.version_id=:v""", v=generated.id) == 0

    def test_insufficient_capacity_strict_fails_best_effort_relaxes(self, s1, admin):
        # one gigantic exam: register every active student for MA301
        exam = next(e for e in s1.examinations if e.subject.code == "MA301")
        have = {r.student_id for r in Registration.query.filter_by(subject_id=exam.subject_id)}
        for st in Student.query.filter_by(status="ACTIVE"):
            if st.id not in have:
                db.session.add(Registration(student_id=st.id, subject_id=exam.subject_id))
        s1.max_exams_per_day = 0
        from app.models import Room
        for code in ("A-101", "A-102"):  # gap-1 usable seats 154 < 179 students <= 308 physical seats
            Room.query.filter_by(room_number=code).one().is_active = False
        db.session.commit()
        strict = timetable_service.generate(s1, user=admin)
        assert not strict.success  # strict policy must fail, never silently pack students adjacently
        reasons = " ".join(r for f in strict.run.report["failures"] for s in f.get("slots", []) for r in s["reasons"])
        assert "rooms insufficient" in reasons
        policy = s1.seating_policy
        policy["enforcement"] = "best_effort"
        s1.seating_policy = policy
        db.session.commit()
        relaxed = timetable_service.generate(s1, user=admin)
        assert relaxed.success, relaxed.message
        assert "MA301" in relaxed.version.stats["relaxed_exams"]
        assert relaxed.version.validation["valid"]
        assert any(w["check"] == 15 for w in relaxed.version.validation["warnings"])  # explicitly reported


class TestManualChanges:
    def test_move_rejected_on_student_clash(self, generated, s1):
        entries = TimetableEntry.query.filter_by(version_id=generated.id).all()
        a = next(e for e in entries if e.exam.subject.code == "CS31")
        b = next(e for e in entries if e.exam.subject.code == "CS32")
        out = timetable_service.move_exam(generated, a.exam_id, b.slot_id)
        assert not out.success
        assert "also write CS32" in out.message
        assert TimetableEntry.query.filter_by(version_id=generated.id, exam_id=a.exam_id).one().slot_id == a.slot_id

    def test_valid_move_reallocates_and_validates(self, generated, s1):
        regs = timetable_service.data_loader.exam_students(s1.id)
        entries = TimetableEntry.query.filter_by(version_id=generated.id).all()
        by_slot = {}
        for e in entries:
            by_slot.setdefault(e.slot_id, []).append(e.exam_id)
        moved = None
        for e in sorted(entries, key=lambda x: x.exam.subject.code):
            if e.exam.subject.code.startswith("ME3"):
                for slot in s1.slots:
                    if slot.id == e.slot_id:
                        continue
                    others = by_slot.get(slot.id, [])
                    days = [x for x in entries if x.slot.exam_date == slot.exam_date and x.exam_id != e.exam_id]
                    if any(regs[e.exam_id] & regs[o] for o in [d.exam_id for d in days]):
                        continue
                    out = timetable_service.move_exam(generated, e.exam_id, slot.id)
                    if out.success:
                        moved = (e.exam_id, slot.id, out)
                        break
            if moved:
                break
        assert moved, "expected at least one feasible move"
        exam_id, slot_id, out = moved
        assert out.version.validation["valid"]
        assert TimetableEntry.query.filter_by(version_id=out.version.id, exam_id=exam_id).one().slot_id == slot_id
        assert SeatAllocation.query.filter_by(version_id=out.version.id, exam_id=exam_id, slot_id=slot_id).count() == len(regs[exam_id])

    def test_move_locked_exam_rejected(self, generated, s1):
        entry = TimetableEntry.query.filter_by(version_id=generated.id).first()
        exam = db.session.get(Examination, entry.exam_id)
        timetable_service.lock_exam(exam, entry.slot_id)
        other = next(s for s in s1.slots if s.id != entry.slot_id)
        out = timetable_service.move_exam(generated, exam.id, other.id)
        assert not out.success and "locked" in out.message

    def test_replace_invigilator_checks_eligibility(self, generated, s1):
        duty = InvigilationDuty.query.filter_by(version_id=generated.id).first()
        busy = InvigilationDuty.query.filter(InvigilationDuty.version_id == generated.id,
                                             InvigilationDuty.slot_id == duty.slot_id,
                                             InvigilationDuty.id != duty.id).first()
        if busy:
            out = invigilation_service.replace_duty(generated, duty.id, busy.faculty_id)
            assert not out.success and "already invigilates" in out.message
        options = invigilation_service.eligible_faculty(duty, s1, generated.id)
        ok = next(o for o in options if o["ok"])
        out = invigilation_service.replace_duty(generated, duty.id, ok["faculty"].id, lock=True)
        assert out.success, out.message
        assert out.version.validation["valid"]

    def test_regenerate_keeps_locked_duties(self, generated):
        duty = InvigilationDuty.query.filter_by(version_id=generated.id).first()
        invigilation_service.toggle_lock(duty.id)
        fid, alloc, pos = duty.faculty_id, duty.room_allocation_id, duty.position_no
        out = invigilation_service.regenerate(generated)
        assert out.success, out.message
        kept = InvigilationDuty.query.filter_by(version_id=out.version.id, room_allocation_id=alloc, position_no=pos).one()
        assert kept.faculty_id == fid and kept.is_locked


class TestWorkflow:
    def test_approve_publish_and_revision(self, generated, admin):
        assert workflow_service.publish(generated, admin).success is False  # must be approved first
        assert workflow_service.approve(generated, admin).success
        assert workflow_service.publish(generated, admin).success
        assert generated.status == "PUBLISHED"
        # modifying a published version creates a new revision; the published one is untouched
        duty = InvigilationDuty.query.filter_by(version_id=generated.id).first()
        options = invigilation_service.eligible_faculty(duty, generated.session, generated.id)
        ok = next(o for o in options if o["ok"])
        out = invigilation_service.replace_duty(generated, duty.id, ok["faculty"].id)
        assert out.success
        assert out.version.id != generated.id and out.version.parent_version_id == generated.id
        assert db.session.get(ScheduleVersion, generated.id).status == "PUBLISHED"
        assert db.session.get(InvigilationDuty, duty.id).faculty_id == duty.faculty_id
        assert workflow_service.approve(out.version, admin).success
        assert workflow_service.publish(out.version, admin).success
        assert db.session.get(ScheduleVersion, generated.id).status == "SUPERSEDED"
        assert ScheduleVersion.query.filter_by(session_id=generated.session_id, status="PUBLISHED").count() == 1

    def test_invalid_schedule_cannot_be_approved(self, generated, admin):
        # make the schedule invalid after generation: mark an assigned invigilator unavailable
        duty = InvigilationDuty.query.filter_by(version_id=generated.id).first()
        db.session.add(FacultyAvailability(faculty_id=duty.faculty_id, slot_id=duty.slot_id, is_available=False))
        db.session.commit()
        out = workflow_service.approve(generated, admin)
        assert not out.success
        assert generated.status == "GENERATED"
        assert workflow_service.publish(generated, admin).success is False

    def test_publish_notifies(self, generated, admin):
        from app.models import Notification
        workflow_service.approve(generated, admin)
        before = Notification.query.count()
        workflow_service.publish(generated, admin)
        assert Notification.query.count() > before + 100
