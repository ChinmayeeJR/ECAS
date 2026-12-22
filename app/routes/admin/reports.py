import re

from flask import abort, flash, make_response, redirect, render_template, request, url_for

from ...extensions import db
from ...models import Department, ExamSession, Faculty, Room, ScheduleVersion, Semester, Student, Subject
from ...services import report_service
from ...utils.audit import log_action
from . import bp


@bp.route("/reports")
def reports():
    sessions = ExamSession.query.order_by(ExamSession.start_date.desc()).all()
    versions = {s.id: [v for v in s.versions] for s in sessions}
    return render_template("admin/reports.html", sessions=sessions, versions=versions, reports=report_service.REPORTS,
                           depts=Department.query.order_by(Department.code).all(),
                           sems=Semester.query.order_by(Semester.number).all(),
                           rooms=Room.query.order_by(Room.room_number).all(),
                           faculty=Faculty.query.order_by(Faculty.faculty_code).all(),
                           subjects=Subject.query.order_by(Subject.code).all(),
                           students=Student.query.order_by(Student.usn).all())


@bp.route("/reports/<kind>.<fmt>")
def report_download(kind, fmt):
    if kind not in report_service.REPORTS or fmt not in ("pdf", "xlsx", "csv"):
        abort(404)
    version = db.session.get(ScheduleVersion, request.args.get("version_id", type=int) or 0)
    if version is None:
        flash("Choose a schedule version for the report.", "danger")
        return redirect(url_for("admin.reports"))
    params = {k: request.args.get(k, type=int) for k in
              ("department_id", "semester_id", "student_id", "room_id", "faculty_id", "subject_id")
              if request.args.get(k, type=int)}
    try:
        rd = report_service.build(kind, version, params)
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("admin.reports"))
    data, mime = report_service.render(rd, fmt)
    log_action("report.download", "Report", kind, {"version": version.id, "format": fmt, **params}, commit=True)
    slug = re.sub(r"[^a-z0-9]+", "_", version.session.name.lower()).strip("_")[:40]
    resp = make_response(data)
    resp.headers["Content-Type"] = mime
    resp.headers["Content-Disposition"] = f'attachment; filename="ecas_{kind}_{slug}_v{version.version_no}.{fmt}"'
    return resp
