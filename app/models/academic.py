"""Academic master data: departments, semesters, students, faculty, subjects, rooms."""

from ..extensions import db
from ..utils.clock import utcnow

STUDENT_STATUSES = ("ACTIVE", "INACTIVE", "GRADUATED", "SUSPENDED")
SUBJECT_TYPES = ("THEORY", "LAB", "ELECTIVE", "PROJECT")
ROOM_TYPES = ("CLASSROOM", "HALL", "LAB", "SEMINAR")


class TimestampMixin:
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class Department(TimestampMixin, db.Model):
    __tablename__ = "departments"
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(10), unique=True, nullable=False)
    name = db.Column(db.String(120), unique=True, nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)

    def __repr__(self):
        return f"<Department {self.code}>"


class Semester(db.Model):
    __tablename__ = "semesters"
    __table_args__ = (db.CheckConstraint("number BETWEEN 1 AND 10", name="number_range"),)
    id = db.Column(db.Integer, primary_key=True)
    number = db.Column(db.Integer, unique=True, nullable=False)
    name = db.Column(db.String(40), nullable=False)

    def __repr__(self):
        return f"<Semester {self.number}>"


class Student(TimestampMixin, db.Model):
    __tablename__ = "students"
    __table_args__ = (
        db.CheckConstraint(
            "status IN ('ACTIVE','INACTIVE','GRADUATED','SUSPENDED')", name="status_valid"
        ),
        db.Index("ix_students_dept_sem", "department_id", "semester_id"),
    )
    id = db.Column(db.Integer, primary_key=True)
    usn = db.Column(db.String(20), unique=True, nullable=False)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=True)
    phone = db.Column(db.String(20))
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"), nullable=False)
    semester_id = db.Column(db.Integer, db.ForeignKey("semesters.id"), nullable=False)
    section = db.Column(db.String(5), nullable=False, default="A")
    academic_year = db.Column(db.String(9), nullable=False)
    status = db.Column(db.String(12), nullable=False, default="ACTIVE")

    department = db.relationship("Department")
    semester = db.relationship("Semester")
    registrations = db.relationship("Registration", back_populates="student", cascade="all, delete-orphan")

    @property
    def is_active(self):
        return self.status == "ACTIVE"


faculty_subjects = db.Table(
    "faculty_subjects",
    db.Column("faculty_id", db.Integer, db.ForeignKey("faculty.id", ondelete="CASCADE"), primary_key=True),
    db.Column("subject_id", db.Integer, db.ForeignKey("subjects.id", ondelete="CASCADE"), primary_key=True),
)


class Faculty(TimestampMixin, db.Model):
    __tablename__ = "faculty"
    __table_args__ = (db.CheckConstraint("max_duties >= 0 AND max_duties <= 100", name="max_duties_range"),)
    id = db.Column(db.Integer, primary_key=True)
    faculty_code = db.Column(db.String(20), unique=True, nullable=False)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=True)
    phone = db.Column(db.String(20))
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"), nullable=False)
    designation = db.Column(db.String(60), nullable=False, default="Assistant Professor")
    max_duties = db.Column(db.Integer, nullable=False, default=6)
    is_active = db.Column(db.Boolean, nullable=False, default=True)

    department = db.relationship("Department")
    subjects = db.relationship("Subject", secondary=faculty_subjects, back_populates="faculty", order_by="Subject.code")


class Subject(TimestampMixin, db.Model):
    __tablename__ = "subjects"
    __table_args__ = (
        db.CheckConstraint("credits BETWEEN 0 AND 10", name="credits_range"),
        db.CheckConstraint("exam_duration_min BETWEEN 30 AND 360", name="duration_range"),
        db.CheckConstraint("subject_type IN ('THEORY','LAB','ELECTIVE','PROJECT')", name="type_valid"),
    )
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), unique=True, nullable=False)
    name = db.Column(db.String(150), nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey("departments.id"), nullable=False)
    semester_id = db.Column(db.Integer, db.ForeignKey("semesters.id"), nullable=False)
    credits = db.Column(db.Integer, nullable=False, default=4)
    exam_duration_min = db.Column(db.Integer, nullable=False, default=180)
    subject_type = db.Column(db.String(10), nullable=False, default="THEORY")
    is_active = db.Column(db.Boolean, nullable=False, default=True)

    department = db.relationship("Department")
    semester = db.relationship("Semester")
    faculty = db.relationship("Faculty", secondary=faculty_subjects, back_populates="subjects")
    registrations = db.relationship("Registration", back_populates="subject", cascade="all, delete-orphan")


class Registration(db.Model):
    """A student registered for a subject. (student_id, subject_id) is unique."""

    __tablename__ = "registrations"
    __table_args__ = (db.UniqueConstraint("student_id", "subject_id", name="uq_registration_student_subject"),)
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("students.id", ondelete="CASCADE"), nullable=False, index=True)
    subject_id = db.Column(db.Integer, db.ForeignKey("subjects.id", ondelete="CASCADE"), nullable=False, index=True)
    registered_on = db.Column(db.DateTime, default=utcnow, nullable=False)

    student = db.relationship("Student", back_populates="registrations")
    subject = db.relationship("Subject", back_populates="registrations")


class Room(TimestampMixin, db.Model):
    __tablename__ = "rooms"
    __table_args__ = (
        db.CheckConstraint("capacity > 0", name="capacity_positive"),
        db.CheckConstraint("num_rows > 0 AND num_cols > 0", name="grid_positive"),
        db.CheckConstraint("capacity <= num_rows * num_cols", name="capacity_fits_grid"),
        db.CheckConstraint("room_type IN ('CLASSROOM','HALL','LAB','SEMINAR')", name="type_valid"),
    )
    id = db.Column(db.Integer, primary_key=True)
    room_number = db.Column(db.String(20), unique=True, nullable=False)
    building = db.Column(db.String(60), nullable=False)
    floor = db.Column(db.Integer, nullable=False, default=0)
    room_type = db.Column(db.String(10), nullable=False, default="CLASSROOM")
    capacity = db.Column(db.Integer, nullable=False)
    num_rows = db.Column(db.Integer, nullable=False)
    num_cols = db.Column(db.Integer, nullable=False)
    is_available = db.Column(db.Boolean, nullable=False, default=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)

    @property
    def label(self):
        return f"{self.room_number} ({self.building})"
