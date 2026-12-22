"""Generated schedules.

Every generation produces an immutable-by-default ``ScheduleVersion``. All allocation
rows carry ``version_id`` and are tied together with composite foreign keys so the
database itself rejects cross-session / cross-version inconsistencies, and with UNIQUE
constraints that make double booking physically impossible:

* timetable_entries  UNIQUE(version_id, exam_id)                 – one slot per exam
* room_allocations   UNIQUE(version_id, slot_id, room_id)        – one exam per room per slot
* seat_allocations   UNIQUE(version_id, exam_id, student_id)     – one seat per student per exam
                     UNIQUE(version_id, slot_id, room_id, row, col) – one student per seat
                     UNIQUE(version_id, slot_id, student_id)     – a student is never in two rooms at once
* invigilation_duties UNIQUE(version_id, slot_id, faculty_id)    – no faculty double booking
"""
import json

from ..extensions import db
from ..utils.clock import utcnow

VERSION_STATUSES = ("GENERATED", "VALIDATED", "APPROVED", "PUBLISHED", "SUPERSEDED")


class ScheduleVersion(db.Model):
    __tablename__ = "schedule_versions"
    __table_args__ = (
        db.UniqueConstraint("session_id", "version_no", name="uq_version_session_no"),
        db.UniqueConstraint("id", "session_id", name="uq_version_id_session"),
        db.CheckConstraint(
            "status IN ('GENERATED','VALIDATED','APPROVED','PUBLISHED','SUPERSEDED')", name="status_valid"
        ),
        # At most one published version per session (partial unique index).
        db.Index(
            "uq_one_published_per_session", "session_id", unique=True,
            sqlite_where=db.text("status = 'PUBLISHED'"), postgresql_where=db.text("status = 'PUBLISHED'"),
        ),
    )
    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.Integer, db.ForeignKey("exam_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    version_no = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(12), nullable=False, default="GENERATED")
    strategy_requested = db.Column(db.String(10))
    strategy_used = db.Column(db.String(10))
    parent_version_id = db.Column(db.Integer, db.ForeignKey("schedule_versions.id", ondelete="SET NULL"))
    change_summary = db.Column(db.String(300))
    validation_json = db.Column(db.Text)
    stats_json = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    created_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))
    validated_at = db.Column(db.DateTime)
    approved_at = db.Column(db.DateTime)
    approved_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))
    published_at = db.Column(db.DateTime)
    published_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))

    session = db.relationship("ExamSession", back_populates="versions")
    created_by = db.relationship("User", foreign_keys=[created_by_id])
    approved_by = db.relationship("User", foreign_keys=[approved_by_id])
    published_by = db.relationship("User", foreign_keys=[published_by_id])
    entries = db.relationship("TimetableEntry", back_populates="version", cascade="all, delete-orphan",
                              passive_deletes=True)

    @property
    def validation(self):
        return json.loads(self.validation_json) if self.validation_json else None

    @property
    def stats(self):
        return json.loads(self.stats_json) if self.stats_json else {}

    @property
    def is_editable(self):
        return self.status in ("GENERATED", "VALIDATED")


class TimetableEntry(db.Model):
    __tablename__ = "timetable_entries"
    __table_args__ = (
        db.UniqueConstraint("version_id", "exam_id", name="uq_entry_version_exam"),
        db.UniqueConstraint("id", "version_id", "exam_id", "slot_id", name="uq_entry_composite"),
        db.ForeignKeyConstraint(["version_id", "session_id"], ["schedule_versions.id", "schedule_versions.session_id"],
                                ondelete="CASCADE", name="fk_entry_version_session"),
        db.ForeignKeyConstraint(["exam_id", "session_id"], ["examinations.id", "examinations.session_id"],
                                ondelete="CASCADE", name="fk_entry_exam_session"),
        db.ForeignKeyConstraint(["slot_id", "session_id"], ["exam_slots.id", "exam_slots.session_id"],
                                ondelete="CASCADE", name="fk_entry_slot_session"),
        db.Index("ix_entry_version_slot", "version_id", "slot_id"),
    )
    id = db.Column(db.Integer, primary_key=True)
    version_id = db.Column(db.Integer, nullable=False)
    session_id = db.Column(db.Integer, nullable=False)
    exam_id = db.Column(db.Integer, nullable=False)
    slot_id = db.Column(db.Integer, nullable=False)
    is_locked = db.Column(db.Boolean, nullable=False, default=False)

    version = db.relationship("ScheduleVersion", back_populates="entries",
                              primaryjoin="TimetableEntry.version_id == ScheduleVersion.id",
                              foreign_keys=[version_id])
    exam = db.relationship("Examination", primaryjoin="TimetableEntry.exam_id == Examination.id",
                           foreign_keys=[exam_id], viewonly=True)
    slot = db.relationship("ExamSlot", primaryjoin="TimetableEntry.slot_id == ExamSlot.id",
                           foreign_keys=[slot_id], viewonly=True)


class RoomAllocation(db.Model):
    __tablename__ = "room_allocations"
    __table_args__ = (
        db.UniqueConstraint("version_id", "slot_id", "room_id", name="uq_room_alloc_version_slot_room"),
        db.UniqueConstraint("id", "version_id", "exam_id", "slot_id", "room_id", name="uq_room_alloc_composite"),
        db.UniqueConstraint("id", "version_id", "slot_id", name="uq_room_alloc_slot_composite"),
        db.ForeignKeyConstraint(
            ["entry_id", "version_id", "exam_id", "slot_id"],
            ["timetable_entries.id", "timetable_entries.version_id", "timetable_entries.exam_id",
             "timetable_entries.slot_id"],
            ondelete="CASCADE", name="fk_room_alloc_entry",
        ),
        db.CheckConstraint("allocated_count > 0", name="count_positive"),
        db.CheckConstraint("allocated_count <= seat_capacity", name="count_within_capacity"),
        db.CheckConstraint("seat_capacity <= room_capacity", name="effective_within_physical"),
    )
    id = db.Column(db.Integer, primary_key=True)
    version_id = db.Column(db.Integer, nullable=False, index=True)
    entry_id = db.Column(db.Integer, nullable=False)
    exam_id = db.Column(db.Integer, nullable=False)
    slot_id = db.Column(db.Integer, nullable=False)
    room_id = db.Column(db.Integer, db.ForeignKey("rooms.id"), nullable=False)
    allocated_count = db.Column(db.Integer, nullable=False)
    seat_capacity = db.Column(db.Integer, nullable=False)  # usable seats under the seating policy
    room_capacity = db.Column(db.Integer, nullable=False)  # physical capacity snapshot
    gap_relaxed = db.Column(db.Boolean, nullable=False, default=False)

    room = db.relationship("Room")
    exam = db.relationship("Examination", primaryjoin="RoomAllocation.exam_id == Examination.id",
                           foreign_keys=[exam_id], viewonly=True)
    slot = db.relationship("ExamSlot", primaryjoin="RoomAllocation.slot_id == ExamSlot.id",
                           foreign_keys=[slot_id], viewonly=True)


class SeatAllocation(db.Model):
    __tablename__ = "seat_allocations"
    __table_args__ = (
        db.UniqueConstraint("version_id", "exam_id", "student_id", name="uq_seat_version_exam_student"),
        db.UniqueConstraint("version_id", "slot_id", "room_id", "row_no", "col_no", name="uq_seat_version_position"),
        db.UniqueConstraint("version_id", "slot_id", "student_id", name="uq_seat_version_slot_student"),
        db.ForeignKeyConstraint(
            ["room_allocation_id", "version_id", "exam_id", "slot_id", "room_id"],
            ["room_allocations.id", "room_allocations.version_id", "room_allocations.exam_id",
             "room_allocations.slot_id", "room_allocations.room_id"],
            ondelete="CASCADE", name="fk_seat_room_alloc",
        ),
        # The seated student must actually be registered for this exam's subject.
        db.ForeignKeyConstraint(["student_id", "subject_id"], ["registrations.student_id", "registrations.subject_id"],
                                ondelete="CASCADE", name="fk_seat_registration"),
        db.ForeignKeyConstraint(["exam_id", "subject_id"], ["examinations.id", "examinations.subject_id"],
                                name="fk_seat_exam_subject"),
        db.CheckConstraint("row_no >= 1 AND col_no >= 1 AND seat_no >= 1", name="position_positive"),
        db.Index("ix_seat_student", "student_id", "version_id"),
    )
    id = db.Column(db.Integer, primary_key=True)
    version_id = db.Column(db.Integer, nullable=False)
    room_allocation_id = db.Column(db.Integer, nullable=False, index=True)
    exam_id = db.Column(db.Integer, nullable=False)
    subject_id = db.Column(db.Integer, nullable=False)
    slot_id = db.Column(db.Integer, nullable=False)
    room_id = db.Column(db.Integer, nullable=False)
    student_id = db.Column(db.Integer, db.ForeignKey("students.id", ondelete="CASCADE"), nullable=False)
    row_no = db.Column(db.Integer, nullable=False)
    col_no = db.Column(db.Integer, nullable=False)
    seat_no = db.Column(db.Integer, nullable=False)
    seat_label = db.Column(db.String(12), nullable=False)

    student = db.relationship("Student")
    room = db.relationship("Room", primaryjoin="SeatAllocation.room_id == Room.id", foreign_keys=[room_id],
                           viewonly=True)
    exam = db.relationship("Examination", primaryjoin="SeatAllocation.exam_id == Examination.id",
                           foreign_keys=[exam_id], viewonly=True)
    slot = db.relationship("ExamSlot", primaryjoin="SeatAllocation.slot_id == ExamSlot.id", foreign_keys=[slot_id],
                           viewonly=True)


class InvigilationDuty(db.Model):
    __tablename__ = "invigilation_duties"
    __table_args__ = (
        db.UniqueConstraint("version_id", "slot_id", "faculty_id", name="uq_duty_version_slot_faculty"),
        db.UniqueConstraint("version_id", "room_allocation_id", "position_no", name="uq_duty_version_position"),
        db.ForeignKeyConstraint(
            ["room_allocation_id", "version_id", "slot_id"],
            ["room_allocations.id", "room_allocations.version_id", "room_allocations.slot_id"],
            ondelete="CASCADE", name="fk_duty_room_alloc",
        ),
        db.CheckConstraint("position_no >= 1", name="position_positive"),
        db.Index("ix_duty_faculty", "faculty_id", "version_id"),
    )
    id = db.Column(db.Integer, primary_key=True)
    version_id = db.Column(db.Integer, nullable=False)
    room_allocation_id = db.Column(db.Integer, nullable=False)
    slot_id = db.Column(db.Integer, nullable=False)
    faculty_id = db.Column(db.Integer, db.ForeignKey("faculty.id"), nullable=False)
    position_no = db.Column(db.Integer, nullable=False)
    is_locked = db.Column(db.Boolean, nullable=False, default=False)

    faculty = db.relationship("Faculty")
    room_allocation = db.relationship("RoomAllocation",
                                      primaryjoin="InvigilationDuty.room_allocation_id == RoomAllocation.id",
                                      foreign_keys=[room_allocation_id], viewonly=True)
    slot = db.relationship("ExamSlot", primaryjoin="InvigilationDuty.slot_id == ExamSlot.id", foreign_keys=[slot_id],
                           viewonly=True)


class GenerationRun(db.Model):
    """Log of every generation / modification attempt, successful or not, with its report."""

    __tablename__ = "generation_runs"
    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.Integer, db.ForeignKey("exam_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    run_type = db.Column(db.String(30), nullable=False)
    success = db.Column(db.Boolean, nullable=False)
    strategy_requested = db.Column(db.String(10))
    strategy_used = db.Column(db.String(10))
    message = db.Column(db.String(500))
    report_json = db.Column(db.Text)
    version_id = db.Column(db.Integer, db.ForeignKey("schedule_versions.id", ondelete="SET NULL"))
    duration_ms = db.Column(db.Integer)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    created_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))

    created_by = db.relationship("User")

    @property
    def report(self):
        return json.loads(self.report_json) if self.report_json else {}
