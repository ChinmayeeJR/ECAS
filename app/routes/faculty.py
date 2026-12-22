"""Faculty portal: own invigilation duties in PUBLISHED versions only."""
from collections import OrderedDict
from datetime import date

from flask import Blueprint, abort, make_response, render_template, request
from flask_login import current_user

from ..models import Announcement, InvigilationDuty, Notification, ScheduleVersion
from ..services import invigilation_service, report_service
from ..utils.security import role_required

bp = Blueprint("faculty", __name__)


@bp.before_request
@role_required("faculty")
def _guard():
    if current_user.faculty is None:
        abort(403)


def published_versions():
    return ScheduleVersion.query.filter_by(status="PUBLISHED").order_by(ScheduleVersion.published_at.desc()).all()


def my_duties(version):
    return invigilation_service.duties_for_version(version.id, current_user.faculty_id)


def announcements():
    return (Announcement.query.filter(Announcement.is_active.is_(True), Announcement.audience.in_(("all", "faculty")))
            .order_by(Announcement.created_at.desc()).limit(6).all())


@bp.route("/")
def dashboard():
    versions = published_versions()
    duties = [(v, d) for v in versions for d in my_duties(v)]
    upcoming = sorted([x for x in duties if x[1].slot.exam_date >= date.today()],
                      key=lambda x: (x[1].slot.exam_date, x[1].slot.start_time))
    workload = []
    for v in versions:
        rows = [w for w in invigilation_service.workload(v.id) if w["faculty"].is_active]
        mine = next((w for w in rows if w["faculty"].id == current_user.faculty_id), None)
        avg = round(sum(w["duties"] for w in rows) / len(rows), 2) if rows else 0
        workload.append({"version": v, "mine": mine, "avg": avg,
                         "max": max((w["duties"] for w in rows), default=0),
                         "dist": [w["duties"] for w in rows]})
    notes = (Notification.query.filter_by(user_id=current_user.id).order_by(Notification.created_at.desc())
             .limit(5).all())
    return render_template("faculty/dashboard.html", faculty=current_user.faculty, upcoming=upcoming,
                           total=len(duties), workload=workload, announcements=announcements(), notes=notes)


@bp.route("/duties")
def duties():
    versions = published_versions()
    vid = request.args.get("version_id", type=int)
    version = next((v for v in versions if v.id == vid), versions[0] if versions else None)
    rows = my_duties(version) if version else []
    calendar = OrderedDict()
    for d in rows:
        calendar.setdefault(d.slot.exam_date, []).append(d)
    co = {}
    if version:
        for d in rows:
            co[d.id] = [x.faculty for x in InvigilationDuty.query.filter_by(
                version_id=version.id, room_allocation_id=d.room_allocation_id).all() if x.faculty_id != d.faculty_id]
    return render_template("faculty/duties.html", versions=versions, version=version, rows=rows, calendar=calendar,
                           co=co, faculty=current_user.faculty)


@bp.route("/duties.pdf")
def duties_pdf():
    versions = published_versions()
    vid = request.args.get("version_id", type=int)
    version = next((v for v in versions if v.id == vid), versions[0] if versions else None)
    if version is None:
        abort(404)
    rd = report_service.build("invigilation", version, {"faculty_id": current_user.faculty_id})
    data, mime = report_service.render(rd, "pdf")
    resp = make_response(data)
    resp.headers["Content-Type"] = mime
    resp.headers["Content-Disposition"] = f'attachment; filename="duties_{current_user.faculty.faculty_code}.pdf"'
    return resp
