"""Users and roles."""

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from ..extensions import db
from ..utils.clock import utcnow

ROLE_ADMIN = "admin"
ROLE_FACULTY = "faculty"
ROLE_STUDENT = "student"
ALL_ROLES = (ROLE_ADMIN, ROLE_FACULTY, ROLE_STUDENT)


class Role(db.Model):
    __tablename__ = "roles"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(20), unique=True, nullable=False)
    description = db.Column(db.String(120))


class User(UserMixin, db.Model):
    __tablename__ = "users"
    __table_args__ = (
        # A login maps to at most one person record.
        db.CheckConstraint("NOT (student_id IS NOT NULL AND faculty_id IS NOT NULL)", name="single_profile"),
    )
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(40), unique=True, nullable=False)
    email = db.Column(db.String(120))
    full_name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    role_id = db.Column(db.Integer, db.ForeignKey("roles.id"), nullable=False)
    student_id = db.Column(db.Integer, db.ForeignKey("students.id", ondelete="CASCADE"), unique=True)
    faculty_id = db.Column(db.Integer, db.ForeignKey("faculty.id", ondelete="CASCADE"), unique=True)
    active = db.Column(db.Boolean, nullable=False, default=True)
    failed_logins = db.Column(db.Integer, nullable=False, default=0)
    locked_until = db.Column(db.DateTime)
    last_login_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    role = db.relationship("Role", lazy="joined")
    student = db.relationship("Student")
    faculty = db.relationship("Faculty")

    # Flask-Login uses is_active to refuse logins of deactivated accounts.
    @property
    def is_active(self):
        return bool(self.active)

    @property
    def role_name(self):
        return self.role.name if self.role else None

    def has_role(self, *names):
        return self.role_name in names

    def set_password(self, raw):
        self.password_hash = generate_password_hash(raw)

    def check_password(self, raw):
        return check_password_hash(self.password_hash, raw)
