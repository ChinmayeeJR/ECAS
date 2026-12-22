"""Student portal. Every query is scoped to current_user.student_id and to PUBLISHED versions."""
from datetime import date

from flask import Blueprint, abort, make_response, render_template, request
from flask_login import current_user

from ..models import Announcement, ScheduleVersion, Notification
from ..services import report_service, seating_service
from ..utils.security import role_required

bp = Blueprint("student", __name__)


@bp.before_request
@role_required("student")
def _guard():
    if current_user.student is None:
        abort(403)


def published_versions():
    return ScheduleVersion.query.filter_by(status="PUBLISHED").order_by(ScheduleVersion.published_at.desc()).all()


def my_exams(version):
    return seating_service.seat_listing(version.id, "student", student_id=current_user.student_id)


def announcements():
    return (Announcement.query.filter(Announcement.is_active.is_(True), Announcement.audience.in_(("all", "student")))
            .order_by(Announcement.created_at.desc()).limit(6).all())


@bp.route("/")
def dashboard():
    versions = published_versions()
    rows = []
    for v in versions:
        rows += [(v, *r) for r in my_exams(v)]
    upcoming = [r for r in rows if r[4].exam_date >= date.today()]
    upcoming.sort(key=lambda r: (r[4].exam_date, r[4].start_time))
    notes = (Notification.query.filter_by(user_id=current_user.id).order_by(Notification.created_at.desc())
             .limit(5).all())
    return render_template("student/dashboard.html", student=current_user.student, upcoming=upcoming,
                           total=len(rows), versions=versions, announcements=announcements(), notes=notes)


def _pick_version():
    versions = published_versions()
    vid = request.args.get("version_id", type=int)
    version = next((v for v in versions if v.id == vid), versions[0] if versions else None)
    return versions, version


@bp.route("/timetable")
def timetable():
    versions, version = _pick_version()
    rows = my_exams(version) if version else []
    return render_template("student/timetable.html", versions=versions, version=version, rows=rows,
                           student=current_user.student)


@bp.route("/seating")
def seating():
    versions, version = _pick_version()
    rows = my_exams(version) if version else []
    plans = []
    for seat, s, subj, slot, room, dept in rows:
        plan = seating_service.room_plan(version.id, seat.room_allocation_id)
        plans.append({"seat": seat, "subject": subj, "slot": slot, "room": room, "plan": plan})
    return render_template("student/seating.html", versions=versions, version=version, plans=plans,
                           student=current_user.student)


@bp.route("/timetable.pdf")
def timetable_pdf():
    _, version = _pick_version()
    if version is None:
        abort(404)
    rd = report_service.build("timetable_student", version, {"student_id": current_user.student_id})
    data, mime = report_service.render(rd, "pdf")
    return _download(data, mime, f"timetable_{current_user.student.usn}.pdf")


@bp.route("/hall-ticket.pdf")
def hall_ticket():
    _, version = _pick_version()
    if version is None:
        abort(404)
    data = report_service.hall_ticket_pdf(current_user.student, version)
    return _download(data, "application/pdf", f"hall_ticket_{current_user.student.usn}.pdf")


def _download(data, mime, filename):
    resp = make_response(data)
    resp.headers["Content-Type"] = mime
    resp.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp

