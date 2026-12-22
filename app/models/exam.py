"""Examination sessions, slots, examinations and faculty availability."""
import json

from ..extensions import db
from ..utils.clock import utcnow

SESSION_TYPES = ("SEMESTER_END", "INTERNAL", "SUPPLEMENTARY", "MAKEUP")
STRATEGIES = ("compact", "spread")
OWN_SUBJECT_POLICIES = ("allow", "disallow")

DEFAULT_INVIGILATOR_RULES = [[30, 1], [60, 2], [100, 3]]
DEFAULT_SEATING_POLICY = {
    # Minimum empty seats between two students of the same subject in a row.
    "same_subject_gap": 1,
    # Offset alternate rows so nobody sits directly behind a same-subject student.
    "stagger_rows": True,
    # Interleave departments / sections inside each room.
    "separate_branch": True,
    # Deal departments / sections round-robin across the rooms of an exam.
    "distribute_branches": True,
    # strict: never relax the gap (generation fails with an explanation instead);
    # best_effort: relax the gap only for exams that cannot fit, and report it explicitly.
    "enforcement": "strict",
}

session_departments = db.Table(
    "session_departments",
    db.Column("session_id", db.Integer, db.ForeignKey("exam_sessions.id", ondelete="CASCADE"), primary_key=True),
    db.Column("department_id", db.Integer, db.ForeignKey("departments.id", ondelete="CASCADE"), primary_key=True),
)
session_semesters = db.Table(
    "session_semesters",
    db.Column("session_id", db.Integer, db.ForeignKey("exam_sessions.id", ondelete="CASCADE"), primary_key=True),
    db.Column("semester_id", db.Integer, db.ForeignKey("semesters.id", ondelete="CASCADE"), primary_key=True),
)


class ExamSession(db.Model):
    __tablename__ = "exam_sessions"
    __table_args__ = (
        db.CheckConstraint("end_date >= start_date", name="date_order"),
        db.CheckConstraint("strategy IN ('compact','spread')", name="strategy_valid"),
        db.CheckConstraint("own_subject_policy IN ('allow','disallow')", name="own_subject_valid"),
        db.CheckConstraint("max_exams_per_day >= 0", name="daily_limit_valid"),
    )
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), unique=True, nullable=False)
    session_type = db.Column(db.String(20), nullable=False, default="SEMESTER_END")
    academic_year = db.Column(db.String(9), nullable=False)
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date, nullable=False)
    strategy = db.Column(db.String(10), nullable=False, default="spread")
    max_exams_per_day = db.Column(db.Integer, nullable=False, default=1)
    own_subject_policy = db.Column(db.String(10), nullable=False, default="disallow")
    invigilator_rules_json = db.Column(db.Text, nullable=False, default=json.dumps(DEFAULT_INVIGILATOR_RULES))
    seating_policy_json = db.Column(db.Text, nullable=False, default=json.dumps(DEFAULT_SEATING_POLICY))
    description = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    created_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))

    departments = db.relationship("Department", secondary=session_departments, order_by="Department.code")
    semesters = db.relationship("Semester", secondary=session_semesters, order_by="Semester.number")
    slots = db.relationship(
        "ExamSlot", back_populates="session", cascade="all, delete-orphan",
        order_by="(ExamSlot.exam_date, ExamSlot.start_time)",
    )
    examinations = db.relationship("Examination", back_populates="session", cascade="all, delete-orphan")
    versions = db.relationship(
        "ScheduleVersion", back_populates="session", cascade="all, delete-orphan",
        order_by="ScheduleVersion.version_no.desc()",
    )

    @property
    def invigilator_rules(self):
        return json.loads(self.invigilator_rules_json or "[]") or DEFAULT_INVIGILATOR_RULES

    @invigilator_rules.setter
    def invigilator_rules(self, rules):
        self.invigilator_rules_json = json.dumps(rules)

    @property
    def seating_policy(self):
        policy = dict(DEFAULT_SEATING_POLICY)
        policy.update(json.loads(self.seating_policy_json or "{}"))
        return policy

    @seating_policy.setter
    def seating_policy(self, policy):
        self.seating_policy_json = json.dumps(policy)

    @property
    def latest_version(self):
        return self.versions[0] if self.versions else None

    @property
    def published_version(self):
        return next((v for v in self.versions if v.status == "PUBLISHED"), None)

    @property
    def status(self):
        """Lifecycle status: DRAFT until the first successful generation, then the latest version's state."""
        latest = self.latest_version
        return latest.status if latest else "DRAFT"


class ExamSlot(db.Model):
    __tablename__ = "exam_slots"
    __table_args__ = (
        db.UniqueConstraint("session_id", "exam_date", "start_time", name="uq_slot_session_start"),
        db.UniqueConstraint("id", "session_id", name="uq_slot_id_session"),
        db.CheckConstraint("end_time > start_time", name="time_order"),
    )
    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.Integer, db.ForeignKey("exam_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    exam_date = db.Column(db.Date, nullable=False)
    start_time = db.Column(db.Time, nullable=False)
    end_time = db.Column(db.Time, nullable=False)
    label = db.Column(db.String(20), nullable=False, default="FN")

    session = db.relationship("ExamSession", back_populates="slots")

    @property
    def duration_min(self):
        return (self.end_time.hour * 60 + self.end_time.minute) - (self.start_time.hour * 60 + self.start_time.minute)

    @property
    def display(self):
        return f"{self.exam_date.strftime('%a %d %b %Y')} · {self.start_time.strftime('%H:%M')}–{self.end_time.strftime('%H:%M')}"

    @property
    def short(self):
        return f"{self.exam_date.strftime('%d %b')} {self.label}"


class Examination(db.Model):
    """One examination (= one subject) inside a session."""

    __tablename__ = "examinations"
    __table_args__ = (
        db.UniqueConstraint("session_id", "subject_id", name="uq_exam_session_subject"),
        db.UniqueConstraint("id", "session_id", name="uq_exam_id_session"),
        db.UniqueConstraint("id", "subject_id", name="uq_exam_id_subject"),
        # A locked slot must belong to the same session (composite FK).
        db.ForeignKeyConstraint(
            ["locked_slot_id", "session_id"], ["exam_slots.id", "exam_slots.session_id"],
            name="fk_exam_locked_slot_session",
        ),
        db.CheckConstraint("duration_min BETWEEN 30 AND 360", name="duration_range"),
        db.CheckConstraint("(NOT is_locked) OR (locked_slot_id IS NOT NULL)", name="lock_has_slot"),
    )
    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.Integer, db.ForeignKey("exam_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    subject_id = db.Column(db.Integer, db.ForeignKey("subjects.id"), nullable=False)
    duration_min = db.Column(db.Integer, nullable=False)
    is_locked = db.Column(db.Boolean, nullable=False, default=False)
    locked_slot_id = db.Column(db.Integer)

    session = db.relationship("ExamSession", back_populates="examinations")
    subject = db.relationship("Subject")
    locked_slot = db.relationship("ExamSlot", primaryjoin="Examination.locked_slot_id == ExamSlot.id",
                                  foreign_keys=[locked_slot_id], viewonly=True)


class FacultyAvailability(db.Model):
    """Explicit availability per faculty per slot. No row means available."""

    __tablename__ = "faculty_availability"
    __table_args__ = (db.UniqueConstraint("faculty_id", "slot_id", name="uq_availability_faculty_slot"),)
    id = db.Column(db.Integer, primary_key=True)
    faculty_id = db.Column(db.Integer, db.ForeignKey("faculty.id", ondelete="CASCADE"), nullable=False, index=True)
    slot_id = db.Column(db.Integer, db.ForeignKey("exam_slots.id", ondelete="CASCADE"), nullable=False, index=True)
    is_available = db.Column(db.Boolean, nullable=False, default=True)
    reason = db.Column(db.String(150))

    faculty = db.relationship("Faculty")
    slot = db.relationship("ExamSlot")
