"""Master data management: a declarative CRUD engine (list, search, filter, paginate, create,
edit, deactivate) with full server-side validation, plus registration management."""
import re
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from flask import abort, current_app, flash, redirect, render_template, request, url_for
from markupsafe import Markup, escape
from sqlalchemy.exc import IntegrityError

from ...extensions import db
from ...models import (
    ROOM_TYPES, STUDENT_STATUSES, SUBJECT_TYPES, Department, Faculty, Registration, Role, Room, Semester, Student,
    Subject, User,
)
from ...utils.audit import log_action
from ...utils.security import back_or
from . import bp

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DEFAULT_PASSWORD = "Welcome@123"


@dataclass
class Field:
    name: str
    label: str
    type: str = "text"            # text|email|int|select|bool|multiselect
    required: bool = False
    max_len: Optional[int] = None
    min: Optional[int] = None
    max: Optional[int] = None
    choices: Optional[Callable] = None
    upper: bool = False
    unique: bool = False
    help: Optional[str] = None
    col: int = 6
    default: object = None


@dataclass
class Resource:
    key: str
    model: object
    title: str
    singular: str
    icon: str
    fields: List[Field]
    columns: list
    search: list
    order: object
    status_field: str = "is_active"
    filters: list = field(default_factory=list)
    detail: Optional[str] = None
    validate: Optional[Callable] = None
    after_save: Optional[Callable] = None


def dept_choices():
    return [(d.id, f"{d.code} – {d.name}") for d in Department.query.order_by(Department.code)]


def sem_choices():
    return [(s.id, s.name) for s in Semester.query.order_by(Semester.number)]


def subject_choices():
    return [(s.id, f"{s.code} – {s.name}") for s in Subject.query.order_by(Subject.code)]


def badge(active, yes="Active", no="Inactive"):
    cls = "success" if active else "secondary"
    return Markup(f'<span class="badge-status badge-{cls}">{escape(yes if active else no)}</span>')


def _status_student(s):
    from ...utils.template_filters import STATUS_STYLES
    color = STATUS_STYLES.get(s.status, ("secondary", ""))[0]
    return Markup(f'<span class="badge-status badge-{color}">{escape(s.status)}</span>')


def _validate_room(values, obj):
    if values.get("capacity") and values.get("num_rows") and values.get("num_cols"):
        if values["capacity"] > values["num_rows"] * values["num_cols"]:
            return ["Capacity cannot exceed rows × columns."]
    return []


def _ensure_user(obj, role_name, username, name, email):
    role = Role.query.filter_by(name=role_name).one()
    link = {"student_id": obj.id} if role_name == "student" else {"faculty_id": obj.id}
    user = User.query.filter_by(**link).first()
    if user is None:
        user = User(username=username, full_name=name, email=email, role_id=role.id, **link)
        user.set_password(DEFAULT_PASSWORD)
        db.session.add(user)
        flash(f"Login account '{username}' created with temporary password {DEFAULT_PASSWORD}.", "info")
    else:
        user.username, user.full_name, user.email = username, name, email


RESOURCES = {
    "departments": Resource(
        "departments", Department, "Departments", "Department", "bi-building",
        [Field("code", "Code", required=True, max_len=10, upper=True, unique=True, col=4),
         Field("name", "Name", required=True, max_len=120, unique=True, col=8),
         Field("is_active", "Active", "bool", default=True)],
        [("Code", lambda d: d.code), ("Name", lambda d: d.name),
         ("Students", lambda d: Student.query.filter_by(department_id=d.id).count()),
         ("Faculty", lambda d: Faculty.query.filter_by(department_id=d.id).count()),
         ("Subjects", lambda d: Subject.query.filter_by(department_id=d.id).count()),
         ("Status", lambda d: badge(d.is_active))],
        ["code", "name"], Department.code),
    "semesters": Resource(
        "semesters", Semester, "Semesters", "Semester", "bi-layers",
        [Field("number", "Number", "int", required=True, min=1, max=10, unique=True, col=4),
         Field("name", "Name", required=True, max_len=40, col=8)],
        [("Number", lambda s: s.number), ("Name", lambda s: s.name),
         ("Students", lambda s: Student.query.filter_by(semester_id=s.id).count()),
         ("Subjects", lambda s: Subject.query.filter_by(semester_id=s.id).count())],
        ["name"], Semester.number, status_field=None),
    "students": Resource(
        "students", Student, "Students", "Student", "bi-mortarboard",
        [Field("usn", "USN / Student ID", required=True, max_len=20, upper=True, unique=True, col=4),
         Field("name", "Student name", required=True, max_len=120, col=8),
         Field("email", "Email", "email", max_len=120, unique=True),
         Field("phone", "Phone", max_len=20),
         Field("department_id", "Department", "select", required=True, choices=dept_choices, col=4),
         Field("semester_id", "Semester", "select", required=True, choices=sem_choices, col=4),
         Field("section", "Section", required=True, max_len=5, upper=True, col=4, default="A"),
         Field("academic_year", "Academic year", required=True, max_len=9, help="e.g. 2026-27", default="2026-27"),
         Field("status", "Enrollment status", "select", required=True,
               choices=lambda: [(s, s.title()) for s in STUDENT_STATUSES], default="ACTIVE")],
        [("USN", lambda s: Markup(f'<span class="mono">{escape(s.usn)}</span>')), ("Name", lambda s: s.name),
         ("Dept", lambda s: s.department.code), ("Sem", lambda s: s.semester.number), ("Sec", lambda s: s.section),
         ("Year", lambda s: s.academic_year), ("Subjects", lambda s: len(s.registrations)),
         ("Status", _status_student)],
        ["usn", "name", "email"], Student.usn, status_field="status",
        filters=[("department_id", "Department", dept_choices), ("semester_id", "Semester", sem_choices)],
        detail="admin.student_detail",
        after_save=lambda s: _ensure_user(s, "student", s.usn, s.name, s.email)),
    "faculty": Resource(
        "faculty", Faculty, "Faculty", "Faculty member", "bi-person-workspace",
        [Field("faculty_code", "Faculty ID", required=True, max_len=20, upper=True, unique=True, col=4),
         Field("name", "Faculty name", required=True, max_len=120, col=8),
         Field("email", "Email", "email", max_len=120, unique=True),
         Field("phone", "Phone", max_len=20),
         Field("department_id", "Department", "select", required=True, choices=dept_choices),
         Field("designation", "Designation", required=True, max_len=60, default="Assistant Professor"),
         Field("max_duties", "Maximum invigilation duties (per session)", "int", required=True, min=0, max=100,
               default=6),
         Field("is_active", "Active (available for duties)", "bool", default=True),
         Field("subjects", "Subjects taught", "multiselect", choices=subject_choices, col=12,
               help="Used by the own-subject invigilation policy.")],
        [("ID", lambda f: Markup(f'<span class="mono">{escape(f.faculty_code)}</span>')), ("Name", lambda f: f.name),
         ("Dept", lambda f: f.department.code), ("Designation", lambda f: f.designation),
         ("Subjects", lambda f: ", ".join(s.code for s in f.subjects) or "—"), ("Max duties", lambda f: f.max_duties),
         ("Status", lambda f: badge(f.is_active))],
        ["faculty_code", "name", "email"], Faculty.faculty_code,
        filters=[("department_id", "Department", dept_choices)],
        after_save=lambda f: _ensure_user(f, "faculty", f.faculty_code, f.name, f.email)),
    "subjects": Resource(
        "subjects", Subject, "Subjects", "Subject", "bi-journal-bookmark",
        [Field("code", "Subject code", required=True, max_len=20, upper=True, unique=True, col=4),
         Field("name", "Subject name", required=True, max_len=150, col=8),
         Field("department_id", "Department", "select", required=True, choices=dept_choices, col=4),
         Field("semester_id", "Semester", "select", required=True, choices=sem_choices, col=4),
         Field("subject_type", "Subject type", "select", required=True,
               choices=lambda: [(t, t.title()) for t in SUBJECT_TYPES], col=4, default="THEORY"),
         Field("credits", "Credits", "int", required=True, min=0, max=10, default=4),
         Field("exam_duration_min", "Examination duration (minutes)", "int", required=True, min=30, max=360,
               default=180),
         Field("is_active", "Active", "bool", default=True)],
        [("Code", lambda s: Markup(f'<span class="mono">{escape(s.code)}</span>')), ("Name", lambda s: s.name),
         ("Dept", lambda s: s.department.code), ("Sem", lambda s: s.semester.number),
         ("Type", lambda s: s.subject_type.title()), ("Credits", lambda s: s.credits),
         ("Duration", lambda s: f"{s.exam_duration_min} min"), ("Registered", lambda s: len(s.registrations)),
         ("Status", lambda s: badge(s.is_active))],
        ["code", "name"], Subject.code,
        filters=[("department_id", "Department", dept_choices), ("semester_id", "Semester", sem_choices)],
        detail="admin.subject_detail"),
    "rooms": Resource(
        "rooms", Room, "Examination rooms", "Room", "bi-door-open",
        [Field("room_number", "Room number", required=True, max_len=20, upper=True, unique=True, col=4),
         Field("building", "Building", required=True, max_len=60, col=4),
         Field("floor", "Floor", "int", required=True, min=-2, max=50, col=4, default=0),
         Field("room_type", "Room type", "select", required=True,
               choices=lambda: [(t, t.title()) for t in ROOM_TYPES], col=4, default="CLASSROOM"),
         Field("capacity", "Seating capacity", "int", required=True, min=1, max=2000, col=4),
         Field("num_rows", "Rows", "int", required=True, min=1, max=100, col=2),
         Field("num_cols", "Columns", "int", required=True, min=1, max=100, col=2),
         Field("is_available", "Available for examinations", "bool", default=True),
         Field("is_active", "Active", "bool", default=True)],
        [("Room", lambda r: Markup(f'<span class="mono">{escape(r.room_number)}</span>')),
         ("Building", lambda r: r.building), ("Floor", lambda r: r.floor), ("Type", lambda r: r.room_type.title()),
         ("Capacity", lambda r: r.capacity), ("Layout", lambda r: f"{r.num_rows} × {r.num_cols}"),
         ("Availability", lambda r: badge(r.is_available, "Available", "Unavailable")),
         ("Status", lambda r: badge(r.is_active))],
        ["room_number", "building"], Room.room_number, validate=_validate_room),
}


def _resource(key):
    res = RESOURCES.get(key)
    if res is None:
        abort(404)
    return res


def parse_form(res, form, obj=None):
    values, errors = {}, {}
    for f in res.fields:
        if f.type == "bool":
            values[f.name] = form.get(f.name) == "on"
            continue
        if f.type == "multiselect":
            ids = []
            for raw in form.getlist(f.name):
                try:
                    ids.append(int(raw))
                except ValueError:
                    errors[f.name] = "Invalid selection."
            valid = {c for c, _ in f.choices()}
            if any(i not in valid for i in ids):
                errors[f.name] = "Invalid selection."
            values[f.name] = ids
            continue
        raw = (form.get(f.name) or "").strip()
        if f.upper:
            raw = raw.upper()
        if not raw:
            if f.required:
                errors[f.name] = f"{f.label} is required."
            values[f.name] = None
            continue
        if f.max_len and len(raw) > f.max_len:
            errors[f.name] = f"Maximum {f.max_len} characters."
        if f.type == "email" and not EMAIL_RE.match(raw):
            errors[f.name] = "Enter a valid email address."
        if f.type == "int":
            try:
                raw = int(raw)
                if (f.min is not None and raw < f.min) or (f.max is not None and raw > f.max):
                    errors[f.name] = f"Must be between {f.min} and {f.max}."
            except ValueError:
                errors[f.name] = "Must be a whole number."
        if f.type == "select":
            choices = f.choices()
            keys = {str(c): c for c, _ in choices}
            if str(raw) not in keys:
                errors[f.name] = "Choose a valid option."
            else:
                raw = keys[str(raw)]
        values[f.name] = raw
        if f.unique and f.name not in errors:
            col = getattr(res.model, f.name)
            q = res.model.query.filter(col == raw)
            if obj is not None and obj.id:
                q = q.filter(res.model.id != obj.id)
            if q.first():
                errors[f.name] = f"{f.label} '{raw}' already exists."
    if res.validate and not errors:
        for msg in res.validate(values, obj):
            errors["__all__"] = msg
    return values, errors


def apply(res, obj, values):
    for f in res.fields:
        if f.type == "multiselect":
            setattr(obj, f.name, Subject.query.filter(Subject.id.in_(values[f.name] or [0])).all())
        else:
            setattr(obj, f.name, values[f.name])


@bp.route("/data/<key>")
def crud_list(key):
    res = _resource(key)
    q = res.model.query
    term = (request.args.get("q") or "").strip()
    if term:
        like = f"%{term}%"
        q = q.filter(db.or_(*[getattr(res.model, c).ilike(like) for c in res.search]))
    active_filters = {}
    for name, _, _ in res.filters:
        val = request.args.get(name, type=int)
        if val:
            q = q.filter(getattr(res.model, name) == val)
            active_filters[name] = val
    status = request.args.get("status")
    if res.status_field == "is_active" and status in ("active", "inactive"):
        q = q.filter(res.model.is_active.is_(status == "active"))
    elif res.status_field == "status" and status in STUDENT_STATUSES:
        q = q.filter(res.model.status == status)
    page = q.order_by(res.order).paginate(page=request.args.get("page", 1, type=int),
                                          per_page=current_app.config["ITEMS_PER_PAGE"], error_out=False)
    return render_template("admin/crud_list.html", res=res, page=page, term=term, active_filters=active_filters,
                           status=status, statuses=STUDENT_STATUSES)


@bp.route("/data/<key>/new", methods=["GET", "POST"])
@bp.route("/data/<key>/<int:oid>/edit", methods=["GET", "POST"])
def crud_form(key, oid=None):
    res = _resource(key)
    obj = db.session.get(res.model, oid) if oid else None
    if oid and obj is None:
        abort(404)
    errors, values = {}, {}
    if request.method == "POST":
        values, errors = parse_form(res, request.form, obj)
        if not errors:
            is_new = obj is None
            obj = obj or res.model()
            apply(res, obj, values)
            try:
                if is_new:
                    db.session.add(obj)
                db.session.flush()
                if res.after_save:
                    res.after_save(obj)
                log_action(f"{key}.{'create' if is_new else 'update'}", res.singular, obj.id,
                           {k: v for k, v in values.items() if k != "subjects"})
                db.session.commit()
                flash(f"{res.singular} {'created' if is_new else 'updated'}.", "success")
                return redirect(url_for("admin.crud_list", key=key))
            except IntegrityError as exc:
                db.session.rollback()
                errors["__all__"] = "Database rejected the record: " + str(exc.orig).split("\n")[0]
                obj = db.session.get(res.model, oid) if oid else None
    else:
        for f in res.fields:
            if obj is not None:
                v = getattr(obj, f.name)
                values[f.name] = [s.id for s in v] if f.type == "multiselect" else v
            else:
                values[f.name] = f.default if f.type != "multiselect" else []
    choices = {f.name: f.choices() for f in res.fields if f.choices}
    return render_template("admin/crud_form.html", res=res, obj=obj, values=values, errors=errors, choices=choices)


@bp.route("/data/<key>/<int:oid>/toggle", methods=["POST"])
def crud_toggle(key, oid):
    res = _resource(key)
    obj = db.session.get(res.model, oid) or abort(404)
    if res.status_field == "is_active":
        obj.is_active = not obj.is_active
        state = "activated" if obj.is_active else "deactivated"
    elif res.status_field == "status":
        obj.status = "INACTIVE" if obj.status == "ACTIVE" else "ACTIVE"
        state = "activated" if obj.status == "ACTIVE" else "deactivated"
    else:
        abort(400)
    if key in ("students", "faculty"):
        link = {"student_id": obj.id} if key == "students" else {"faculty_id": obj.id}
        user = User.query.filter_by(**link).first()
        if user:
            user.active = state == "activated"
    log_action(f"{key}.{state}", res.singular, obj.id)
    db.session.commit()
    flash(f"{res.singular} {state}.", "success")
    return redirect(back_or(url_for("admin.crud_list", key=key)))


# --------------------------------------------------------------------------- registrations
@bp.route("/students/<int:sid>", methods=["GET", "POST"])
def student_detail(sid):
    st = db.session.get(Student, sid) or abort(404)
    if request.method == "POST":
        action = request.form.get("action")
        subject_id = request.form.get("subject_id", type=int)
        subj = db.session.get(Subject, subject_id) if subject_id else None
        if subj is None:
            flash("Choose a valid subject.", "danger")
        elif action == "add":
            if Registration.query.filter_by(student_id=st.id, subject_id=subj.id).first():
                flash(f"{st.usn} is already registered for {subj.code}.", "warning")
            else:
                db.session.add(Registration(student_id=st.id, subject_id=subj.id))
                log_action("registration.create", "Registration", f"{st.usn}:{subj.code}")
                db.session.commit()
                flash(f"Registered {st.usn} for {subj.code}.", "success")
        elif action == "remove":
            Registration.query.filter_by(student_id=st.id, subject_id=subj.id).delete()
            log_action("registration.delete", "Registration", f"{st.usn}:{subj.code}")
            db.session.commit()
            flash(f"Removed {subj.code} from {st.usn}.", "success")
        return redirect(url_for("admin.student_detail", sid=st.id))
    registered = {r.subject_id for r in st.registrations}
    available = Subject.query.filter(Subject.is_active.is_(True), ~Subject.id.in_(registered or [0])) \
        .order_by(Subject.code).all()
    user = User.query.filter_by(student_id=st.id).first()
    return render_template("admin/student_detail.html", st=st, available=available, user=user)


@bp.route("/subjects/<int:sid>")
def subject_detail(sid):
    subj = db.session.get(Subject, sid) or abort(404)
    regs = (Registration.query.filter_by(subject_id=subj.id).join(Student).order_by(Student.usn).all())
    return render_template("admin/subject_detail.html", subj=subj, regs=regs)


@bp.route("/registrations", methods=["GET", "POST"])
def registrations():
    if request.method == "POST":
        subj = db.session.get(Subject, request.form.get("subject_id", type=int) or 0)
        dept_id = request.form.get("department_id", type=int)
        sem_id = request.form.get("semester_id", type=int)
        section = (request.form.get("section") or "").strip().upper()
        if subj is None or not dept_id or not sem_id:
            flash("Choose a subject, department and semester.", "danger")
            return redirect(url_for("admin.registrations"))
        q = Student.query.filter_by(department_id=dept_id, semester_id=sem_id, status="ACTIVE")
        if section:
            q = q.filter_by(section=section)
        existing = {r.student_id for r in Registration.query.filter_by(subject_id=subj.id)}
        new = [s.id for s in q if s.id not in existing]
        if new:
            db.session.execute(db.insert(Registration), [{"student_id": i, "subject_id": subj.id} for i in new])
        log_action("registration.bulk", "Subject", subj.id, {"added": len(new)})
        db.session.commit()
        flash(f"Registered {len(new)} student(s) for {subj.code}; {len(existing)} were already registered.", "success")
        return redirect(url_for("admin.registrations"))
    rows = (db.session.query(Subject, db.func.count(Registration.id))
            .outerjoin(Registration, Registration.subject_id == Subject.id)
            .group_by(Subject.id).order_by(Subject.code).all())
    total = Registration.query.count()
    return render_template("admin/registrations.html", rows=rows, total=total, subjects=subject_choices(),
                           depts=dept_choices(), sems=sem_choices())
